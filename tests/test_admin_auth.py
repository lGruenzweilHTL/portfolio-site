"""Admin sign-in through Authelia (OIDC code flow + PKCE), provider mocked."""
from __future__ import annotations

import base64
import hashlib
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from backend import admin_auth
from backend.config import settings

from .conftest import OIDC_ISSUER

AUTHORIZE = f"{OIDC_ISSUER}/api/oidc/authorization"
TOKEN = f"{OIDC_ISSUER}/api/oidc/token"
USERINFO = f"{OIDC_ISSUER}/api/oidc/userinfo"


@pytest.fixture
def client(db):
    """Over https: the cookies are Secure, as BASE_URL is https in the baseline."""
    from backend.main import app
    return TestClient(app, base_url="https://testserver")


@pytest.fixture
def provider():
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{OIDC_ISSUER}/.well-known/openid-configuration").respond(json={
            "issuer": OIDC_ISSUER,
            "authorization_endpoint": AUTHORIZE,
            "token_endpoint": TOKEN,
            "userinfo_endpoint": USERINFO,
        })
        mock.post(TOKEN).respond(json={"access_token": "at-1", "token_type": "Bearer"})
        mock.get(USERINFO).respond(json={
            "sub": "u1", "email": "lukas@example.com", "preferred_username": "lukas", "groups": ["admins", "family"],
        })
        yield mock


def _start(client, next_path="/admin"):
    resp = client.get("/admin/login", params={"next": next_path}, follow_redirects=False)
    assert resp.status_code == 303
    url = urlsplit(resp.headers["location"])
    return resp, parse_qs(url.query), f"{url.scheme}://{url.netloc}{url.path}"


def _callback(client, state, **params):
    return client.get("/admin/callback", params={"state": state, "code": "c-1", **params}, follow_redirects=False)


def test_login_redirects_to_authelia_with_pkce(client, provider):
    resp, query, endpoint = _start(client)
    assert endpoint == AUTHORIZE
    assert query["client_id"] == ["portfolio"]
    assert query["redirect_uri"] == ["https://gruenzweil.cc/admin/callback"]
    assert query["scope"] == ["openid profile email groups"]
    assert query["code_challenge_method"] == ["S256"]
    assert admin_auth.LOGIN_COOKIE in resp.cookies


def test_full_sign_in_then_admin_page(client, provider):
    _, query, _ = _start(client)
    resp = _callback(client, query["state"][0])
    assert resp.status_code == 303
    assert resp.headers["location"] == "/admin"
    assert admin_auth.SESSION_COOKIE in resp.cookies

    page = client.get("/admin")
    assert page.status_code == 200
    assert "lukas@example.com" in page.text

    token_request = provider.calls[1].request
    assert token_request.url == TOKEN
    form = parse_qs(token_request.content.decode())
    verifier = form["code_verifier"][0]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    assert challenge == query["code_challenge"][0]


def test_user_outside_admin_group_is_refused(client, provider):
    provider.get(USERINFO).respond(json={"sub": "u2", "email": "kid@example.com", "groups": ["family", "media"]})
    _, query, _ = _start(client)
    assert _callback(client, query["state"][0]).status_code == 403
    assert client.get("/admin", follow_redirects=False).status_code == 303


def test_state_mismatch_is_refused(client, provider):
    _start(client)
    assert _callback(client, "not-the-state").status_code == 400


def test_callback_without_login_cookie_is_refused(client, provider):
    _, query, _ = _start(client)
    client.cookies.clear()
    assert _callback(client, query["state"][0]).status_code == 400


def test_provider_error_is_refused(client, provider):
    _, query, _ = _start(client)
    resp = client.get("/admin/callback", params={"state": query["state"][0], "error": "access_denied"}, follow_redirects=False)
    assert resp.status_code == 403


def test_token_exchange_failure_is_502(client, provider):
    provider.post(TOKEN).respond(status_code=400, json={"error": "invalid_grant"})
    _, query, _ = _start(client)
    assert _callback(client, query["state"][0]).status_code == 502


def test_discovery_failure_is_502(client, provider):
    provider.get(f"{OIDC_ISSUER}/.well-known/openid-configuration").mock(side_effect=httpx.ConnectError("down"))
    assert client.get("/admin/login", follow_redirects=False).status_code == 502


def test_issuer_mismatch_is_502(client, provider):
    provider.get(f"{OIDC_ISSUER}/.well-known/openid-configuration").respond(json={"issuer": "https://evil.example"})
    assert client.get("/admin/login", follow_redirects=False).status_code == 502


def test_not_configured_is_503(client, monkeypatch):
    monkeypatch.setattr(settings, "admin_oidc_client_secret", "")
    assert client.get("/admin/login", follow_redirects=False).status_code == 503


@pytest.mark.parametrize("next_path", ["https://evil.example/admin", "//evil.example/admin", "/privacy", "/admin\\x"])
def test_next_only_returns_into_admin(client, provider, next_path):
    _, query, _ = _start(client, next_path)
    assert _callback(client, query["state"][0]).headers["location"] == "/admin"


def test_tampered_session_is_ignored(client):
    good = admin_auth.session_cookie("lukas@example.com")
    payload, mac = good.split(".")
    forged = admin_auth.sign("session", {"user": "lukas@example.com"}, 3600).split(".")[0] + "." + mac[::-1]
    for value in (forged, payload + ".x", "garbage"):
        client.cookies.set(admin_auth.SESSION_COOKIE, value)
        assert client.get("/admin", follow_redirects=False).status_code == 303


def test_login_cookie_cannot_stand_in_for_session():
    login = admin_auth.sign("login", {"user": "lukas@example.com"}, 3600)
    assert admin_auth.verify("session", login) is None


def test_expired_session_is_ignored(monkeypatch):
    value = admin_auth.session_cookie("lukas@example.com")
    later = time.time() + 13 * 3600
    monkeypatch.setattr(admin_auth.time, "time", lambda: later)
    assert admin_auth.verify("session", value) is None


def test_logout_clears_session(client):
    client.cookies.set(admin_auth.SESSION_COOKIE, admin_auth.session_cookie("lukas@example.com"))
    assert client.get("/admin").status_code == 200
    resp = client.get("/admin/logout", follow_redirects=False)
    assert resp.status_code == 303
    cleared = resp.headers["set-cookie"]
    assert cleared.startswith(f'{admin_auth.SESSION_COOKIE}=""')
    assert "Max-Age=0" in cleared and "Path=/" in cleared
