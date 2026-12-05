"""Self-hosted Link wording in Home Assistant's own Link notices and screens.

Both parts are optional and run after Link has started; neither can stop it.
Each returns warnings for the shim status instead of raising.

- Notices: hass-nabucasa's remote access notifications say "Home Assistant
  Cloud" and send the owner to the Nabu Casa account portal, which has nothing
  to do with a self-hosted server. Their texts (hass_nabucasa.const) are
  replaced, and Core's notification hook (CloudClient.user_message) rewrites
  the title and any message that still links to the portal.
- Frontend: selfhost-link-ui.js, next to this file, adjusts the Link screens
  (see that file). It is served from a static path whose name carries the
  file's hash, and loaded with frontend.add_extra_js_url. Home Assistant
  serves static paths and extra modules without a login, so that file holds
  UI text only.
"""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path
import re

_LOGGER = logging.getLogger(__name__)

TITLE = "Self-hosted Link"
SCRIPT = "selfhost-link-ui.js"
URL_PREFIX = "/selfhost_link/ui-"
DATA_KEY = "selfhost_link_ui"
PORTAL = "account.nabucasa.com"
PORTAL_LINK = re.compile(r"\[([^\]]*)\]\(\s*https?://(?:www\.)?account\.nabucasa\.com[^)]*\)")

# hass_nabucasa.const texts used by remote.py at call time (const.NAME).
NOTICES = {
    "MESSAGE_REMOTE_READY": (
        "Remote access through your Self-hosted Link server is ready. "
        "Manage it on the [Link remote access page](/config/cloud/remote).\n\n"
        "Self-hosted Link 서버를 통한 원격 접속이 준비됐습니다. "
        "[Link 원격 접속 화면](/config/cloud/remote)에서 관리하세요.\n\n"
        "Self-hosted Link サーバー経由のリモートアクセスの準備ができました。"
        "[Link のリモートアクセス画面](/config/cloud/remote)で管理できます。"
    ),
    "MESSAGE_REMOTE_SETUP": (
        "Self-hosted Link could not create the remote access certificate. "
        "It tries again by itself and tells you when remote access is ready.\n\n"
        "Self-hosted Link가 원격 접속 인증서를 만들지 못했습니다. "
        "스스로 다시 시도하고 원격 접속이 준비되면 알려 드립니다.\n\n"
        "Self-hosted Link はリモートアクセス用の証明書を作成できませんでした。"
        "自動で再試行し、準備ができたらお知らせします。"
    ),
    "MESSAGE_LOAD_CERTIFICATE_FAILURE": (
        "Self-hosted Link could not load the remote access certificate. "
        "It creates a new one by itself and tells you when remote access is ready.\n\n"
        "Self-hosted Link가 원격 접속 인증서를 읽지 못했습니다. "
        "스스로 새로 만들고 원격 접속이 준비되면 알려 드립니다.\n\n"
        "Self-hosted Link はリモートアクセス用の証明書を読み込めませんでした。"
        "自動で作り直し、準備ができたらお知らせします。"
    ),
}
# remote.py writes this one inline (identifier connect_remote_insecure).
INSECURE_ID = "connect_remote_insecure"
INSECURE = (
    "Remote access is off because your Self-hosted Link server marked this Home Assistant "
    "as insecure. Update Home Assistant; if this notice stays, ask your Link server administrator.\n\n"
    "Self-hosted Link 서버가 이 Home Assistant를 안전하지 않다고 표시해 원격 접속이 꺼졌습니다. "
    "Home Assistant를 업데이트하고, 알림이 계속되면 Link 서버 관리자에게 문의하세요.\n\n"
    "Self-hosted Link サーバーがこの Home Assistant を安全でないと判断したため、リモートアクセスを止めました。"
    "Home Assistant を更新し、この通知が続く場合は Link サーバーの管理者に問い合わせてください。"
)
# Titles hass-nabucasa gives its notifications.
OLD_TITLES = ("Home Assistant Cloud", "Home Assistant Link")


def install_notices(hass) -> list[str]:
    """Replace the notification texts; return warnings, never raise."""
    warnings: list[str] = []
    known: dict[str, str] = {}
    try:
        from hass_nabucasa import const  # noqa: PLC0415
    except Exception:  # noqa: BLE001 - only the wording is affected
        const = None
        warnings.append("notice_texts_unavailable:import")
    if const is not None:
        missing = []
        for name, text in NOTICES.items():
            value = getattr(const, name, None)
            if not isinstance(value, str):
                missing.append(name)
                continue
            known[value.strip()] = text
            known[text.strip()] = text
            try:
                setattr(const, name, text)
            except Exception:  # noqa: BLE001 - the hook below still rewrites it
                missing.append(name)
        if missing:
            warnings.append("notice_texts_unavailable:" + ",".join(missing))
    try:
        _hook(hass, known)
    except Exception as err:  # noqa: BLE001 - Core changed; texts above still apply
        _LOGGER.debug("Self-hosted Link notification hook is off: %s", err)
        warnings.append("notice_hook_unavailable")
    return warnings


def rewrite(identifier, title, message, known: dict[str, str] | None = None):
    """The title and message Self-hosted Link shows for one notification."""
    if isinstance(title, str) and title.startswith(OLD_TITLES):
        title = TITLE
    if isinstance(message, str):
        if identifier == INSECURE_ID:
            message = INSECURE
        elif known and message.strip() in known:
            message = known[message.strip()]
        elif PORTAL in message:
            # An unknown notice that points at the Nabu Casa portal: keep the text, drop the link.
            message = PORTAL_LINK.sub(r"\1", message)
    return title, message


def _hook(hass, known: dict[str, str]) -> None:
    from homeassistant.components import cloud  # noqa: PLC0415

    client = hass.data[cloud.DATA_CLOUD].client
    original = client.user_message
    if not callable(original):
        raise TypeError("user_message is not callable")
    if getattr(original, "__selfhost__", False):
        return

    def user_message(identifier, title, message, *args, **kwargs):
        try:
            title, message = rewrite(identifier, title, message, known)
        except Exception:  # noqa: BLE001 - show Core's own text rather than nothing
            pass
        return original(identifier, title, message, *args, **kwargs)

    user_message.__selfhost__ = True
    client.user_message = user_message
    if client.user_message is not user_message:
        raise TypeError("user_message cannot be replaced")


def script_url(data: bytes) -> str:
    """A versioned URL, so a browser never keeps an older adapter."""
    return URL_PREFIX + hashlib.sha256(data).hexdigest()[:16] + ".js"


async def async_setup_frontend(hass) -> list[str]:
    """Serve the screen adapter and ask the frontend to load it; return warnings."""
    try:
        path = Path(__file__).with_name(SCRIPT)
        data = await hass.async_add_executor_job(path.read_bytes)
        url = script_url(data)
        if hass.data.get(DATA_KEY) != url:
            from homeassistant.components.http import StaticPathConfig  # noqa: PLC0415

            await hass.http.async_register_static_paths([StaticPathConfig(url, str(path), False)])
            hass.data[DATA_KEY] = url
    except Exception as err:  # noqa: BLE001 - Link keeps Home Assistant's own wording
        _LOGGER.warning("Self-hosted Link screen adapter is off: %s", err)
        return ["ui_adapter_unavailable:" + type(err).__name__]

    from homeassistant.components import frontend  # noqa: PLC0415

    def add() -> None:
        frontend.add_extra_js_url(hass, url)

    if "frontend" in hass.config.components:
        try:
            add()
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Self-hosted Link screen adapter is off: %s", err)
            return ["ui_adapter_unavailable:" + type(err).__name__]
        return []
    try:
        from homeassistant.setup import async_when_setup  # noqa: PLC0415

        async def _frontend_ready(_hass, _component) -> None:
            try:
                add()
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning("Self-hosted Link screen adapter is off: %s", err)

        async_when_setup(hass, "frontend", _frontend_ready)
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning("Self-hosted Link screen adapter is off: %s", err)
        return ["ui_adapter_unavailable:" + type(err).__name__]
    return []
