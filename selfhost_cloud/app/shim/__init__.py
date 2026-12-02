"""Self-hosted login for the built-in Home Assistant Cloud integration.

Home Assistant's own Cloud integration does all the work. This package only
swaps the login client for one that talks to the self-hosted server, before
the built-in setup runs. If that swap cannot be made safely, Cloud stays
stopped and a notification explains what to do; stored tokens are untouched.

The HAOS app "Self-hosted Cloud" installs, checks and repairs these files.
Do not edit them by hand.
"""

from __future__ import annotations

import logging

from homeassistant.components import cloud as _builtin, persistent_notification
from homeassistant.core import HomeAssistant
from homeassistant.helpers.typing import ConfigType

from . import selfhost_guard

_LOGGER = logging.getLogger(__name__)
DOMAIN = "cloud"
NOTIFICATION_ID = "selfhost_cloud_shim"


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

    if not await _builtin.async_setup(hass, config):
        await _status(hass, "builtin_setup_failed", "", restart)
        return False
    persistent_notification.async_dismiss(hass, NOTIFICATION_ID)
    _turn_off_alexa(hass)
    await _status(hass, "running", "", restart)
    return True


async def _status(hass: HomeAssistant, state: str, reason: str, restart=None) -> None:
    try:
        await hass.async_add_executor_job(
            selfhost_guard.write_status, hass.config.config_dir, state, reason, restart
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
