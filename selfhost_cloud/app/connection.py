"""Read the public connection file (ha-connection.json) made by the server.

The file holds only public material: the server URL, its public token key
and its CA certificate. Anything else is refused.
"""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
import ipaddress
import json
import re
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import load_pem_public_key

FILES = ("ca.pem", "jwt-public.pem", "selfhost.json", "configuration-fragment.yaml")
SERVER_FIELDS = ("api_server", "relayer_server", "account_link_server", "remotestate_server", "acme_server")
LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
HOST = re.compile(rf"(?:{LABEL}\.)+[a-z]{{2,63}}(?:/[A-Za-z0-9._~-]+)*")
MAX_FILE = 8192
PROBE_LOOPBACK = False  # tests only: loopback in the app is not Home Assistant's host


VOICE_KEYS = (frozenset({"stt", "tts"}), frozenset({"stt", "tts", "tts_ja"}))
VOICE_URI = re.compile(r"tcp://(?:\[[0-9a-fA-F:]+\]|[0-9.]+):[0-9]{1,5}")
LOCAL_NETWORKS = tuple(ipaddress.ip_network(net) for net in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "fc00::/7", "::1/128"))


@dataclass(frozen=True)
class Connection:
    url: str
    host: str
    ca: bytes
    jwt_public: bytes
    # Local Wyoming services for Cloud voice, as sorted (name, tcp://IP:port) pairs.
    voice: tuple = ()

    def settings(self) -> bytes:
        """selfhost/cloud.json read by the shim."""
        data = {"url": self.url, "jwt_public": "jwt-public.pem", "ca": "ca.pem"}
        if self.voice:
            data["local_voice"] = dict(self.voice)
        return (json.dumps(data, indent=2) + "\n").encode()

    def fragment(self) -> str:
        """The cloud: block appended to configuration.yaml."""
        return "cloud:\n  mode: development\n" + "".join(
            f"  {field}: {self.host}\n" for field in SERVER_FIELDS
        )


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate field")
        result[key] = value
    return result


def parse(data: bytes) -> Connection:
    """Validate a connection file; raise ValueError with a plain reason."""
    try:
        bundle = json.loads(data, object_pairs_hook=_unique)
    except (UnicodeError, RecursionError, json.JSONDecodeError):
        raise ValueError("not_json") from None
    if (not isinstance(bundle, dict) or set(bundle) != {"schema", "files"} or bundle["schema"] != 1
            or not isinstance(bundle["files"], dict) or set(bundle["files"]) != set(FILES)):
        raise ValueError("not_connection_file")
    files = {}
    for name, value in bundle["files"].items():
        if not isinstance(value, str) or len(value) > 12000:
            raise ValueError("not_connection_file")
        try:
            files[name] = base64.b64decode(value, validate=True)
        except (ValueError, binascii.Error):
            raise ValueError("not_connection_file") from None
        if len(files[name]) > MAX_FILE:
            raise ValueError("not_connection_file")
    try:
        info = json.loads(files["selfhost.json"], object_pairs_hook=_unique)
    except (UnicodeError, json.JSONDecodeError):
        raise ValueError("not_connection_file") from None
    connection = validate(info.get("url") if isinstance(info, dict) else None,
                          files["ca.pem"], files["jwt-public.pem"])
    # The server writes the same block; a different one means a hand-edited file.
    if files["configuration-fragment.yaml"].decode("utf-8", "replace") != connection.fragment():
        raise ValueError("fragment_mismatch")
    return connection


def validate(url, ca_pem: bytes, jwt_pem: bytes) -> Connection:
    """Check the server address and public keys; raise ValueError(reason)."""
    if not isinstance(url, str) or not url.startswith("https://") or not HOST.fullmatch(url[8:]):
        raise ValueError("bad_server_address")
    host = url[8:]
    if host.split("/")[0].rsplit(".", 1)[-1] in {"test", "local", "localhost", "invalid", "example"}:
        raise ValueError("bad_server_address")
    try:
        ca = x509.load_pem_x509_certificate(ca_pem)
        is_ca = ca.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
        key = load_pem_public_key(jwt_pem)
    except (ValueError, x509.ExtensionNotFound):
        raise ValueError("bad_keys") from None
    if not is_ca or not isinstance(key, rsa.RSAPublicKey) or key.key_size < 2048:
        raise ValueError("bad_keys")
    return Connection(url, host, ca_pem, jwt_pem)


def probe_voice(uri: str, kind: str, timeout: float = 3.0) -> str:
    """Ask a Wyoming service to describe itself: ok, wrong_service or unreachable.

    Proves reachability and the advertised capability only; no audio is sent.
    """
    import socket  # noqa: PLC0415

    local_voice({"stt": uri, "tts": uri})  # same address rules; raises ValueError
    parts = urlsplit(uri)
    if ipaddress.ip_address(parts.hostname).is_loopback and not PROBE_LOOPBACK:
        # Loopback means Home Assistant's own host; this app has its own network.
        return "cannot_check_loopback"
    try:
        with socket.create_connection((parts.hostname, parts.port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall(b'{"type": "describe"}\n')
            stream = sock.makefile("rb")
            line = stream.readline(1024 * 1024 + 1)
            header = json.loads(line or b"null")
            if not isinstance(header, dict) or header.get("type") != "info":
                return "wrong_service"
            data = header.get("data") if isinstance(header.get("data"), dict) else {}
            length = header.get("data_length") or 0
            if type(length) is not int or length < 0:
                return "wrong_service"
            if length > 1024 * 1024:
                return "ok"  # A Wyoming service; its catalogue is just too large to read here.
            if length:
                extra = json.loads(stream.read(length))
                if isinstance(extra, dict):
                    data = {**data, **extra}
    except OSError:
        return "unreachable"
    except (ValueError, UnicodeError, RecursionError):
        return "wrong_service"
    programs = data.get("asr" if kind == "stt" else "tts")
    return "ok" if isinstance(programs, list) and programs else "wrong_service"


def local_voice(config) -> tuple:
    """Check a local_voice block (same rules as the shim); raise ValueError."""
    if not isinstance(config, dict) or frozenset(config) not in VOICE_KEYS:
        raise ValueError("bad_voice")
    for value in config.values():
        if not isinstance(value, str) or len(value) > 128 or not VOICE_URI.fullmatch(value):
            raise ValueError("bad_voice")
        try:
            uri = urlsplit(value)
            address = ipaddress.ip_address(uri.hostname or "")
            port = uri.port
        except ValueError:
            raise ValueError("bad_voice") from None
        if not port:
            raise ValueError("bad_voice")
        if not any(address in net for net in LOCAL_NETWORKS if net.version == address.version):
            raise ValueError("bad_voice")
    return tuple(sorted(config.items()))
