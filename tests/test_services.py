"""/services moved to Homarr; every old path redirects there."""
from __future__ import annotations

import pytest

from backend.routes.services import DASHBOARD_URL


@pytest.mark.parametrize("path", ["/services", "/services/", "/services/bookmarks.html"])
def test_services_redirects_to_dashboard(client, path):
    resp = client.get(path, follow_redirects=False)
    assert resp.status_code == 301
    assert resp.headers["location"] == DASHBOARD_URL
