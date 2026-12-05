"""Checks, patching and self-repair for the self-hosted Cloud shim.

Everything here runs before the built-in Cloud integration starts. Any doubt
about the login replacement raises ShimError, and the shim then refuses to
start Cloud, so stored tokens are never sent to AWS or cleared. A change that
only affects one optional feature is recorded as a warning instead, and
Cloud keeps running.

The top of this module uses the standard library only, so the alias modules
and the status file keep working even when a dependency cannot be imported;
prepare() then reports import_failed.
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
import types
from urllib.parse import urlsplit

SHIM_VERSION = "1.6.0"
BUILTIN = "homeassistant.components.cloud"
SETTINGS_DIR = "selfhost"
SETTINGS_FILE = "cloud.json"
STATUS_FILE = "shim-status.json"
OWN_MODULES = frozenset({"__init__", "selfhost_guard", "selfhost_login", "selfhost_rules", "selfhost_ui",
                         "selfhost_voice", "selfhost_voice_bridge"})
# Outcome of the optional local voice setup in this process: off, on or
# unavailable:<reason>. Cloud runs either way.
voice_state = "off"
# Non-blocking findings of the last prepare(): one feature off, Cloud running.
warnings: list[str] = []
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
# Display-only fields that also follow the built-in manifest, so a rename in Core
# (Home Assistant Cloud became Home Assistant Link in 2026.12) shows here too.
# They never ask for a restart; the next restart shows them.
DISPLAY_MANIFEST_FIELDS = ("name",)
# Built-in preview (Labs) features the self-hosted server does not serve.
# Leaving them out hides the switch, and Labs clears a stored "on" state.
DROPPED_MANIFEST_FIELDS = ("preview_features",)
URL_PATTERN = re.compile(r"https://[A-Za-z0-9.-]+(:[0-9]{1,5})?(/[A-Za-z0-9._~-]+)*/?")
FILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
MODULE_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")
SDK_FILE_LIMIT = 1024 * 1024


class ShimError(Exception):
    """Cloud must not start; reason is a stable code for the app and status."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


def alias(name: str) -> None:
    """Make custom_components.cloud.<leaf> the built-in module object itself."""
    leaf = name.rpartition(".")[2]
    sys.modules[name] = importlib.import_module(f"{BUILTIN}.{leaf}")


def _dependencies() -> types.SimpleNamespace:
    """Import what prepare() needs; a failure keeps Cloud stopped with a clear code."""
    try:
        from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: PLC0415
        from cryptography.hazmat.primitives.serialization import load_pem_public_key  # noqa: PLC0415

        from . import selfhost_login, selfhost_rules, selfhost_voice  # noqa: PLC0415
    except Exception as err:  # noqa: BLE001 - a missing or broken library
        module = getattr(err, "name", None) or "unknown"
        raise ShimError("import_failed", f"{module}:{type(err).__name__}") from None
    return types.SimpleNamespace(rsa=rsa, load_pem_public_key=load_pem_public_key, login=selfhost_login,
                                 rules=selfhost_rules, voice=selfhost_voice)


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


def load_settings(config_dir: str):
    """Read selfhost/cloud.json and the public files it names."""
    deps = _dependencies()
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
        key = deps.load_pem_public_key(public_key)
    except (OSError, ValueError):
        raise ShimError("settings_invalid", "jwt_public") from None
    if not isinstance(key, deps.rsa.RSAPublicKey) or key.key_size < 2048:
        raise ShimError("settings_invalid", "jwt_public")
    tls = ssl.create_default_context()
    if names["ca"]:
        try:
            tls.load_verify_locations(cadata=_read(base / names["ca"], 65536).decode("ascii"))
        except (OSError, ValueError, ssl.SSLError):
            raise ShimError("settings_invalid", "ca") from None
    # local_voice is checked by setup_voice(); a bad block turns voice off only.
    return deps.login.Settings(data["url"].rstrip("/"), public_key, tls)


def load_voice(config_dir: str) -> dict | None:
    """The validated local_voice block of cloud.json, or None."""
    data = json.loads(_read(Path(config_dir) / SETTINGS_DIR / SETTINGS_FILE, 8192))
    return _dependencies().voice.parse(data.get("local_voice"))


def setup_voice(config_dir: str) -> str:
    """Register the local voice handler; never stops Cloud."""
    try:
        voice = _dependencies().voice
        config = load_voice(config_dir)
    except (OSError, ValueError, ShimError):
        return "unavailable:settings_invalid"
    if config is None:
        return "off"
    try:
        voice.install(config)
    except voice.VoiceUnavailable as err:
        return f"unavailable:{err.reason}"
    except Exception as err:  # noqa: BLE001 - voice never stops Cloud
        return f"unavailable:voice_error:{type(err).__name__}"
    return "on"


def _sdk_files() -> tuple[dict[str, str], list[str]]:
    """The installed hass_nabucasa sources; unreadable files are warnings."""
    import hass_nabucasa  # noqa: PLC0415

    root = Path(hass_nabucasa.__file__).parent
    files, problems = {}, []
    for file in sorted(root.rglob("*.py")):
        name = file.relative_to(root).as_posix()
        try:
            data = file.read_bytes()
        except OSError:
            # Python cannot read it either, so it cannot run it.
            problems.append(f"sdk_file_unreadable:{name}")
            continue
        try:
            files[name] = data.decode("utf-8")
        except UnicodeDecodeError:
            # Still checked (the text rules see the readable parts); noted too.
            files[name] = data.decode("utf-8", "replace")
            problems.append(f"sdk_file_unreadable:{name}")
        if len(data) > SDK_FILE_LIMIT:
            problems.append(f"sdk_file_large:{name}")
    return files, problems


def check_patch_point(rules=None):
    """Return (CognitoAuth, warnings) if the login factory can be replaced safely."""
    rules = rules or _dependencies().rules
    try:
        from hass_nabucasa.auth import CognitoAuth  # noqa: PLC0415
    except ImportError:
        raise ShimError("patch_point_missing", "CognitoAuth") from None
    factory = inspect.getattr_static(CognitoAuth, "_create_cognito_client", None)
    if not inspect.isfunction(factory):
        raise ShimError("patch_point_missing", "_create_cognito_client")
    if getattr(factory, "__selfhost__", False):
        return CognitoAuth, []
    parameters = inspect.signature(factory).parameters.values()
    if not any(parameter.kind is parameter.VAR_KEYWORD for parameter in parameters):
        raise ShimError("patch_point_changed", "signature")
    module = sys.modules[CognitoAuth.__module__]
    files, found = _sdk_files()
    # Development defaults are checked below on the loaded values instead.
    blocking, notes = rules.check_sources(files, development=False)
    if blocking:
        reason, _, detail = blocking[0].partition(":")
        raise ShimError(reason, detail)
    # Second line, on the live objects: only the factory (and its cache
    # helper) may build an AWS client, even for code added at runtime, and no
    # other attribute may keep the original factory (a partial or alias of it
    # would still reach AWS after the swap).
    for in_class, holder in ((True, dict(vars(CognitoAuth))), (False, dict(vars(module)))):
        for name, value in holder.items():
            if in_class and name == "_create_cognito_client":
                continue
            if _wraps(value, factory):
                raise ShimError("patch_point_changed", f"{name}:factory_alias")
    for name, member in _module_functions(module):
        if name not in rules.FACTORY_HELPERS:
            try:
                source = inspect.getsource(member)
            except (OSError, TypeError):
                continue
            if re.search(r"\bpycognito\.Cognito\s*\(|\bboto3(\.\w+)+\s*\(|\b_cached_cognito\s*\(", source):
                raise ShimError("patch_point_changed", name)
    check_development_defaults()
    return CognitoAuth, found + notes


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


def _wraps(value, target, depth: int = 6) -> bool:
    """True if value is target or wraps it (partial, partialmethod, staticmethod, decorators)."""
    for _ in range(depth):
        if value is target:
            return True
        try:
            value = next((found for found in (getattr(value, attr, None) for attr in ("func", "__func__", "__wrapped__"))
                          if found is not None), None)
        except Exception:  # noqa: BLE001 - an odd object is not an alias
            return False
        if value is None:
            return False
    return False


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


def patch(cognito_auth, settings) -> None:
    """Replace the factory for every CognitoAuth instance in this process."""
    login = _dependencies().login

    def _create_cognito_client(self, *_positional, **kwargs):
        # A positional botocore config is for AWS only; drop it.
        return login.LocalCognito(settings, **kwargs)

    _create_cognito_client.__selfhost__ = True
    cognito_auth._create_cognito_client = _create_cognito_client
    # The SDK's own AWS client cache must never run in this process, even from
    # a code path the checks did not foresee: it fails with a handled error.
    module = sys.modules.get(cognito_auth.__module__)
    cached = getattr(module, "_cached_cognito", None)
    if cached is not None and not getattr(cached, "__selfhost__", False):
        def _cached_cognito(*_args, **_kwargs):
            raise login.error("NotSupported", "The AWS login client is disabled by Self-hosted Link.")

        _cached_cognito.__selfhost__ = True
        module._cached_cognito = _cached_cognito


def _host(url: str) -> tuple[str, int] | None:
    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port or (443 if parts.scheme in ("https", "wss") else 80)
    except ValueError:
        return None
    return (host.lower(), port) if host else None


def probe_hosts(settings, conf: dict, cognito_auth) -> list[str]:
    """Build the SDK's Cloud object as Core would, without network, and check
    that every address it can use is one the owner configured.

    A different host (for example a hard-coded Nabu Casa address in a newer
    SDK), a login class that is not the patched one, or an SDK the probe
    cannot build at all keeps Cloud stopped: the probe is the only check of
    which login class Cloud really uses.
    """
    allowed = {_host(settings.url)}
    for key, value in conf.items():
        if key.endswith("_server") and isinstance(value, str) and value:
            allowed.add(_host("https://" + value))
    allowed.discard(None)
    found: list[str] = []
    import typing  # noqa: PLC0415

    try:
        import hass_nabucasa  # noqa: PLC0415
        from hass_nabucasa import service_discovery as discovery  # noqa: PLC0415
    except Exception as err:  # noqa: BLE001
        raise ShimError("probe_failed", f"import:{type(err).__name__}") from None
    kwargs = dict(conf)
    kwargs.pop("alexa", None)
    kwargs.pop("google_actions", None)
    cloud = _build_offline(hass_nabucasa.Cloud, kwargs)
    try:
        auth = getattr(cloud, "auth", None)
        if not isinstance(auth, cognito_auth) or not getattr(
                getattr(auth, "_create_cognito_client", None), "__selfhost__", False):
            raise ShimError("auth_class_changed", type(auth).__name__)
        for name, value in sorted(vars(cloud).items()):
            if not name.endswith("_server"):
                continue
            if not value:
                found.append(f"server_field_unset:{name}")
            elif _host("https://" + str(value)) not in allowed:
                raise ShimError("foreign_host", name)
        names = set(getattr(discovery, "VALID_ACTION_NAMES", ()) or ())
        names |= set(typing.get_args(getattr(discovery, "ServiceDiscoveryAction", None)))
        if not names:
            return found + ["probe_unavailable:no_actions"]
        service = cloud.service_discovery
        for name in sorted(names):
            values: dict[str, str] = {}
            url = None
            for _ in range(8):
                try:
                    url = service.action_url(name, **values)
                    break
                except discovery.ServiceDiscoveryMissingParameterError as err:
                    key = err.__cause__.args[0] if isinstance(err.__cause__, KeyError) else None
                    if not isinstance(key, str) or key in values:
                        break
                    values[key] = "x"
                except discovery.ServiceDiscoveryError:
                    break
            if url is None:
                found.append(f"no_fallback:{name}")
                continue
            host = _host(url)
            if host is None or host[0] == "none":
                found.append(f"server_field_unset:{name}")
            elif host not in allowed:
                raise ShimError("foreign_host", name)
    except ShimError:
        raise
    except Exception as err:  # noqa: BLE001 - could not check: keep Cloud stopped
        raise ShimError("probe_failed", type(err).__name__) from None
    return found


class _Stub:
    """Stands in for Core's Cloud client during the probe: every attribute
    and call answers with another stub, so the SDK can be built offline."""

    def __getattr__(self, name: str):
        if name.startswith("__"):
            raise AttributeError(name)
        return _Stub()

    def __call__(self, *_args, **_kwargs):
        return _Stub()


def _build_offline(factory, kwargs: dict):
    """Build hass_nabucasa.Cloud with a stub client on a private event loop
    (some SDK parts may want a running loop), in its own thread."""
    import asyncio  # noqa: PLC0415
    import threading  # noqa: PLC0415

    result = {}

    def run():
        loop = asyncio.new_event_loop()
        try:
            async def build():
                return factory(_Stub(), **kwargs)

            result["cloud"] = loop.run_until_complete(asyncio.wait_for(build(), 10))
        except BaseException as err:  # noqa: BLE001 - reported below
            result["error"] = err
        finally:
            try:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            except BaseException:  # noqa: BLE001 - cleanup only
                pass
            finally:
                loop.close()

    worker = threading.Thread(target=run, name="selfhost_cloud_probe", daemon=True)
    worker.start()
    worker.join(15)
    if "cloud" not in result:
        error = result.get("error")
        raise ShimError("probe_failed", type(error).__name__ if error else "timeout")
    return result["cloud"]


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
    display = False
    for field in DISPLAY_MANIFEST_FIELDS:
        if isinstance(built_in.get(field), str) and built_in[field] != manifest.get(field):
            manifest[field] = built_in[field]
            display = True
    if changed or display:
        _write(manifest_path, (json.dumps(manifest, indent=2) + "\n").encode())
    if changed:
        restart.append("manifest")
    return restart


def prepare(config_dir: str, conf: dict | None) -> list[str]:
    """Validate, patch and self-repair; runs in the executor before setup."""
    global voice_state, warnings  # noqa: PLW0603
    warnings = []
    deps = _dependencies()
    settings = load_settings(config_dir)
    if not conf or conf.get("mode") != "development":
        raise ShimError("cloud_mode")
    if "https://" + str(conf.get("api_server", "")).rstrip("/") != settings.url:
        raise ShimError("api_server_mismatch")
    cognito_auth, found = check_patch_point(deps.rules)
    try:
        restart = sync_package()
    except (OSError, ValueError) as err:
        # Login is still safe; only translations or platforms may be stale.
        # A restart cannot fix this, so it is a warning, not a restart request.
        restart = []
        found.append(f"sync_failed:{type(err).__name__}")
    patch(cognito_auth, settings)
    # A refusal here leaves the local login in place: nothing in this process
    # can reach AWS, and Cloud is not started.
    found += probe_hosts(settings, conf, cognito_auth)
    warnings = found
    voice_state = setup_voice(config_dir)
    return restart


def server_actions(config_dir: str, timeout: float = 10.0) -> dict | None:
    """Compare the server's service list with this SDK, or None if unknown.

    missing: actions the server does not list. hass-nabucasa then ignores
    the whole list and uses its built-in addresses on the configured hosts.
    placeholders: actions the server lists only to keep the list valid; those
    features answer "not supported". foreign: actions on another host.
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
            document = json.loads(response.read(262144))
        actions = document.get("actions")
        placeholders = document.get("selfhost_placeholders", [])
        snitun = document.get("selfhost_snitun")
    except Exception:  # noqa: BLE001 - unknown is not a finding
        return None
    if not wanted or not isinstance(actions, dict):
        return None
    home = _host(settings.url)
    foreign = sorted(name for name in wanted & set(actions)
                     if not isinstance(actions[name], str) or _host(actions[name]) != home)
    if not isinstance(placeholders, list):
        placeholders = []
    placeholders = [name for name in placeholders if isinstance(name, str)]
    result = {"missing": sorted(wanted - set(actions)),
              "placeholders": sorted(str(name) for name in placeholders if name in wanted)[:50],
              "foreign": foreign}
    if isinstance(snitun, dict):
        # Only small integers: the tunnel protocol versions the server speaks.
        result["snitun"] = {key: value for key, value in snitun.items()
                            if key in ("protocol", "max_protocol") and type(value) is int and 0 <= value < 1000}
    return result


def server_missing_actions(config_dir: str, timeout: float = 10.0) -> list[str] | None:
    """SDK discovery actions the server does not list, or None if unknown."""
    result = server_actions(config_dir, timeout)
    return None if result is None else result["missing"]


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
                 voice: str = "off", detail: str = "", warnings: list[str] | None = None) -> None:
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
        "detail": detail[:200],
        "restart_needed": restart or [],
        "voice": voice,
        "warnings": [str(item)[:120] for item in (warnings or [])][:30],
        "updated": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    _write(Path(config_dir) / SETTINGS_DIR / STATUS_FILE, (json.dumps(status, indent=2) + "\n").encode())
