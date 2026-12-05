"""Self-hosted login for the built-in Home Assistant Link integration
(called Home Assistant Cloud before 2026.12; the domain is still "cloud").

Home Assistant's own Link integration does all the work. This package only
swaps the login client for one that talks to the self-hosted server, before
the built-in setup runs, and (when configured) answers Link voice requests
with the home's own Wyoming services. It also puts Self-hosted Link wording into
Link's notices and screens (selfhost_ui). If that swap cannot be made safely, Link stays
stopped and a notification explains what to do; stored tokens are untouched.

The HAOS app "Self-hosted Link" installs, checks and repairs these files.
Do not edit them by hand.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
import logging
import os
import tempfile
import time

from homeassistant.components import cloud as _builtin, persistent_notification
from homeassistant.core import HomeAssistant
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.helpers.typing import ConfigType

try:
    from . import selfhost_guard
except Exception as _err:  # noqa: BLE001 - reported by async_setup, Cloud stays stopped
    selfhost_guard = None
    _IMPORT_ERROR = f"selfhost_guard:{type(_err).__name__}"
    del _err

_LOGGER = logging.getLogger(__name__)
DOMAIN = "cloud"
NOTIFICATION_ID = "selfhost_cloud_shim"
VOICE_NOTIFICATION_ID = "selfhost_cloud_voice"
# Same as selfhost_guard.SHIM_VERSION (a test keeps them equal); used only
# when selfhost_guard itself cannot be imported.
SHIM_VERSION = "1.6.0"
SERVER_CHECK_SECONDS = 3600


def __getattr__(name: str):
    """Everything except setup comes from the built-in integration."""
    return getattr(_builtin, name)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Swap the login client, then run the built-in setup."""
    config_dir = hass.config.config_dir
    if selfhost_guard is None:
        _LOGGER.error("Self-hosted Link did not start (import_failed): %s", _IMPORT_ERROR)
        await hass.async_add_executor_job(_fallback_status, config_dir, _IMPORT_ERROR)
        return False
    try:
        restart = await hass.async_add_executor_job(
            selfhost_guard.prepare, config_dir, config.get(DOMAIN)
        )
    except Exception as err:  # noqa: BLE001 - any doubt keeps Cloud stopped
        reason = getattr(err, "reason", "unexpected_error")
        detail = getattr(err, "detail", "") or ("" if hasattr(err, "reason") else type(err).__name__)
        _LOGGER.error("Self-hosted Link did not start (%s): %s", reason, err)
        await _status(hass, "failed_closed", reason, detail=detail)
        if await hass.async_add_executor_job(_app_installed, config_dir):
            # The app reads the status and gives the right advice for this reason.
            return False
        persistent_notification.async_create(
            hass,
            "Link was not started, to keep your login safe. "
            "Open the Self-hosted Link app and press Repair. "
            f"(code: {reason})\n\n"
            "로그인을 보호하려고 Link를 시작하지 않았습니다. "
            "Self-hosted Link 앱을 열고 복구를 누르세요.\n\n"
            "ログインを守るため Link を起動しませんでした。"
            "Self-hosted Link アプリを開いて修復を押してください。",
            title="Self-hosted Link",
            notification_id=NOTIFICATION_ID,
        )
        return False

    try:
        started = await _builtin.async_setup(hass, config)
    except Exception as err:  # noqa: BLE001 - a Core change; tell the app, keep Core up
        _LOGGER.exception("Built-in Home Assistant Cloud setup failed")
        await _status(hass, "builtin_setup_failed", type(err).__name__, restart)
        return False
    if not started:
        await _status(hass, "builtin_setup_failed", "returned_false", restart)
        return False
    # Cloud is running from here on: nothing below may stop it or raise.
    warnings = list(getattr(selfhost_guard, "warnings", []))
    voice = str(getattr(selfhost_guard, "voice_state", "off"))
    try:
        persistent_notification.async_dismiss(hass, NOTIFICATION_ID)
    except Exception:  # noqa: BLE001
        warnings.append("notification_unavailable")
    try:
        _turn_off_alexa(hass)
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning("Self-hosted Link could not keep Alexa off: %s", err)
        warnings.append("alexa_hook_unavailable")
    try:
        # Self-hosted Link wording in notices and on the Link screens (optional).
        from . import selfhost_ui  # noqa: PLC0415

        warnings.extend(selfhost_ui.install_notices(hass))
        warnings.extend(await selfhost_ui.async_setup_frontend(hass))
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning("Self-hosted Link wording is off: %s", err)
        warnings.append("ui_adapter_unavailable")
    try:
        await _voice_notice(hass, voice)
    except Exception:  # noqa: BLE001
        warnings.append("notification_unavailable")
    await _status(hass, "running", "", restart, voice, warnings=warnings)
    try:
        _track_connection(hass)
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning("Self-hosted Link connection monitor is off: %s", err)
        await _update(hass, monitor="unavailable")
    return True


async def _voice_notice(hass: HomeAssistant, voice: str) -> None:
    """Without the app, the shim explains a voice change itself."""
    if not voice.startswith("unavailable:"):
        persistent_notification.async_dismiss(hass, VOICE_NOTIFICATION_ID)
        return
    _LOGGER.warning("Self-hosted Link voice is off (%s)", voice)
    if await hass.async_add_executor_job(_app_installed, hass.config.config_dir):
        return  # the app notifies with the right advice
    persistent_notification.async_create(
        hass,
        "Link speech for your own voice services is off because Home Assistant changed. "
        "Remote access and login keep working. Update the Self-hosted Link app. "
        f"(code: {voice})\n\n"
        "Home Assistant가 바뀌어 집 음성 서비스로 가는 Link 음성을 껐습니다. "
        "원격 접속과 로그인은 그대로입니다. Self-hosted Link 앱을 업데이트하세요.\n\n"
        "Home Assistant が変わったため、自宅の音声サービスへの Link 音声を止めました。"
        "リモートアクセスとログインはそのままです。Self-hosted Link アプリを更新してください。",
        title="Self-hosted Link",
        notification_id=VOICE_NOTIFICATION_ID,
    )


def _track_connection(hass: HomeAssistant) -> None:
    """Record whether Cloud is really connected, for the app's watch."""
    try:
        cloud = hass.data[_builtin.DATA_CLOUD]
    except (AttributeError, KeyError):
        hass.async_create_task(_update(hass, monitor="unavailable"))
        return

    def facts() -> dict:
        values, degraded = {}, False
        for key, read in (("logged_in", lambda: cloud.is_logged_in),
                          ("iot_connected", lambda: cloud.iot.connected),
                          ("remote_connected", lambda: cloud.remote.is_connected)):
            try:
                value = read()
            except Exception:  # noqa: BLE001 - an SDK change only hides one fact
                value, degraded = None, True
            if callable(value) or not isinstance(value, (bool, type(None))):
                # A property became a method (or something else): unknown, not True.
                value, degraded = None, True
            values[key] = value
        values["monitor"] = "degraded" if degraded else "ok"
        return values

    checked = {"at": float("-inf")}  # monotonic() starts near 0 after a host boot

    def collect() -> dict:
        values = facts()
        if time.monotonic() - checked["at"] > SERVER_CHECK_SECONDS:
            try:
                result = selfhost_guard.server_actions(hass.config.config_dir)
            except Exception:  # noqa: BLE001 - the connection facts still get written
                result = None
            if result is not None:
                checked.update(at=time.monotonic(), result=result)
        if "result" in checked:
            values["server_missing"] = checked["result"]["missing"]
            values["server_placeholders"] = checked["result"]["placeholders"]
            values["server_foreign"] = checked["result"]["foreign"]
            if "snitun" in checked["result"]:
                values["server_snitun"] = checked["result"]["snitun"]
        return values

    async def record(*_args) -> None:
        try:
            await hass.async_add_executor_job(
                lambda: selfhost_guard.update_status(hass.config.config_dir, **collect()))
        except Exception as err:  # noqa: BLE001 - a missed beat shows as stale
            _LOGGER.debug("Could not record Cloud connection state: %s", err)

    try:
        _builtin.async_listen_connection_change(hass, record)
    except Exception:  # noqa: BLE001 - the timer below still records
        pass
    async_track_time_interval(hass, record, timedelta(minutes=5))
    # First look once Cloud has had time to connect after a start.
    async_call_later(hass, 120, record)


def _app_installed(config_dir: str) -> bool:
    return os.path.isfile(os.path.join(config_dir, ".selfhost-cloud", "install.json"))


async def _status(hass: HomeAssistant, state: str, reason: str, restart=None, voice: str = "off",
                  detail: str = "", warnings: list[str] | None = None) -> None:
    try:
        await hass.async_add_executor_job(
            lambda: selfhost_guard.write_status(hass.config.config_dir, state, reason, restart, voice,
                                                detail=detail, warnings=warnings))
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning("Could not record self-hosted Link status: %s", err)


async def _update(hass: HomeAssistant, **fields) -> None:
    try:
        await hass.async_add_executor_job(
            lambda: selfhost_guard.update_status(hass.config.config_dir, **fields))
    except Exception as err:  # noqa: BLE001
        _LOGGER.debug("Could not record self-hosted Link status: %s", err)


def _fallback_status(config_dir: str, detail: str) -> None:
    """Status without selfhost_guard: same schema, standard library only."""
    from homeassistant.const import __version__  # noqa: PLC0415

    status = {"schema": 1, "shim": SHIM_VERSION, "core": __version__, "hass_nabucasa": None,
              "state": "failed_closed", "reason": "import_failed", "detail": detail[:200],
              "restart_needed": [], "voice": "off", "warnings": [],
              "updated": datetime.now(UTC).isoformat(timespec="seconds")}
    folder = os.path.join(config_dir, "selfhost")
    try:
        os.makedirs(folder, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=folder, prefix=".selfhost-")
        with os.fdopen(fd, "w") as stream:
            json.dump(status, stream, indent=2)
        os.chmod(temporary, 0o644)
        os.replace(temporary, os.path.join(folder, "shim-status.json"))
    except OSError as err:
        _LOGGER.warning("Could not record self-hosted Link status: %s", err)


def _turn_off_alexa(hass: HomeAssistant) -> None:
    """Alexa is not offered by the self-hosted server; keep it switched off.

    Home Assistant itself can turn it on (for example the "Set up Amazon Alexa"
    button of the Link setup guide since 2026.12). A request to turn it on is
    changed to off before it is saved, so Core's Alexa code never starts. As a
    backstop it is also switched off at start, on every connect and after any
    preference change.

    Raises when Core changed something the hook uses, after installing every
    part that still works, so the caller records alexa_hook_unavailable.
    """
    prefs = hass.data[_builtin.DATA_CLOUD].client.prefs
    update = prefs.async_update

    async def _update_without_alexa(*args, **changes):
        if changes.get("alexa_enabled") is True:
            changes["alexa_enabled"] = False
        return await update(*args, **changes)

    prefs.async_update = _update_without_alexa

    async def _switch_off(_prefs=None) -> None:
        try:
            if prefs.alexa_enabled:
                await update(alexa_enabled=False)
        except Exception as err:  # noqa: BLE001 - never disturb Link
            _LOGGER.debug("Could not switch Alexa off: %s", err)

    hass.async_create_task(_switch_off())

    def _listen_connection() -> None:
        connected = _builtin.CloudConnectionState.CLOUD_CONNECTED

        async def _connected(state) -> None:
            if state is connected:
                await _switch_off()

        _builtin.async_listen_connection_change(hass, _connected)

    failed = []
    for listen in (_listen_connection, lambda: prefs.async_listen_updates(_switch_off)):
        try:
            listen()
        except Exception as err:  # noqa: BLE001 - keep the other backstops
            failed.append(f"{type(err).__name__}: {err}")
    if failed:
        raise RuntimeError("Alexa preference hook incomplete: " + "; ".join(failed))
