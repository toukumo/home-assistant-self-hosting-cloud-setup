"""Read the public connection file (ha-connection.json) made by the server.

The file holds only public material: the server URL, its public token key
and its CA certificate. Anything else is refused.
"""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
import json
import re

from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import load_pem_public_key

FILES = ("ca.pem", "jwt-public.pem", "selfhost.json", "configuration-fragment.yaml")
SERVER_FIELDS = ("api_server", "relayer_server", "account_link_server", "remotestate_server", "acme_server")
LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
HOST = re.compile(rf"(?:{LABEL}\.)+[a-z]{{2,63}}(?:/[A-Za-z0-9._~-]+)*")
MAX_FILE = 8192


@dataclass(frozen=True)
class Connection:
    url: str
    host: str
    ca: bytes
    jwt_public: bytes

    def settings(self) -> bytes:
        """selfhost/cloud.json read by the shim."""
        data = {"url": self.url, "jwt_public": "jwt-public.pem", "ca": "ca.pem"}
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
