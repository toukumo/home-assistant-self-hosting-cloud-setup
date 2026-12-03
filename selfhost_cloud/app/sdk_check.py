"""Would the Cloud shim start on this hass-nabucasa and Core? Decided from source text.

The app runs this before Home Assistant offers a Core update, on files fetched
from PyPI and GitHub. Nothing here imports or runs the fetched code. The rules
mirror the shim's own start checks (selfhost_guard.check_patch_point,
check_development_defaults and selfhost_voice.check_patch_point); test_gate
keeps the constants equal to the shim's.
"""

from __future__ import annotations

import ast
import re

# == selfhost_login.SUPPORTED_CALLS
SUPPORTED_CALLS = frozenset({
    "access_token", "authenticate", "check_token", "client", "client_id", "id_token",
    "initiate_forgot_password", "refresh_token", "register", "renew_access_token",
    "respond_to_software_token_mfa_challenge",
})
# == selfhost_voice.DISPATCH
DISPATCH = ('HANDLERS.get(message["handler"])', 'await handler(self.cloud, message.get("payload"))')
# Reasons that make the shim keep Cloud stopped (the app's NEEDS_UPDATE and more).
BLOCKING = frozenset({"patch_point_missing", "patch_point_changed", "sdk_uses_aws", "sdk_dev_defaults",
                      "core_cloud_changed", "blocked_version"})
AWS = re.compile(r"\b(pycognito|boto3|botocore)\b|_create_cognito_client")
DEF = re.compile(r"^[ \t]*(?:async[ \t]+)?def[ \t]+(\w+)[ \t]*\(", re.M)
# Names the shim uses from Core's built-in cloud integration but can do without.
OPTIONAL_CORE_NAMES = ("async_listen_connection_change", "DATA_CLOUD", "CloudConnectionState")


def _functions(source: str):
    """(name, text) for each def, up to the next def; good enough for these rules."""
    starts = list(DEF.finditer(source))
    for index, match in enumerate(starts):
        end = starts[index + 1].start() if index + 1 < len(starts) else len(source)
        yield match.group(1), source[match.start():end]


def _table(source: str, name: str) -> str | None:
    """Text of a top-level `NAME... = {...}` assignment, or None."""
    match = re.search(rf"^{name}\b[^\n=]*=", source, re.M)
    if not match:
        return None
    end = re.search(r"^\S", source[match.end():], re.M)
    return source[match.end(): match.end() + end.start()] if end else source[match.end():]


def _dev_defaults(const: str) -> list[str]:
    """Tables whose development entry may be non-empty; anything unclear counts.

    The shim refuses if DEFAULT_SERVERS or DEFAULT_VALUES has a non-empty
    "development" entry. Parsed with ast (never executed); keys may be literals
    or module-level string constants such as MODE_DEV.
    """
    try:
        tree = ast.parse(const)
    except (SyntaxError, ValueError):
        return _dev_defaults_text(const)
    strings, tables = {}, {}
    for node in tree.body:
        targets = node.targets if isinstance(node, ast.Assign) else [node.target] \
            if isinstance(node, ast.AnnAssign) and node.value is not None else []
        for target in targets:
            if isinstance(target, ast.Name):
                if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                    strings[target.id] = node.value.value
                if target.id in ("DEFAULT_SERVERS", "DEFAULT_VALUES"):
                    tables[target.id] = node.value
    found = []
    for name in ("DEFAULT_SERVERS", "DEFAULT_VALUES"):
        table = tables.get(name)
        if not isinstance(table, ast.Dict) or None in table.keys:
            found.append(name)
            continue
        for key, value in zip(table.keys, table.values):
            text = key.value if isinstance(key, ast.Constant) else strings.get(key.id) \
                if isinstance(key, ast.Name) else None
            if text is None:
                found.append(name)
                break
            if text == "development" and not (isinstance(value, ast.Dict) and not value.keys):
                found.append(name)
                break
    return found


def _dev_defaults_text(const: str) -> list[str]:
    """Fallback when this Python cannot parse a newer SDK's syntax."""
    found = []
    for table in ("DEFAULT_SERVERS", "DEFAULT_VALUES"):
        body = _table(const, table)
        if body is None:
            found.append(table)
            continue
        entries = re.findall(r"""(?:["']development["']|MODE_DEV)\s*:\s*(\{[^{}]*\}|[^,\n]+)""", body)
        if any(not re.fullmatch(r"\{\s*\}", re.sub(r"#[^\n]*", "", entry).strip()) for entry in entries):
            found.append(table)
    return found


def check_sdk(files: dict[str, str]) -> list[str]:
    """Reasons the shim would refuse or degrade; files are paths inside hass_nabucasa/."""
    reasons: list[str] = []
    package = files.get("auth/__init__.py", files.get("auth.py", ""))
    module = next((name for name in ("auth/cognito.py", "auth.py", "auth/__init__.py")
                   if re.search(r"^class CognitoAuth\b", files.get(name, ""), re.M)), None)
    if module is None or "CognitoAuth" not in package:
        return ["patch_point_missing:CognitoAuth"]
    source = files[module]
    factory = re.search(r"^[ \t]+def _create_cognito_client\(([^)]*)\)", source, re.M)
    if not factory:
        return ["patch_point_missing:_create_cognito_client"]
    if "**" not in factory.group(1):
        reasons.append("patch_point_changed:signature")
    unknown = set(re.findall(r"\bcognito\.([A-Za-z_]\w*)", source)) - SUPPORTED_CALLS
    if unknown:
        reasons.append("patch_point_changed:" + ",".join(sorted(unknown)))
    for name, text in _functions(source):
        if name not in ("_create_cognito_client", "_cached_cognito") and \
                re.search(r"\bpycognito\.Cognito\s*\(|\bboto3(\.\w+)+\s*\(", text):
            reasons.append("patch_point_changed:" + name)
    for name, text in sorted(files.items()):
        if name != module and AWS.search(text):
            reasons.append("sdk_uses_aws:" + name)
    reasons += [f"sdk_dev_defaults:{table}" for table in _dev_defaults(files.get("const.py", ""))]
    iot = files.get("iot.py", "")
    if "HANDLERS" not in iot or not all(line in iot for line in DISPATCH):
        reasons.append("voice_patch_point_changed")
    return reasons


def check_core(init_source: str, manifest: dict) -> tuple[list[str], str | None]:
    """Reasons from Core's cloud integration, and its hass-nabucasa pin."""
    # Blocking only for what the shim cannot do without: Core's setup entry point
    # and the YAML development mode with an api_server. Other names the shim
    # uses are optional there (it keeps Cloud running without them).
    reasons = []
    if "async def async_setup(" not in init_source:
        reasons.append("core_cloud_changed:async_setup")
    if "MODE_DEV" not in init_source and '"development"' not in init_source:
        reasons.append("core_cloud_changed:development_mode")
    if "CONF_API_SERVER" not in init_source and '"api_server"' not in init_source:
        reasons.append("core_cloud_changed:api_server")
    reasons += [f"core_cloud_note:{name}" for name in OPTIONAL_CORE_NAMES if name not in init_source]
    pin = None
    for requirement in manifest.get("requirements", []) if isinstance(manifest, dict) else []:
        match = re.fullmatch(r"hass-nabucasa==([0-9][0-9A-Za-z.+-]{0,40})", str(requirement))
        if match:
            pin = match.group(1)
    if pin is None:
        reasons.append("core_cloud_changed:hass-nabucasa")
    return reasons, pin


def blocking(reasons: list[str]) -> list[str]:
    return [reason for reason in reasons if reason.split(":", 1)[0] in BLOCKING]
