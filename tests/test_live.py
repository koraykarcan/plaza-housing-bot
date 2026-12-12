"""Live integration tests against the public Plaza API (skipped by default).

Run explicitly with: pytest -m live
"""

from __future__ import annotations

import pytest

from plazabot.source import PlazaClient, discover_locations, is_allowed_site_url


@pytest.mark.live
def test_live_fetch_and_location_discovery() -> None:
    listings = PlazaClient().fetch_all_listings()
    assert isinstance(listings, list)
    for item in listings:
        assert item.id
        assert is_allowed_site_url(item.url)
    summaries = discover_locations(listings)
    assert isinstance(summaries, list)
