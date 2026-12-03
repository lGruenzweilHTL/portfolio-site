"""Sign-in for /admin through Authelia (OpenID Connect).

The site is a confidential OIDC client: authorization code flow with PKCE,
client secret at the token endpoint. Identity and groups come from the
userinfo endpoint, fetched server-to-server over TLS with the fresh access
token, so no ID token signature has to be checked here. Only members of
ADMIN_OIDC_GROUP get a session.

Two cookies, both HMAC-signed with ADMIN_SESSION_SECRET:
  - `admin_login`: state, PKCE verifier and return path for one sign-in, ten
    minutes, path /admin.
  - `admin_session`: the signed-in user, ADMIN_SESSION_HOURS long.
Each is signed with its own purpose, so one can never stand in for the other.

No request header is trusted for identity. The old Cloudflare Access header
could be sent by anyone who reached the app directly on the LAN.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx
from fastapi import Request

from .config import settings

log = logging.getLogger(__name__)

SESSION_COOKIE = "admin_session"
LOGIN_COOKIE = "admin_login"
LOGIN_TTL_SECONDS = 600
CALLBACK_PATH = "/admin/callback"
SCOPES = "openid profile email groups"
HTTP_TIMEOUT_SECONDS = 10.0

_discovery: dict[str, Any] | None = None


class SignInError(Exception):
    """Sign-in failed. `status` and the message are safe to show the user."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass(frozen=True)
class LoginStart:
    redirect_url: str
    cookie_value: str


def configured() -> bool:
    return all((
        settings.admin_oidc_issuer,
        settings.admin_oidc_client_id,
        settings.admin_oidc_client_secret,
        settings.admin_session_secret,
    ))


def cookie_secure() -> bool:
    return settings.base_url.startswith("https://")


def redirect_uri() -> str:
    return settings.base_url.rstrip("/") + CALLBACK_PATH


# --- signed values ---------------------------------------------------------

def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _mac(purpose: str, payload: str) -> str:
    key = settings.admin_session_secret.encode("utf-8")
    return _b64(hmac.new(key, f"{purpose}.{payload}".encode("ascii"), hashlib.sha256).digest())


def sign(purpose: str, data: dict[str, Any], ttl_seconds: int) -> str:
    payload = _b64(json.dumps({**data, "exp": int(time.time()) + ttl_seconds}).encode("utf-8"))
    return f"{payload}.{_mac(purpose, payload)}"


def verify(purpose: str, value: str | None) -> dict[str, Any] | None:
    """The signed data, or None if missing, tampered with or expired."""
    if not value or not settings.admin_session_secret or value.count(".") != 1:
        return None
    payload, mac = value.split(".")
    if not hmac.compare_digest(mac, _mac(purpose, payload)):
        return None
    try:
        data = json.loads(_unb64(payload))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("exp"), int) or data["exp"] < time.time():
        return None
    return data


# --- session ---------------------------------------------------------------

def session_user(request: Request) -> str | None:
    data = verify("session", request.cookies.get(SESSION_COOKIE))
    if data is None or not isinstance(data.get("user"), str):
        return None
    return data["user"]


def session_cookie(user: str) -> str:
    return sign("session", {"user": user}, settings.admin_session_hours * 3600)


def safe_next(path: str | None) -> str:
    """Only paths under /admin; anything else (other sites, //host) -> /admin."""
    if not path or not path.startswith("/admin") or path.startswith("//") or "\\" in path:
        return "/admin"
    return path


# --- OIDC ------------------------------------------------------------------

def _provider() -> dict[str, Any]:
    global _discovery
    if _discovery is None:
        issuer = settings.admin_oidc_issuer.rstrip("/")
        url = f"{issuer}/.well-known/openid-configuration"
        try:
            resp = httpx.get(url, timeout=HTTP_TIMEOUT_SECONDS)
            resp.raise_for_status()
            doc = resp.json()
        except (httpx.HTTPError, ValueError) as e:
            log.warning("OIDC discovery failed at %s: %s", url, e)
            raise SignInError(502, "The sign-in service can't be reached. Try again in a moment.") from e
        if doc.get("issuer", "").rstrip("/") != issuer:
            log.error("OIDC discovery issuer mismatch: configured %s, got %s", issuer, doc.get("issuer"))
            raise SignInError(502, "The sign-in service is misconfigured.")
        _discovery = doc
    return _discovery


def reset_discovery() -> None:
    global _discovery
    _discovery = None


def start_login(next_path: str | None) -> LoginStart:
    if not configured():
        raise SignInError(503, "Admin sign-in is not configured on this server.")
    provider = _provider()
    state = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(48)
    challenge = _b64(hashlib.sha256(verifier.encode("ascii")).digest())
    query = urlencode({
        "response_type": "code",
        "client_id": settings.admin_oidc_client_id,
        "redirect_uri": redirect_uri(),
        "scope": SCOPES,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    })
    cookie = sign("login", {"state": state, "verifier": verifier, "next": safe_next(next_path)}, LOGIN_TTL_SECONDS)
    return LoginStart(redirect_url=f"{provider['authorization_endpoint']}?{query}", cookie_value=cookie)


def finish_login(params: dict[str, str], login_cookie: str | None) -> tuple[str, str]:
    """Check the callback, exchange the code and check the group.

    Returns (user, next path). Raises SignInError for every failure.
    """
    if not configured():
        raise SignInError(503, "Admin sign-in is not configured on this server.")
    login = verify("login", login_cookie)
    if login is None:
        raise SignInError(400, "This sign-in link expired. Open /admin again to start over.")
    if not hmac.compare_digest(params.get("state", ""), login["state"]):
        raise SignInError(400, "This sign-in link doesn't match. Open /admin again to start over.")
    if "error" in params:
        log.info("OIDC sign-in refused by provider: %s", params.get("error"))
        raise SignInError(403, "The sign-in was cancelled or refused.")
    code = params.get("code")
    if not code:
        raise SignInError(400, "The sign-in response had no code. Open /admin again to start over.")

    provider = _provider()
    try:
        token_resp = httpx.post(
            provider["token_endpoint"],
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri(),
                "code_verifier": login["verifier"],
            },
            auth=(settings.admin_oidc_client_id, settings.admin_oidc_client_secret),
            timeout=HTTP_TIMEOUT_SECONDS,
        )
        token_resp.raise_for_status()
        access_token = token_resp.json()["access_token"]
        info_resp = httpx.get(
            provider["userinfo_endpoint"],
            headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
            timeout=HTTP_TIMEOUT_SECONDS,
        )
        info_resp.raise_for_status()
        info = info_resp.json()
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
        log.warning("OIDC code exchange or userinfo failed: %s", e)
        raise SignInError(502, "Signing in failed at the sign-in service. Open /admin to try again.") from e

    groups = info.get("groups")
    if not isinstance(groups, list) or settings.admin_oidc_group not in groups:
        log.info("Admin sign-in refused for %s: not in group %s", info.get("preferred_username"), settings.admin_oidc_group)
        raise SignInError(403, "Your account isn't allowed to use the admin dashboard.")
    user = info.get("email") or info.get("preferred_username") or info.get("sub")
    if not isinstance(user, str) or not user:
        raise SignInError(502, "The sign-in service sent no user name.")
    return user, login["next"]
