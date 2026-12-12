"""Offline tests for Plaza API client, pagination validation, URL safety, and filtering."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
import requests

from plazabot.config import ListingFilters, LocationFilter
from plazabot.source import (
    LISTING_OVERVIEW_URL,
    IncompleteFetchError,
    PlazaClient,
    PlazaFetchError,
    build_listing_url,
    discover_locations,
    filter_listings,
    find_unmatched_cities,
    is_allowed_site_url,
    parse_listing,
)

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "plaza_response.json"


def _load_fixture() -> dict[str, Any]:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def _make_response(payload: Any, status_code: int = 200) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    if status_code >= 400:
        err = requests.exceptions.HTTPError(f"HTTP {status_code}")
        err.response = resp
        resp.raise_for_status.side_effect = err
    else:
        resp.raise_for_status.return_value = None
    if isinstance(payload, Exception):
        resp.json.side_effect = payload
    else:
        resp.json.return_value = payload
    return resp


def test_fetch_single_page_and_no_enschede_fallback() -> None:
    fixture = _load_fixture()
    session = MagicMock()
    session.post.return_value = _make_response(fixture)

    client = PlazaClient(session=session)
    listings = client.fetch_all_listings()
    assert len(listings) == 5

    # Listing 18003 has city=null, municipality="Maastricht" -> never falls back to "Enschede"
    missing_city = next(x for x in listings if x.id == "18003")
    assert missing_city.city_name == ""
    assert missing_city.municipality_name == "Maastricht"
    assert missing_city.display_city == "Maastricht"
    assert "Enschede" not in missing_city.display_address

    # Verify verified detail URL format
    bochum = next(x for x in listings if x.id == "15191")
    assert (
        bochum.url
        == "https://plaza.newnewnew.space/en/availables-places/living-place/details/15191-universittsstrae-114-b0916-bochum"
    )
    assert is_allowed_site_url(bochum.url)


def test_fetch_multi_page_complete() -> None:
    fixture = _load_fixture()
    items = fixture["data"]
    page0 = {
        "_metadata": {"page": 0, "limit": 3, "page_count": 2, "total_count": 5},
        "data": items[:3],
    }
    page1 = {
        "_metadata": {"page": 1, "limit": 3, "page_count": 2, "total_count": 5},
        "data": items[3:],
    }
    session = MagicMock()
    session.post.side_effect = [_make_response(page0), _make_response(page1)]

    client = PlazaClient(page_limit=3, session=session)
    listings = client.fetch_all_listings()
    assert [x.id for x in listings] == ["15191", "17809", "18001", "18002", "18003"]
    assert session.post.call_count == 2


def test_pagination_rejects_partial_or_inconsistent_results() -> None:
    fixture = _load_fixture()
    items = fixture["data"]

    # Case 1: Page 1 fails with HTTP 500 -> must raise, never return page 0
    page0 = {
        "_metadata": {"page": 0, "limit": 3, "page_count": 2, "total_count": 5},
        "data": items[:3],
    }
    session = MagicMock()
    session.post.side_effect = [_make_response(page0), _make_response({}, status_code=500)]
    with pytest.raises(PlazaFetchError):
        PlazaClient(page_limit=3, session=session).fetch_all_listings()

    # Case 2: Server returns duplicate page 0 items on page 1 -> unique count < total_count
    dup_page1 = {
        "_metadata": {"page": 1, "limit": 3, "page_count": 2, "total_count": 5},
        "data": items[:2],
    }
    session = MagicMock()
    session.post.side_effect = [_make_response(page0), _make_response(dup_page1)]
    with pytest.raises(IncompleteFetchError, match="Incomplete fetch"):
        PlazaClient(page_limit=3, session=session).fetch_all_listings()

    # Case 3: Page number mismatch
    wrong_page = {
        "_metadata": {"page": 0, "limit": 3, "page_count": 2, "total_count": 5},
        "data": items[3:],
    }
    session = MagicMock()
    session.post.side_effect = [_make_response(page0), _make_response(wrong_page)]
    with pytest.raises(IncompleteFetchError, match="Pagination mismatch"):
        PlazaClient(page_limit=3, session=session).fetch_all_listings()

    # Case 4: Missing metadata
    session = MagicMock()
    session.post.return_value = _make_response({"data": items})
    with pytest.raises(IncompleteFetchError, match="_metadata"):
        PlazaClient(session=session).fetch_all_listings()

    # Case 5: total_count > 0 but page_count == 0
    session = MagicMock()
    session.post.return_value = _make_response(
        {"_metadata": {"page": 0, "limit": 60, "page_count": 0, "total_count": 5}, "data": []}
    )
    with pytest.raises(IncompleteFetchError):
        PlazaClient(session=session).fetch_all_listings()


def test_filtering_by_country_city_accents_ids_and_missing_fields() -> None:
    listings = [parse_listing(raw) for raw in _load_fixture()["data"]]

    # Accent- and case-insensitive city match: "dusseldorf" -> "Düsseldorf"
    res = filter_listings(listings, LocationFilter(cities=["dusseldorf"]), ListingFilters())
    assert [x.id for x in res] == ["18001"]

    # Country by ID ("268" = Germany)
    res_de = filter_listings(listings, LocationFilter(countries=["268"]), ListingFilters())
    assert [x.id for x in res_de] == ["15191", "18001"]

    # City by ID ("3614" = Eindhoven) and municipality ID ("16000" = Maastricht)
    res_ids = filter_listings(
        listings, LocationFilter(cities=["3614", "16000"]), ListingFilters()
    )
    assert [x.id for x in res_ids] == ["17809", "18003"]

    # Countries and cities add up (union), so no selected place is silently ignored
    res_combo = filter_listings(
        listings, LocationFilter(countries=["Germany"], cities=["Bochum", "Eindhoven"]), ListingFilters()
    )
    assert [x.id for x in res_combo] == ["15191", "17809", "18001"]

    # Optional filters MUST NOT drop listings with missing rent, area, or dwelling_type
    res_filtered = filter_listings(
        listings,
        LocationFilter(everywhere=True),
        ListingFilters(max_total_rent=800.0, min_area=15.0, dwelling_types=["Studio"]),
    )
    # 15191 (609.95, 18m2, Studio) -> kept
    # 17809 (650.75, 12m2, Room) -> dropped (area < 15 and Room != Studio)
    # 18001 (rent=None, area=None, Studio) -> KEPT (missing rent & area not silently dropped!)
    # 18002 (1450, 34m2, Studio) -> dropped (rent > 800)
    # 18003 (780, 22m2, dwelling_type="") -> KEPT (missing dwelling_type not silently dropped!)
    assert [x.id for x in res_filtered] == ["15191", "18001", "18003"]


def test_discover_locations_and_unmatched_cities() -> None:
    listings = [parse_listing(raw) for raw in _load_fixture()["data"]]
    summaries = discover_locations(listings)
    assert [(c.name, c.count) for c in summaries] == [("Germany", 2), ("Netherlands", 3)]
    de_cities = [(c.name, c.count) for c in summaries[0].cities]
    assert de_cities == [("Bochum", 1), ("Düsseldorf", 1)]

    unmatched = find_unmatched_cities(["Bochum", "Utrecht", "Rotterdam"], listings)
    assert unmatched == ["Utrecht", "Rotterdam"]


def test_url_safety_validation() -> None:
    assert is_allowed_site_url("https://plaza.newnewnew.space/en/availables-places/living-place")
    assert not is_allowed_site_url("https://evil.example/plaza.newnewnew.space")
    assert not is_allowed_site_url("javascript:alert(1)")
    assert not is_allowed_site_url("https://plaza.newnewnew.space.evil.example/x")

    # Crafted urlKey cannot escape expected host
    weird_url = build_listing_url("https://evil.example/phish", "123")
    assert is_allowed_site_url(weird_url)
    assert weird_url.startswith("https://plaza.newnewnew.space/")
    assert build_listing_url("", "") == LISTING_OVERVIEW_URL
