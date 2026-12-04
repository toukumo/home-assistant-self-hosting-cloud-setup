"""Source rules for hass-nabucasa, shared by the shim and the app's update gate.

The shim runs them on the installed SDK before Cloud starts; the app runs the
same file on a downloaded SDK before a Core update is installed. Pure Python
standard library: the checked code is parsed, never imported or run.

check_sources() returns (blocking, warnings). Blocking means the login swap
could miss a path to AWS, so Cloud must stay stopped. Warnings mean one
feature is off while Cloud keeps running.
"""

from __future__ import annotations

import ast
import re

# Every attribute hass-nabucasa may use on the object the login factory returns.
SUPPORTED_CALLS = frozenset({
    "access_token", "authenticate", "check_token", "client", "client_id", "id_token",
    "initiate_forgot_password", "refresh_token", "register", "renew_access_token",
    "respond_to_software_token_mfa_challenge",
})
# Calls on the account client (cognito.client.<name>).
CLIENT_CALLS = frozenset({"resend_confirmation_code"})
# Account-management flows. A new call only there turns that flow off (the
# shim answers it with a handled "not supported" error); logins and token
# refreshes never meet it, so Cloud keeps running.
OPTIONAL_FLOWS = frozenset({"async_register", "async_resend_email_confirm", "async_forgot_password"})
FACTORY = "_create_cognito_client"
FACTORY_HELPERS = frozenset({FACTORY, "_cached_cognito"})
AWS_MODULES = frozenset({"pycognito", "boto3", "botocore"})
# Error classes only (except clauses, isinstance); they build no client.
ALLOWED_IMPORTS = frozenset({"botocore.exceptions", "pycognito.exceptions"})
AWS_TEXT = ("amazonaws.com", "cognito-idp")
# For files the checker's Python cannot parse: imports of AWS libraries (other
# than their exception classes), the login factory helpers, dynamic imports and
# AWS endpoints. Mentions such as "CognitoAuth" or "cognito:username" are fine.
AWS_TEXT_USE = re.compile(
    r"^[ \t]*(?:import|from)[ \t]+(?!(?:botocore|pycognito)\.exceptions\b)(?:aws\w*|\w*boto\w*|\w*cognito\w*)\b"
    r"|_create_cognito_client|_cached_cognito|__import__|importlib|amazonaws|cognito-idp", re.I | re.M)
DEV_TABLES = ("DEFAULT_SERVERS", "DEFAULT_VALUES")
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _dotted(node) -> str:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return ""


def _owners(tree):
    """(name, node) for each function at module level or directly in a class."""
    for node in tree.body:
        if isinstance(node, FUNCTIONS):
            yield node.name, node
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, FUNCTIONS):
                    yield item.name, item


def _cognito_uses(tree):
    """{(owner, kind, name)}: kind is "call" for cognito.X, "client" for cognito.client.X."""
    seen, claimed = set(), set()

    def visit(owner, root):
        for node in ast.walk(root):
            if not isinstance(node, ast.Attribute) or id(node) in claimed:
                continue
            claimed.add(id(node))
            if isinstance(node.value, ast.Name) and node.value.id == "cognito":
                seen.add((owner, "call", node.attr))
            elif (isinstance(node.value, ast.Attribute) and node.value.attr == "client"
                  and isinstance(node.value.value, ast.Name) and node.value.value.id == "cognito"):
                seen.add((owner, "client", node.attr))

    for owner, node in _owners(tree):
        visit(owner, node)
    visit("<module>", tree)  # anything outside a function is never optional
    return seen


def _check_module(tree) -> tuple[list[str], list[str]]:
    blocking, warnings = [], []
    auth = next((node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "CognitoAuth"), None)
    if auth is None:
        return ["patch_point_missing:CognitoAuth"], []
    factory = next((item for item in auth.body if isinstance(item, FUNCTIONS) and item.name == FACTORY), None)
    if factory is None:
        return [f"patch_point_missing:{FACTORY}"], []
    if isinstance(factory, ast.AsyncFunctionDef) or factory.decorator_list:
        blocking.append("patch_point_changed:factory")
    elif factory.args.kwarg is None:
        blocking.append("patch_point_changed:signature")
    unknown, optional = set(), set()
    for owner, kind, name in _cognito_uses(tree):
        known = SUPPORTED_CALLS if kind == "call" else CLIENT_CALLS
        if name in known:
            continue
        label = name if kind == "call" else f"client.{name}"
        (optional if owner in OPTIONAL_FLOWS else unknown).add(label)
    if unknown:
        blocking.append("patch_point_changed:" + ",".join(sorted(unknown)))
    if optional:
        warnings.append("unsupported_cognito_calls:" + ",".join(sorted(optional)))
    # Only the factory (and its cache helper) may reach an AWS client: any use
    # (a call, or passing it on as a value) elsewhere, including module-level
    # code, keeps Cloud stopped. Type annotations are only names.
    aws_names = _aws_names(tree)
    for owner, node in [*_owners(tree), ("<module>", tree)]:
        if owner in FACTORY_HELPERS:
            continue
        skip = _skipped(node, tree)
        for item in ast.walk(node):
            if id(item) in skip:
                continue
            if isinstance(item, (ast.Name, ast.Attribute)) and _aws_reference(item, aws_names):
                blocking.append(f"patch_point_changed:{owner}")
                break
    return blocking, warnings


def _aws_names(tree) -> dict[str, str]:
    """Local name -> module path, for every name bound to pycognito/boto3/botocore code."""
    names = {module: module for module in AWS_MODULES}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] in AWS_MODULES:
                    if alias.asname:
                        names[alias.asname] = alias.name
                    else:
                        names[alias.name.split(".")[0]] = alias.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level \
                and node.module.split(".")[0] in AWS_MODULES:
            for alias in node.names:
                names[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return names


# AWS library names that build no client: request settings and error classes.
AWS_ALLOWED = ("botocore.config", "botocore.UNSIGNED", "botocore.exceptions", "pycognito.exceptions")


def _aws_reference(node, aws_names: dict[str, str]) -> bool:
    """Anything from the AWS libraries except settings and error classes (an allowlist)."""
    name = _dotted(node)
    if not name:
        return False
    first, _, rest = name.partition(".")
    if first == FACTORY and isinstance(node, ast.Name):
        return True  # the factory as a bare value escapes the class-level swap
    if name.endswith("." + FACTORY) and first not in ("self", "cls"):
        return True  # e.g. CognitoAuth._create_cognito_client captured before the swap
    if "_cached_cognito" in name.split("."):
        return True
    if first not in aws_names:
        return False
    full = aws_names[first] + ("." + rest if rest else "")
    return not any(full == allowed or full.startswith(allowed + ".") for allowed in AWS_ALLOWED)


def _skipped(root, tree) -> set[int]:
    """Nodes that are only type annotations, or belong to the factory helpers."""
    skip = set()

    def drop(node):
        if node is not None:
            skip.update(id(child) for child in ast.walk(node))

    for node in ast.walk(root):
        if isinstance(node, ast.AnnAssign):
            drop(node.annotation)
        elif isinstance(node, ast.arg):
            drop(node.annotation)
        elif isinstance(node, FUNCTIONS):
            drop(node.returns)
            if root is tree and node in [n for _, n in _owners(tree)]:
                drop(node)  # functions are checked on their own; here only module-level code
        elif isinstance(node, ast.ClassDef) and root is tree:
            for item in node.body:
                if isinstance(item, FUNCTIONS):
                    drop(item)
    # Inner attributes of a dotted name are checked through the outer one.
    for node in ast.walk(root):
        if isinstance(node, ast.Attribute):
            child = node.value
            while isinstance(child, ast.Attribute):
                skip.add(id(child))
                child = child.value
            skip.add(id(child))
    return skip


NABUCASA_DOMAINS = ("nabucasa.com", "nabu.casa")
# The Nabu Casa web portal is only linked in messages; nothing is sent there.
NABUCASA_LINK = re.compile(r"(?<![a-z0-9.-])account\.nabucasa\.com(?![a-z0-9-])", re.I)


def nabucasa_hosts(tree, name: str) -> list[str]:
    """Pieces of SDK text naming a Nabu Casa domain, apart from portal links and
    the production server table (which development mode never uses; see
    dev_defaults). Any piece counts, so hosts split across f-strings or
    concatenation, or a domain kept in a constant, are found too."""
    skip = set()
    if name == "const.py":
        for node in tree.body:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target] \
                if isinstance(node, ast.AnnAssign) else []
            if any(isinstance(t, ast.Name) and t.id in DEV_TABLES for t in targets) and node.value is not None:
                skip.update(id(child) for child in ast.walk(node.value))
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip:
            text = NABUCASA_LINK.sub("", node.value).lower()
            for domain in NABUCASA_DOMAINS:
                if domain in text:
                    found.append(domain)
    return sorted(set(found))


def production_tables(tree, name: str) -> bool:
    """True if code reads the production server/value tables other than as
    TABLE[mode] (the one lookup Cloud uses, which is empty in development)."""
    if name == "const.py":
        return False
    allowed = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id in DEV_TABLES \
                and isinstance(node.slice, ast.Name) and node.slice.id == "mode":
            allowed.add(id(node.value))
    return any(isinstance(node, ast.Name) and node.id in DEV_TABLES and id(node) not in allowed
               for node in ast.walk(tree)) or any(
        isinstance(node, ast.Attribute) and node.attr in DEV_TABLES for node in ast.walk(tree))


def _module_aws_text(tree) -> bool:
    """AWS endpoints or other AWS client libraries in the login module, outside the factory helpers."""
    helpers = [node for owner, node in _owners(tree) if owner in FACTORY_HELPERS]
    skip = {id(child) for node in helpers for child in ast.walk(node)}
    for node in ast.walk(tree):
        if id(node) in skip:
            continue
        if isinstance(node, ast.Constant) and isinstance(node.value, str) \
                and any(text in node.value for text in AWS_TEXT):
            return True
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            modules = [alias.name for alias in node.names] if isinstance(node, ast.Import) else [node.module or ""]
            if any(_other_aws_library(module) for module in modules) and not (
                    isinstance(node, ast.ImportFrom) and node.level):
                return True
    return False


def _other_aws_library(module: str) -> bool:
    """AWS client packages besides the three the shim knows (aiobotocore, aioboto3, ...)."""
    root = module.split(".")[0].lower()
    return root not in AWS_MODULES and ("boto" in root or "cognito" in root or root.startswith("aws"))


def _uses_aws(tree) -> bool:
    """True if a file other than the login module can reach AWS by itself."""
    for node in ast.walk(tree):
        if isinstance(node, (ast.ImportFrom, ast.Import)) \
                and any(alias.name in FACTORY_HELPERS or alias.name.split(".")[-1] in FACTORY_HELPERS
                        for alias in node.names):
            return True  # e.g. `from .cognito import _cached_cognito as client`
        if isinstance(node, ast.ImportFrom) and node.module and not node.level:
            if node.module.split(".")[0] in AWS_MODULES and node.module not in ALLOWED_IMPORTS:
                return True
            if _other_aws_library(node.module):
                return True
        elif isinstance(node, ast.Import):
            if any(alias.name.split(".")[0] in AWS_MODULES or _other_aws_library(alias.name)
                   for alias in node.names):
                return True
        elif isinstance(node, ast.Call):
            name = _dotted(node.func)
            if (name == "__import__" or name.endswith("import_module")) and node.args:
                first = node.args[0]
                if isinstance(first, ast.Constant) and isinstance(first.value, str) \
                        and first.value.split(".")[0] in AWS_MODULES:
                    return True
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if any(text in node.value for text in (*AWS_TEXT, *FACTORY_HELPERS)):
                return True
        elif isinstance(node, ast.Attribute) and node.attr in FACTORY_HELPERS:
            return True
        elif isinstance(node, ast.Name) and node.id in FACTORY_HELPERS:
            return True
    return False


def dev_defaults(const: str) -> list[str]:
    """Tables whose development entry may be non-empty; anything unclear counts."""
    try:
        tree = ast.parse(const)
    except (SyntaxError, ValueError):
        return dev_defaults_text(const)
    strings, tables = {}, {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Name):
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    strings[target.id] = value.value
                if target.id in DEV_TABLES:
                    tables[target.id] = value
    found = []
    for name in DEV_TABLES:
        table = tables.get(name)
        if not isinstance(table, ast.Dict) or None in table.keys:
            found.append(name)
            continue
        for key, value in zip(table.keys, table.values):
            if isinstance(key, ast.Constant):
                text = key.value
            elif isinstance(key, ast.Name):
                text = strings.get(key.id)
            else:
                text = None
            if text is None or (text == "development" and not (isinstance(value, ast.Dict) and not value.keys)):
                found.append(name)
                break
    return found


def dev_defaults_text(const: str) -> list[str]:
    """Fallback when this Python cannot parse a newer SDK's syntax."""
    found = []
    for table in DEV_TABLES:
        match = re.search(rf"^{table}\b[^\n=]*=", const, re.M)
        if not match:
            found.append(table)
            continue
        end = re.search(r"^\S", const[match.end():], re.M)
        body = const[match.end(): match.end() + end.start()] if end else const[match.end():]
        entries = re.findall(r"""(?:["']development["']|MODE_DEV)\s*:\s*(\{[^{}]*\}|[^,\n]+)""", body)
        if any(not re.fullmatch(r"\{\s*\}", re.sub(r"#[^\n]*", "", entry).strip()) for entry in entries):
            found.append(table)
    return found


def check_sources(files: dict[str, str], development: bool = True) -> tuple[list[str], list[str]]:
    """Rules over hass_nabucasa's files (paths inside the package -> text)."""
    package = files.get("auth/__init__.py", files.get("auth.py", ""))
    module = next((name for name in ("auth/cognito.py", "auth.py", "auth/__init__.py")
                   if re.search(r"^class CognitoAuth\b", files.get(name, ""), re.M)), None)
    if module is None or "CognitoAuth" not in package:
        return ["patch_point_missing:CognitoAuth"], []
    try:
        tree = ast.parse(files[module])
    except (SyntaxError, ValueError):
        return ["patch_point_changed:unparsable"], []
    blocking, warnings = _check_module(tree)
    for name, text in sorted(files.items()):
        try:
            parsed = tree if name == module else ast.parse(text)
        except (SyntaxError, ValueError):
            parsed = None
        if parsed is None:
            # Usually newer Python syntax than the checker runs (the app's own
            # Python can lag behind Core's). Text rules: stricter on AWS, and any
            # Nabu Casa domain except the account portal link counts.
            if AWS_TEXT_USE.search(text):
                blocking.append("sdk_uses_aws:" + name)
            plain = NABUCASA_LINK.sub("", text).lower()
            hosts = sorted({domain for domain in NABUCASA_DOMAINS if domain in plain})
            if hosts:
                blocking.append(f"sdk_foreign_host:{name}:" + ",".join(hosts))
            reads = re.sub(r"^[ \t]*from[ \t]+[.\w]+[ \t]+import[ \t]+(?:\([^)]*\)|[^\n]*)", "", text, flags=re.M)
            reads = re.sub(r"\b(?:%s)\[mode\]" % "|".join(DEV_TABLES), "", reads)
            if name != "const.py" and re.search(r"\b(?:%s)\b" % "|".join(DEV_TABLES), reads):
                # The production tables may only be read as TABLE[mode].
                blocking.append("sdk_dev_defaults:production_table:" + name)
            continue
        if name != module and _uses_aws(parsed):
            blocking.append("sdk_uses_aws:" + name)
        if name == module and _module_aws_text(parsed):
            blocking.append("sdk_uses_aws:" + name)
        if production_tables(parsed, name):
            blocking.append("sdk_dev_defaults:production_table:" + name)
        hosts = nabucasa_hosts(parsed, name)
        if hosts:
            # A fixed Nabu Casa address could carry a token past the owner's server.
            blocking.append(f"sdk_foreign_host:{name}:" + ",".join(hosts)[:120])
    if development:
        blocking += [f"sdk_dev_defaults:{table}" for table in dev_defaults(files.get("const.py", ""))]
    if "HANDLERS" not in files.get("iot.py", ""):
        warnings.append("voice_patch_point_missing")
    remote = files.get("remote.py", "")
    if remote and '"protocol_version"' not in remote and "'protocol_version'" not in remote:
        # The server tells the tunnel which protocol to use; this SDK may ignore it.
        warnings.append("snitun_protocol_not_read")
    return blocking, warnings
