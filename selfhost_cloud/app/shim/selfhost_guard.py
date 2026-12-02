"""Checks, patching and self-repair for the self-hosted Cloud shim.

Everything here runs before the built-in Cloud integration starts. Any doubt
about the login replacement raises ShimError, and the shim then refuses to
start Cloud, so stored tokens are never sent to AWS or cleared.
"""

from __future__ import annotations

from datetime import UTC, datetime
import importlib
import inspect
import json
import os
from pathlib import Path
import re
import ssl
import stat
import sys
import tempfile

from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import load_pem_public_key

from . import selfhost_voice
from .selfhost_login import SUPPORTED_CALLS, LocalCognito, Settings

SHIM_VERSION = "1.3.0"
BUILTIN = "homeassistant.components.cloud"
SETTINGS_DIR = "selfhost"
SETTINGS_FILE = "cloud.json"
STATUS_FILE = "shim-status.json"
OWN_MODULES = frozenset({"__init__", "selfhost_guard", "selfhost_login", "selfhost_voice", "selfhost_voice_bridge"})
# Outcome of the optional local voice setup in this process: off, on or
# unavailable:<reason>. Cloud runs either way.
voice_state = "off"
ALIAS_SOURCE = (
    '"""Use the built-in Home Assistant Cloud module of the same name."""\n'
    "from .selfhost_guard import alias as _alias\n"
    "\n"
    "_alias(__name__)\n"
)
ASSET_FILES = ("icons.json", "services.yaml")
# Manifest fields that steer how Core loads the integration. They follow the
# built-in manifest; requirements stay empty so Core never installs another SDK.
MANIFEST_FIELDS = (
    "after_dependencies",
    "dependencies",
    "integration_type",
    "iot_class",
    "single_config_entry",
)
# Built-in preview (Labs) features the self-hosted server does not serve.
# Leaving them out hides the switch, and Labs clears a stored "on" state.
DROPPED_MANIFEST_FIELDS = ("preview_features",)
URL_PATTERN = re.compile(r"https://[A-Za-z0-9.-]+(:[0-9]{1,5})?(/[A-Za-z0-9._~-]+)*/?")
FILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
MODULE_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")


class ShimError(Exception):
    """Cloud must not start; reason is a stable code for the app and status."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason


def alias(name: str) -> None:
    """Make custom_components.cloud.<leaf> the built-in module object itself."""
    leaf = name.rpartition(".")[2]
    sys.modules[name] = importlib.import_module(f"{BUILTIN}.{leaf}")


def _read(path: Path, limit: int) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ShimError("settings_invalid", path.name)
        with os.fdopen(fd, "rb", closefd=False) as stream:
            return stream.read(limit + 1)
    finally:
        os.close(fd)


def _write(path: Path, data: bytes) -> None:
    """Replace a file atomically; readers see the old or the new bytes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".selfhost-")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def load_settings(config_dir: str) -> Settings:
    """Read selfhost/cloud.json and the public files it names."""
    base = Path(config_dir) / SETTINGS_DIR
    try:
        data = json.loads(_read(base / SETTINGS_FILE, 8192))
    except FileNotFoundError:
        raise ShimError("settings_missing") from None
    except (OSError, ValueError):
        raise ShimError("settings_invalid", SETTINGS_FILE) from None
    if not isinstance(data, dict) or not isinstance(data.get("url"), str):
        raise ShimError("settings_invalid", "url")
    if not URL_PATTERN.fullmatch(data["url"]):
        raise ShimError("settings_invalid", "url")
    names = {key: data.get(key, default) for key, default in (("jwt_public", "jwt-public.pem"), ("ca", None))}
    for key, value in names.items():
        if value is not None and (not isinstance(value, str) or not FILE_NAME.fullmatch(value)):
            raise ShimError("settings_invalid", key)
    try:
        public_key = _read(base / names["jwt_public"], 16384)
        key = load_pem_public_key(public_key)
    except (OSError, ValueError):
        raise ShimError("settings_invalid", "jwt_public") from None
    if not isinstance(key, rsa.RSAPublicKey) or key.key_size < 2048:
        raise ShimError("settings_invalid", "jwt_public")
    tls = ssl.create_default_context()
    if names["ca"]:
        try:
            tls.load_verify_locations(cadata=_read(base / names["ca"], 65536).decode("ascii"))
        except (OSError, ValueError, ssl.SSLError):
            raise ShimError("settings_invalid", "ca") from None
    # local_voice is checked by setup_voice(); a bad block turns voice off only.
    return Settings(data["url"].rstrip("/"), public_key, tls)


def load_voice(config_dir: str) -> dict | None:
    """The validated local_voice block of cloud.json, or None."""
    data = json.loads(_read(Path(config_dir) / SETTINGS_DIR / SETTINGS_FILE, 8192))
    return selfhost_voice.parse(data.get("local_voice"))


def setup_voice(config_dir: str) -> str:
    """Register the local voice handler; never stops Cloud."""
    try:
        config = load_voice(config_dir)
    except (OSError, ValueError, ShimError):
        return "unavailable:settings_invalid"
    if config is None:
        return "off"
    try:
        selfhost_voice.install(config)
    except selfhost_voice.VoiceUnavailable as err:
        return f"unavailable:{err.reason}"
    return "on"


def _sdk_sources(skip: str):
    import hass_nabucasa  # noqa: PLC0415

    root = Path(hass_nabucasa.__file__).parent
    for file in sorted(root.rglob("*.py")):
        if str(file) != skip:
            yield file.relative_to(root).as_posix(), file.read_text("utf-8")


def check_patch_point():
    """Return CognitoAuth if the login factory can be replaced safely."""
    try:
        from hass_nabucasa.auth import CognitoAuth  # noqa: PLC0415
    except ImportError:
        raise ShimError("patch_point_missing", "CognitoAuth") from None
    factory = inspect.getattr_static(CognitoAuth, "_create_cognito_client", None)
    if not inspect.isfunction(factory):
        raise ShimError("patch_point_missing", "_create_cognito_client")
    if getattr(factory, "__selfhost__", False):
        return CognitoAuth
    parameters = inspect.signature(factory).parameters.values()
    if not any(parameter.kind is parameter.VAR_KEYWORD for parameter in parameters):
        raise ShimError("patch_point_changed", "signature")
    module = sys.modules[CognitoAuth.__module__]
    try:
        source = inspect.getsource(module)
    except (OSError, TypeError):
        raise ShimError("patch_point_changed", "source unavailable") from None
    unknown = set(re.findall(r"\bcognito\.([A-Za-z_]\w*)", source)) - SUPPORTED_CALLS
    if unknown:
        raise ShimError("patch_point_changed", ",".join(sorted(unknown)))
    # Only the factory (and its cache helper) may build an AWS client.
    for name, member in _module_functions(module):
        if name not in ("_create_cognito_client", "_cached_cognito"):
            if re.search(r"\bpycognito\.Cognito\s*\(|\bboto3(\.\w+)+\s*\(", inspect.getsource(member)):
                raise ShimError("patch_point_changed", name)
    for name, text in _sdk_sources(getattr(module, "__file__", "")):
        if re.search(r"\b(pycognito|boto3|botocore)\b|_create_cognito_client", text):
            raise ShimError("sdk_uses_aws", name)
    check_development_defaults()
    return CognitoAuth


def check_development_defaults() -> None:
    """Development mode must take every host and id from configuration.yaml.

    If the SDK ever fills in development defaults, a missing setting would
    send requests (and tokens) to a host other than the self-hosted server.
    """
    try:
        from hass_nabucasa import const  # noqa: PLC0415
    except ImportError:
        raise ShimError("patch_point_missing", "hass_nabucasa.const") from None
    for table in ("DEFAULT_SERVERS", "DEFAULT_VALUES"):
        values = getattr(const, table, None)
        if not isinstance(values, dict) or not isinstance(values.get("development", {}), dict):
            raise ShimError("sdk_dev_defaults", table)
        if any(values.get("development", {}).values()):
            raise ShimError("sdk_dev_defaults", table)


def _module_functions(module):
    for name, member in vars(module).items():
        if inspect.isclass(member) and member.__module__ == module.__name__:
            for attribute, value in vars(member).items():
                if inspect.isfunction(value):
                    yield attribute, value
        elif callable(member) and getattr(member, "__module__", None) == module.__name__:
            target = inspect.unwrap(member)
            if inspect.isfunction(target):
                yield name, target


def patch(cognito_auth, settings: Settings) -> None:
    """Replace the factory for every CognitoAuth instance in this process."""

    def _create_cognito_client(self, **kwargs):
        return LocalCognito(settings, **kwargs)

    _create_cognito_client.__selfhost__ = True
    cognito_auth._create_cognito_client = _create_cognito_client


def sync_package(own: Path | None = None) -> list[str]:
    """Match the shim to the built-in package; return what needs a restart."""
    own = own or Path(__file__).parent
    builtin = Path(importlib.import_module(BUILTIN).__file__).parent
    restart = []
    wanted = {
        path.stem
        for path in builtin.glob("*.py")
        if MODULE_NAME.fullmatch(path.stem) and path.stem not in OWN_MODULES
    }
    for name in sorted(wanted):
        target = own / f"{name}.py"
        if not target.exists():
            _write(target, ALIAS_SOURCE.encode())
            restart.append(f"alias:{name}")
    for path in sorted(own.glob("*.py")):
        if path.stem not in wanted and path.stem not in OWN_MODULES:
            if path.read_bytes() == ALIAS_SOURCE.encode():
                path.unlink()
                restart.append(f"stale:{path.stem}")
    for name in ASSET_FILES:
        source = builtin / name
        if source.is_file():
            target = own / name
            existed = target.exists()
            if not existed or target.read_bytes() != source.read_bytes():
                _write(target, source.read_bytes())
                if not existed:
                    restart.append(f"asset:{name}")
    translations = builtin / "translations"
    if translations.is_dir():
        existed = (own / "translations").is_dir()
        for source in sorted(translations.glob("*.json")):
            target = own / "translations" / source.name
            if not target.exists() or target.read_bytes() != source.read_bytes():
                _write(target, source.read_bytes())
        if not existed:
            restart.append("asset:translations")
    built_in = json.loads((builtin / "manifest.json").read_text("utf-8"))
    manifest_path = own / "manifest.json"
    manifest = json.loads(manifest_path.read_text("utf-8"))
    changed = False
    for field in MANIFEST_FIELDS:
        if built_in.get(field) != manifest.get(field):
            changed = True
            if field in built_in:
                manifest[field] = built_in[field]
            else:
                manifest.pop(field, None)
    for field in DROPPED_MANIFEST_FIELDS:
        if field in manifest:
            del manifest[field]
            changed = True
    if manifest.get("requirements") != []:
        manifest["requirements"] = []
        changed = True
    if changed:
        _write(manifest_path, (json.dumps(manifest, indent=2) + "\n").encode())
        restart.append("manifest")
    return restart


def prepare(config_dir: str, conf: dict | None) -> list[str]:
    """Validate, patch and self-repair; runs in the executor before setup."""
    settings = load_settings(config_dir)
    if not conf or conf.get("mode") != "development":
        raise ShimError("cloud_mode")
    if "https://" + str(conf.get("api_server", "")).rstrip("/") != settings.url:
        raise ShimError("api_server_mismatch")
    cognito_auth = check_patch_point()
    try:
        restart = sync_package()
    except (OSError, ValueError) as err:
        # Login is still safe; only translations or platforms may be stale.
        restart = [f"sync_failed:{type(err).__name__}"]
    patch(cognito_auth, settings)
    global voice_state  # noqa: PLW0603
    voice_state = setup_voice(config_dir)
    return restart


def server_missing_actions(config_dir: str, timeout: float = 10.0) -> list[str] | None:
    """SDK discovery actions the server does not list, or None if unknown.

    hass-nabucasa rejects the whole discovery document when one action it
    knows is missing, which stops IoT, remote access and backups together.
    """
    import typing  # noqa: PLC0415
    import urllib.request  # noqa: PLC0415

    try:
        from hass_nabucasa import service_discovery  # noqa: PLC0415

        wanted = set(typing.get_args(service_discovery.ServiceDiscoveryAction))
        settings = load_settings(config_dir)
        request = urllib.request.Request(settings.url + "/.well-known/service-discovery",
                                         headers={"Accept": "application/json"})
        with urllib.request.urlopen(request, context=settings.tls, timeout=timeout) as response:
            actions = json.loads(response.read(262144)).get("actions")
    except Exception:  # noqa: BLE001 - unknown is not a finding
        return None
    if not wanted or not isinstance(actions, dict):
        return None
    return sorted(wanted - set(actions))


def update_status(config_dir: str, **fields) -> None:
    """Merge live connection facts into the status file; never secrets."""
    path = Path(config_dir) / SETTINGS_DIR / STATUS_FILE
    try:
        status = json.loads(_read(path, 16384))
    except (OSError, ValueError, ShimError):
        return
    if not isinstance(status, dict):
        return
    status.update(fields)
    status["heartbeat"] = datetime.now(UTC).isoformat(timespec="seconds")
    _write(path, (json.dumps(status, indent=2) + "\n").encode())


def write_status(config_dir: str, state: str, reason: str = "", restart: list[str] | None = None,
                 voice: str = "off") -> None:
    """Record the outcome for the HAOS app; never contains secrets."""
    from homeassistant.const import __version__  # noqa: PLC0415

    try:
        from importlib.metadata import version  # noqa: PLC0415

        sdk = version("hass-nabucasa")
    except Exception:  # noqa: BLE001
        sdk = None
    status = {
        "schema": 1,
        "shim": SHIM_VERSION,
        "core": __version__,
        "hass_nabucasa": sdk,
        "state": state,
        "reason": reason,
        "restart_needed": restart or [],
        "voice": voice,
        "updated": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    _write(Path(config_dir) / SETTINGS_DIR / STATUS_FILE, (json.dumps(status, indent=2) + "\n").encode())
