from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from django.contrib.staticfiles import finders
from django.templatetags.static import static

if TYPE_CHECKING:
    from django.test import AsyncClient
    from pytest_django.fixtures import SettingsWrapper


@pytest.mark.parametrize("path", ["/", "/app/"])
@pytest.mark.parametrize("site_id", ["", "configured-site-id"])
async def test_umami_snippet(
    client: AsyncClient, settings: SettingsWrapper, path: str, site_id: str
) -> None:
    """Check analytics markup with the site identifier present and absent."""
    settings.PGEYE_MARKETING_ENABLED = True
    settings.PGEYE_UMAMI_SITE_ID = site_id
    response = await client.get(path)
    assert response.status_code == 200
    html = response.content.decode()
    tracker = "vendor/umami/script.js"
    if site_id:
        assert finders.find(tracker)
        assert html.count(f'src="{static(tracker)}"') == 1
        assert 'data-host-url="https://gateway.umami.is"' in html
        assert f'data-website-id="{site_id}"' in html
        assert ('data-auto-track="false"' in html) == (path == "/app/")
    else:
        assert tracker not in html
        assert "data-website-id" not in html

    directives = [rule.strip().split() for rule in response["Content-Security-Policy"].split(";")]
    assert ["script-src", "'self'"] in directives
    connect_src = next(rule for rule in directives if rule[0] == "connect-src")
    assert ("https://gateway.umami.is" in connect_src) == bool(site_id)
