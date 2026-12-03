"""/services moved to the Homarr dashboard; old links and bookmarks redirect.

The homelab directory used to be rendered here from content/services.yaml.
It now lives in Homarr, which signs people in through Authelia and shows each
LLDAP group only the apps it can use.
"""
from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import RedirectResponse

router = APIRouter()

DASHBOARD_URL = "https://home.gruenzweil.cc"


@router.get("/services", include_in_schema=False)
@router.get("/services/", include_in_schema=False)
@router.get("/services/bookmarks.html", include_in_schema=False)
def services_moved() -> RedirectResponse:
    return RedirectResponse(DASHBOARD_URL, status_code=301)
