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
import ipaddress
import re
from urllib.parse import urlsplit

HANDLER = "selfhost_voice"
KEYS = (frozenset({"stt", "tts"}), frozenset({"stt", "tts", "tts_ja"}))
LOCAL_NETWORKS = tuple(ipaddress.ip_network(net) for net in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "fc00::/7", "::1/128"))
URI = re.compile(r"tcp://(?:\[[0-9a-fA-F:]+\]|[0-9.]+):[0-9]{1,5}")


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


def probe_dispatch(iot, handlers) -> None:
    """Send one message through the SDK's real message entry point.

    Pass only when a temporarily registered handler gets (cloud, payload) and
    its answer comes back with the same msgid. This tests behaviour, so a
    reformatted SDK still passes and a changed dispatch fails.
    """
    import asyncio  # noqa: PLC0415
    import logging  # noqa: PLC0415
    import threading  # noqa: PLC0415
    import uuid  # noqa: PLC0415

    name, mid, cloud, seen = "selfhost_probe_" + uuid.uuid4().hex, uuid.uuid4().hex, object(), []

    async def probe(cloud, payload):
        seen.append((cloud, payload))
        return {"ok": mid}

    async def run():
        sent = asyncio.get_running_loop().create_future()

        class Client:
            async def send_json(self, message):
                if not sent.done():
                    sent.set_result(message)

        stub = object.__new__(iot.CloudIoT)
        stub.cloud, stub.client, stub._response_handler = cloud, Client(), {}
        stub._logger = logging.getLogger(__name__ + ".probe")
        stub.async_handle_message({"msgid": mid, "handler": name, "payload": {"probe": mid}})
        return await sent

    result = {}

    def thread():
        # A private loop on its own thread: works whether or not the caller
        # already runs an event loop.
        loop = asyncio.new_event_loop()
        try:
            result["response"] = loop.run_until_complete(asyncio.wait_for(run(), 3))
        except Exception:  # noqa: BLE001 - any doubt turns voice off, never Cloud
            pass
        finally:
            loop.close()

    handlers[name] = probe
    try:
        worker = threading.Thread(target=thread, name="selfhost_voice_probe", daemon=True)
        worker.start()
        worker.join(5)
    finally:
        handlers.pop(name, None)
    response = result.get("response")
    if seen != [(cloud, {"probe": mid})] or response != {"msgid": mid, "payload": {"ok": mid}}:
        raise VoiceUnavailable("voice_probe_failed")


def check_patch_point():
    """Return the SDK handler registry if server messages still reach it."""
    try:
        from hass_nabucasa import iot  # noqa: PLC0415
    except ImportError:
        raise VoiceUnavailable("voice_patch_point_missing") from None
    handlers = getattr(iot, "HANDLERS", None)
    if not isinstance(handlers, dict) or not callable(getattr(handlers, "register", None)):
        raise VoiceUnavailable("voice_patch_point_missing")
    probe_dispatch(iot, handlers)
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


def check_wyoming(bridge, config: dict) -> None:
    """The bridge reads replies through the private AsyncClient._reader.

    Building a client does not connect, so this only checks that the wyoming
    library Core installed still builds clients with that attribute and still
    has the event reader the bridge calls.
    """
    try:
        client = bridge.AsyncClient.from_uri(config["stt"])
    except Exception:  # noqa: BLE001 - any doubt turns voice off, never Cloud
        raise VoiceUnavailable("voice_patch_point_missing") from None
    if not hasattr(client, "_reader") or not callable(getattr(bridge, "async_read_event", None)):
        raise VoiceUnavailable("voice_patch_point_missing")


def install(config: dict) -> None:
    """Point the bridge at the local services and register the handler."""
    handlers = check_patch_point()
    try:
        from aiohttp import web  # noqa: PLC0415

        from . import selfhost_voice_bridge as bridge  # noqa: PLC0415
    except ImportError:
        raise VoiceUnavailable("voice_library_missing") from None
    check_wyoming(bridge, config)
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
