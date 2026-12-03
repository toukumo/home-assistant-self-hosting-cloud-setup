"""Would the Cloud shim start on this hass-nabucasa and Core? Decided from source text.

The app runs this before Home Assistant offers a Core update, on files fetched
from PyPI and GitHub. Nothing here imports or runs the fetched code. The SDK
rules are the shim's own file (selfhost_rules.py, bundled with the app), so
the gate and the shim can never disagree.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
import re

HERE = Path(__file__).resolve().parent


def rules_paths(here: Path) -> list[Path]:
    """Where selfhost_rules.py is: app/shim in the image (/app/shim), or the shim in the repository."""
    paths = [here / "shim/selfhost_rules.py"]
    if len(here.parents) > 2:  # /app has only one parent
        paths.append(here.parents[2] / "thin_cloud/custom_components/cloud/selfhost_rules.py")
    return paths


def _load_rules():
    for path in rules_paths(HERE):
        if path.is_file():
            spec = importlib.util.spec_from_file_location("selfhost_rules", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    raise ImportError("selfhost_rules.py not found")


rules = _load_rules()
SUPPORTED_CALLS = rules.SUPPORTED_CALLS
# Reasons that make the shim keep Cloud stopped (the app's NEEDS_UPDATE and more).
BLOCKING = frozenset({"patch_point_missing", "patch_point_changed", "sdk_uses_aws", "sdk_dev_defaults",
                      "sdk_foreign_host", "snitun_unchecked",
                      "core_cloud_changed", "blocked_version", "failed_on_this_home", "remote_access_at_risk"})
# Names the shim uses from Core's built-in cloud integration but can do without.
OPTIONAL_CORE_NAMES = ("async_listen_connection_change", "DATA_CLOUD", "CloudConnectionState")


def check_sdk(files: dict[str, str]) -> list[str]:
    """Blocking reasons first, then warnings; files are paths inside hass_nabucasa/."""
    blocking, warnings = rules.check_sources(files)
    return blocking + warnings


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
