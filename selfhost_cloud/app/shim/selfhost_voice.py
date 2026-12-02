"""Answer Cloud voice requests with the home's own Wyoming services.

The built-in Cloud speech-to-text and text-to-speech send audio to the
self-hosted server. When this home has local voice services, the server sends
each request back over the Cloud connection as a "selfhost_voice" message, and
this handler runs it against the services named in selfhost/cloud.json
("local_voice"). Only private LAN or loopback addresses are accepted.

Voice is optional: if it cannot be set up, Cloud still runs and the status
says why, so remote access and login are never stopped for voice.
"""

from __future__ import annotations

import base64
import inspect
import ipaddress
import re
from urllib.parse import urlsplit

HANDLER = "selfhost_voice"
KEYS = (frozenset({"stt", "tts"}), frozenset({"stt", "tts", "tts_ja"}))
LOCAL_NETWORKS = tuple(ipaddress.ip_network(net) for net in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "fc00::/7", "::1/128"))
URI = re.compile(r"tcp://(?:\[[0-9a-fA-F:]+\]|[0-9.]+):[0-9]{1,5}")
# The SDK lines that route a server message to a registered handler.
DISPATCH = ('HANDLERS.get(message["handler"])', 'await handler(self.cloud, message.get("payload"))')


class VoiceUnavailable(Exception):
    """Voice cannot be offered; reason is a stable code for the status file."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def endpoint(value) -> str:
    """Accept tcp://<private IP>:<port> only (no names, so no DNS lookups)."""
    if not isinstance(value, str) or len(value) > 128 or not URI.fullmatch(value):
        raise ValueError("expected tcp://IP:port")
    uri = urlsplit(value)
    if not uri.hostname or not uri.port or "%" in uri.hostname:
        raise ValueError("expected tcp://IP:port")
    address = ipaddress.ip_address(uri.hostname)
    if not any(address in net for net in LOCAL_NETWORKS if net.version == address.version):
        raise ValueError("not a private address")
    return value


def parse(config) -> dict | None:
    """Validate the local_voice block; None means voice is not configured."""
    if config is None:
        return None
    if not isinstance(config, dict) or frozenset(config) not in KEYS:
        raise ValueError("local_voice must name stt, tts and optionally tts_ja")
    return {key: endpoint(value) for key, value in config.items()}


def check_patch_point():
    """Return the SDK handler registry if server messages still reach it."""
    try:
        from hass_nabucasa import iot  # noqa: PLC0415
    except ImportError:
        raise VoiceUnavailable("voice_patch_point_missing") from None
    handlers = getattr(iot, "HANDLERS", None)
    if not isinstance(handlers, dict) or not callable(getattr(handlers, "register", None)):
        raise VoiceUnavailable("voice_patch_point_missing")
    dispatch = getattr(getattr(iot, "CloudIoT", None), "_async_handle_handler_message", None)
    try:
        source = inspect.getsource(dispatch)
    except (OSError, TypeError):
        raise VoiceUnavailable("voice_patch_point_changed") from None
    if not all(line in source for line in DISPATCH):
        raise VoiceUnavailable("voice_patch_point_changed")
    current = handlers.get(HANDLER)
    if current is not None and not getattr(current, "__selfhost__", False):
        raise VoiceUnavailable("voice_handler_taken")
    return handlers


class _Request:
    """The small part of an aiohttp request the voice bridge reads."""

    def __init__(self, payload: dict, limit: int) -> None:
        encoded = payload.get("body")
        if not isinstance(encoded, str) or len(encoded) > limit * 4 // 3 + 8:
            raise ValueError("voice request too large")
        self.body = base64.b64decode(encoded, validate=True)
        self.headers = {"X-Microsoft-OutputFormat": payload.get("output")}
        if "content_type" in payload:
            content_type = payload["content_type"]
            if not isinstance(content_type, str) or len(content_type) > 256:
                raise ValueError("invalid voice content type")
            self.headers["Content-Type"] = content_type
        self.query = {"language": payload.get("language")}

    async def read(self) -> bytes:
        return self.body


def install(config: dict) -> None:
    """Point the bridge at the local services and register the handler."""
    handlers = check_patch_point()
    try:
        from aiohttp import web  # noqa: PLC0415

        from . import selfhost_voice_bridge as bridge  # noqa: PLC0415
    except ImportError:
        raise VoiceUnavailable("voice_library_missing") from None
    bridge.STT_URI = config["stt"]
    bridge.TTS_URI = config["tts"]
    bridge.TTS_JA_URI = config.get("tts_ja", config["tts"])
    bridge.RELAY_PROVIDER = None

    async def handle(cloud, payload):
        if not isinstance(payload, dict):
            raise ValueError("invalid voice request")
        operation = payload.get("operation")
        if operation not in ("tts", "stt"):
            raise ValueError("unsupported voice operation")
        request = _Request(payload, bridge.MAX_AUDIO)
        response = await (bridge.tts(request) if operation == "tts" else bridge.stt(request))
        if not isinstance(response, web.Response) or response.status != 200:
            raise ValueError("voice execution failed")
        return {"body": base64.b64encode(response.body).decode(), "content_type": response.content_type}

    handle.__selfhost__ = True
    handlers[HANDLER] = handle
