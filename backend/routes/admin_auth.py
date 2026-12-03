"""GET /admin/login, /admin/callback and /admin/logout (Authelia OIDC).

The flow itself lives in backend/admin_auth.py; this file only turns its
results into redirects and cookies, and its SignInError into an error page.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse

from .. import admin_auth
from ..config import settings

router = APIRouter()

NO_STORE = {"cache-control": "no-store"}


@router.get("/admin/login", include_in_schema=False)
def login(request: Request, next: str | None = None) -> RedirectResponse:
    try:
        start = admin_auth.start_login(next)
    except admin_auth.SignInError as e:
        raise HTTPException(status_code=e.status, detail=e.message) from e
    resp = RedirectResponse(start.redirect_url, status_code=303, headers=NO_STORE)
    resp.set_cookie(
        admin_auth.LOGIN_COOKIE, start.cookie_value,
        max_age=admin_auth.LOGIN_TTL_SECONDS, path="/admin",
        secure=admin_auth.cookie_secure(), httponly=True, samesite="lax",
    )
    return resp


@router.get(admin_auth.CALLBACK_PATH, include_in_schema=False)
def callback(request: Request) -> RedirectResponse:
    try:
        user, next_path = admin_auth.finish_login(
            dict(request.query_params), request.cookies.get(admin_auth.LOGIN_COOKIE)
        )
    except admin_auth.SignInError as e:
        raise HTTPException(status_code=e.status, detail=e.message) from e
    resp = RedirectResponse(next_path, status_code=303, headers=NO_STORE)
    resp.delete_cookie(admin_auth.LOGIN_COOKIE, path="/admin")
    resp.set_cookie(
        admin_auth.SESSION_COOKIE, admin_auth.session_cookie(user),
        max_age=settings.admin_session_hours * 3600, path="/",
        secure=admin_auth.cookie_secure(), httponly=True, samesite="lax",
    )
    return resp


@router.get("/admin/logout", include_in_schema=False)
def logout() -> RedirectResponse:
    resp = RedirectResponse("/", status_code=303, headers=NO_STORE)
    resp.delete_cookie(admin_auth.SESSION_COOKIE, path="/")
    return resp
