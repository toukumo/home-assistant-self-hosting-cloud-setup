"""Login client for the self-hosted Cloud server.

hass-nabucasa normally builds a pycognito client that talks to AWS. The shim
replaces that factory so the same calls reach the self-hosted server instead.
Every failure is raised as a botocore ClientError, the type hass-nabucasa
already maps to its own errors:

- 401/403 become NotAuthorizedException (hass-nabucasa logs out, as it would
  for a revoked AWS session).
- Network errors, 429 and 5xx become EndpointConnectionError, so a server
  outage never logs anyone out or clears stored tokens.
- Anything else, including an invalid token, becomes an unknown error.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import ssl
import time
import urllib.error
import urllib.request

from botocore.exceptions import ClientError
import jwt

# Every attribute hass-nabucasa may use on the object the factory returns;
# selfhost_rules refuses or degrades when the SDK uses anything else.
from .selfhost_rules import SUPPORTED_CALLS  # noqa: F401

AUDIENCE = "ha-cloud-clone"
TIMEOUT = 15
MAX_RESPONSE = 65536

@dataclass(frozen=True)
class Settings:
    """Connection details for the self-hosted server."""

    url: str
    public_key: bytes
    tls: ssl.SSLContext


def error(code: str, message: str) -> ClientError:
    """Build the error type hass-nabucasa expects from the login client."""
    return ClientError({"Error": {"Code": code, "Message": message}}, "SelfHostedLogin")


def _unsupported(*_args, **_kwargs):
    raise error("NotSupported", "Accounts are managed by the server administrator.")


def _fallback(name: str):
    """Any call a newer SDK adds gets a handled "not supported" error.

    NotSupported is not one of hass-nabucasa's known AWS codes, so it maps to
    an unknown error: never a logout. Private names stay AttributeError.
    """
    if name.startswith("_"):
        raise AttributeError(name)
    return _unsupported


class _AccountService:
    """Stands in for the boto3 Cognito client; account changes are server-side."""

    resend_confirmation_code = staticmethod(_unsupported)

    def __getattr__(self, name: str):
        return _fallback(name)


class LocalCognito:
    """The subset of pycognito.Cognito that hass-nabucasa uses."""

    client_id = "selfhost"
    register = staticmethod(_unsupported)
    respond_to_software_token_mfa_challenge = staticmethod(_unsupported)

    def __getattr__(self, name: str):
        return _fallback(name)

    def __init__(
        self,
        settings: Settings,
        username: str | None = None,
        access_token: str | None = None,
        refresh_token: str | None = None,
        **_ignored,
    ) -> None:
        self._settings = settings
        self.username = username
        self.access_token = access_token
        self.refresh_token = refresh_token
        self.id_token: str | None = None
        self.client = _AccountService()

    def _post(self, path: str, payload: dict) -> dict:
        request = urllib.request.Request(
            self._settings.url + path,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(
                request, context=self._settings.tls, timeout=TIMEOUT
            ) as response:
                body = response.read(MAX_RESPONSE + 1)
        except urllib.error.HTTPError as err:
            err.close()
            if err.code in (401, 403):
                raise error("NotAuthorizedException", "Invalid self-hosted credentials") from None
            if err.code == 429 or err.code >= 500:
                raise error("EndpointConnectionError", f"Server unavailable ({err.code})") from None
            raise error("UnknownError", f"Unexpected server response ({err.code})") from None
        except (OSError, ValueError):
            # URLError, TLS failures and timeouts are OSError subclasses.
            raise error("EndpointConnectionError", "Cannot reach the self-hosted Cloud server") from None
        if len(body) > MAX_RESPONSE:
            raise error("UnknownError", "Server response too large")
        try:
            values = json.loads(body)
        except ValueError:
            raise error("UnknownError", "Invalid server response") from None
        if not isinstance(values, dict):
            raise error("UnknownError", "Invalid server response")
        return values

    def _decode(self, token: str, use: str) -> dict:
        claims = jwt.decode(
            token,
            self._settings.public_key,
            algorithms=["RS256"],
            issuer=self._settings.url,
            audience=AUDIENCE,
            options={"require": ["exp"]} if use == "access" else {},
        )
        if claims.get("token_use") != use:
            raise jwt.InvalidTokenError("Unexpected token type")
        return claims

    def _accept(self, values: dict) -> None:
        try:
            id_token, access_token = values["id_token"], values["access_token"]
            self._decode(id_token, "id")
            self._decode(access_token, "access")
        except (KeyError, TypeError, jwt.PyJWTError):
            raise error("UnknownError", "Server returned an invalid token") from None
        refresh_token = values.get("refresh_token", self.refresh_token)
        if "refresh_token" in values and (not isinstance(refresh_token, str) or not refresh_token):
            raise error("UnknownError", "Server returned an invalid refresh token")
        self.id_token, self.access_token, self.refresh_token = id_token, access_token, refresh_token

    def authenticate(self, password: str) -> None:
        self._accept(self._post("/auth/login", {"email": self.username, "password": password}))

    def renew_access_token(self) -> None:
        if not self.refresh_token:
            raise error("NotAuthorizedException", "No refresh token")
        self._accept(self._post("/auth/refresh", {"refresh_token": self.refresh_token}))

    def check_token(self, renew: bool = False) -> bool:
        """Return True when the access token needs renewal, like pycognito."""
        try:
            claims = self._decode(self.access_token, "access")
            expired = int(claims["exp"]) <= time.time() + 60
        except (jwt.PyJWTError, TypeError, ValueError, KeyError):
            expired = True
        if expired and renew:
            self.renew_access_token()
        return expired

    def initiate_forgot_password(self) -> None:
        self._post("/auth/password/request", {"email": self.username})
