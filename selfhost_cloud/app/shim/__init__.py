"""Self-hosted login for the built-in Home Assistant Cloud integration.

Home Assistant's own Cloud integration does all the work. This package only
swaps the login client for one that talks to the self-hosted server, before
the built-in setup runs, and (when configured) answers Cloud voice requests
with the home's own Wyoming services. If that swap cannot be made safely, Cloud stays
stopped and a notification explains what to do; stored tokens are untouched.

The HAOS app "Self-hosted Cloud" installs, checks and repairs these files.
Do not edit them by hand.
"""

from __future__ import annotations

import logging
import os

from datetime import timedelta

from homeassistant.components import cloud as _builtin, persistent_notification
from homeassistant.core import HomeAssistant
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.helpers.typing import ConfigType

from . import selfhost_guard

_LOGGER = logging.getLogger(__name__)
DOMAIN = "cloud"
NOTIFICATION_ID = "selfhost_cloud_shim"
VOICE_NOTIFICATION_ID = "selfhost_cloud_voice"


def __getattr__(name: str):
    """Everything except setup comes from the built-in integration."""
    return getattr(_builtin, name)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Swap the login client, then run the built-in setup."""
    config_dir = hass.config.config_dir
    try:
        restart = await hass.async_add_executor_job(
            selfhost_guard.prepare, config_dir, config.get(DOMAIN)
        )
    except Exception as err:  # noqa: BLE001 - any doubt keeps Cloud stopped
        reason = getattr(err, "reason", "unexpected_error")
        _LOGGER.error("Self-hosted Cloud did not start (%s): %s", reason, err)
        await _status(hass, "failed_closed", reason)
        if await hass.async_add_executor_job(_app_installed, config_dir):
            # The app reads the status and gives the right advice for this reason.
            return False
        persistent_notification.async_create(
            hass,
            "Home Assistant Cloud was not started, to keep your login safe. "
            "Open the Self-hosted Cloud app and press Repair. "
            f"(code: {reason})\n\n"
            "로그인을 보호하려고 Home Assistant Cloud를 시작하지 않았습니다. "
            "Self-hosted Cloud 앱을 열고 복구를 누르세요.\n\n"
            "ログインを守るため Home Assistant Cloud を起動しませんでした。"
            "Self-hosted Cloud アプリを開いて修復を押してください。",
            title="Self-hosted Cloud",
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
    persistent_notification.async_dismiss(hass, NOTIFICATION_ID)
    _turn_off_alexa(hass)
    voice = selfhost_guard.voice_state
    if voice.startswith("unavailable:"):
        _LOGGER.warning("Self-hosted Cloud voice is off (%s)", voice)
        persistent_notification.async_create(
            hass,
            "Cloud speech for your own voice services is off because Home Assistant changed. "
            "Remote access and login keep working. Update the Self-hosted Cloud app. "
            f"(code: {voice})\n\n"
            "Home Assistant이 바뀌어 집 음성 서비스로 가는 Cloud 음성을 껐습니다. "
            "원격 접속과 로그인은 그대로입니다. Self-hosted Cloud 앱을 업데이트하세요.\n\n"
            "Home Assistant が変わったため、自宅の音声サービスへの Cloud 音声を止めました。"
            "リモートアクセスとログインはそのままです。Self-hosted Cloud アプリを更新してください。",
            title="Self-hosted Cloud",
            notification_id=VOICE_NOTIFICATION_ID,
        )
    else:
        persistent_notification.async_dismiss(hass, VOICE_NOTIFICATION_ID)
    await _status(hass, "running", "", restart, voice)
    _track_connection(hass)
    return True


def _track_connection(hass: HomeAssistant) -> None:
    """Record whether Cloud is really connected, for the app's watch."""
    try:
        cloud = hass.data[_builtin.DATA_CLOUD]
    except (AttributeError, KeyError):
        return

    def facts() -> dict:
        values = {}
        for key, read in (("logged_in", lambda: cloud.is_logged_in),
                          ("iot_connected", lambda: cloud.iot.connected),
                          ("remote_connected", lambda: cloud.remote.is_connected)):
            try:
                values[key] = bool(read())
            except Exception:  # noqa: BLE001 - an SDK change only hides one fact
                values[key] = None
        return values

    checked = {}

    def collect() -> dict:
        values = facts()
        if "server" not in checked:
            missing = selfhost_guard.server_missing_actions(hass.config.config_dir)
            if missing is not None:
                checked["server"] = missing
        if "server" in checked:
            values["server_missing"] = checked["server"]
        return values

    async def record(*_args) -> None:
        try:
            await hass.async_add_executor_job(
                lambda: selfhost_guard.update_status(hass.config.config_dir, **collect()))
        except OSError as err:
            _LOGGER.debug("Could not record Cloud connection state: %s", err)

    try:
        _builtin.async_listen_connection_change(hass, record)
    except AttributeError:
        pass
    async_track_time_interval(hass, record, timedelta(minutes=5))
    # First look once Cloud has had time to connect after a start.
    async_call_later(hass, 120, record)


def _app_installed(config_dir: str) -> bool:
    return os.path.isfile(os.path.join(config_dir, ".selfhost-cloud", "install.json"))


async def _status(hass: HomeAssistant, state: str, reason: str, restart=None, voice: str = "off") -> None:
    try:
        await hass.async_add_executor_job(
            selfhost_guard.write_status, hass.config.config_dir, state, reason, restart, voice
        )
    except OSError as err:
        _LOGGER.warning("Could not record self-hosted Cloud status: %s", err)


def _turn_off_alexa(hass: HomeAssistant) -> None:
    """Alexa is not offered by the self-hosted server; keep it switched off."""
    try:
        prefs = hass.data[_builtin.DATA_CLOUD].client.prefs

        async def _connected(state) -> None:
            if state is _builtin.CloudConnectionState.CLOUD_CONNECTED and prefs.alexa_enabled:
                await prefs.async_update(alexa_enabled=False)

        _builtin.async_listen_connection_change(hass, _connected)
    except (AttributeError, KeyError) as err:
        _LOGGER.debug("Alexa preference hook unavailable: %s", err)
