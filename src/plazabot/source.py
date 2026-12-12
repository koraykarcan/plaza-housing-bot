"""Plaza housing API client, pagination validation, normalization, and filtering."""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from plazabot.config import ListingFilters, LocationFilter, normalize_text

logger = logging.getLogger("plazabot.source")

API_URL = "https://mosaic-plaza-aanbodapi.zig365.nl/api/v1/actueel-aanbod"
SITE_HOST = "plaza.newnewnew.space"
LISTING_OVERVIEW_URL = f"https://{SITE_HOST}/en/availables-places/living-place"
LISTING_DETAIL_BASE_URL = f"https://{SITE_HOST}/en/availables-places/living-place/details"

DEFAULT_PAGE_LIMIT = 60
MAX_PAGES = 100
DEFAULT_TIMEOUT = 20

API_HEADERS: dict[str, str] = {
    "accept": "application/json, text/plain, */*",
    "accept-language": "en-US,en;q=0.9",
    "content-type": "application/json; charset=UTF-8",
    "origin": f"https://{SITE_HOST}",
    "referer": f"https://{SITE_HOST}/aanbod/wonen",
    "sec-fetch-dest": "empty",
    "sec-fetch-mode": "cors",
    "sec-fetch-site": "cross-site",
    "user-agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/144.0.0.0 Safari/537.36"
    ),
    "x-requested-with": "XMLHttpRequest",
}

API_PAYLOAD: dict[str, Any] = {
    "filters": {},
    "hidden-filters": {
        "$and": [
            {"dwellingType.categorie": {"$eq": "woning"}},
            {"rentBuy": {"$eq": "Huur"}},
            {"isExtraAanbod": {"$eq": ""}},
            {"isWoningruil": {"$eq": ""}},
        ]
    },
}


class PlazaFetchError(RuntimeError):
    """Raised when fetching or parsing listings from the Plaza API fails."""


class IncompleteFetchError(PlazaFetchError):
    """Raised when pagination metadata indicates a partial or inconsistent fetch."""


def is_allowed_site_url(url: str) -> bool:
    """Return True only for https URLs pointing strictly at the expected Plaza host."""
    if "\\" in url or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in url):
        return False
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    # Comparing the whole netloc also rules out user info and unusual ports.
    return parsed.scheme == "https" and parsed.netloc.lower() == SITE_HOST


def build_listing_url(url_key: str, listing_id: str) -> str:
    """Build and validate the direct Plaza listing detail URL."""
    slug = url_key.strip().strip("/") or listing_id.strip().strip("/")
    if not slug:
        return LISTING_OVERVIEW_URL
    encoded = quote(slug, safe="-_.")
    candidate = f"{LISTING_DETAIL_BASE_URL}/{encoded}"
    if is_allowed_site_url(candidate):
        return candidate
    return LISTING_OVERVIEW_URL


def _extract_nested(obj: Any) -> tuple[str | None, str]:
    """Extract (id, name) from a nested location/type object or plain string."""
    if isinstance(obj, dict):
        raw_id = obj.get("id")
        item_id = str(raw_id).strip() if raw_id is not None and str(raw_id).strip() else None
        name = str(obj.get("localizedName") or obj.get("name") or "").strip()
        return item_id, name
    if isinstance(obj, str):
        return None, obj.strip()
    return None, ""


def _parse_positive_float(value: Any) -> float | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) and num > 0 else None


def _parse_iso_date(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    # Keep YYYY-MM-DD prefix when full ISO timestamp is returned
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        return text[:10]
    return text


@dataclass(frozen=True)
class Listing:
    """Normalized Plaza rental listing."""

    id: str
    url_key: str
    url: str
    street: str
    house_number: str
    house_number_addition: str
    postal_code: str
    country_id: str | None
    country_name: str
    region_id: str | None
    region_name: str
    municipality_id: str | None
    municipality_name: str
    city_id: str | None
    city_name: str
    total_rent: float | None
    net_rent: float | None
    area_m2: float | None
    dwelling_type_id: str | None
    dwelling_type: str
    available_from: str | None
    closing_date: str | None

    @property
    def display_city(self) -> str:
        return self.city_name or self.municipality_name or "Unknown city"

    @property
    def display_address(self) -> str:
        num = f"{self.house_number} {self.house_number_addition}".strip()
        street_part = f"{self.street} {num}".strip()
        city = self.city_name or self.municipality_name
        country = self.country_name
        location_parts = [p for p in (street_part, city) if p]
        base = ", ".join(location_parts) if location_parts else "Unknown location"
        if country:
            return f"{base} ({country})"
        return base

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "url_key": self.url_key,
            "url": self.url,
            "address": self.display_address,
            "street": self.street,
            "house_number": self.house_number,
            "house_number_addition": self.house_number_addition,
            "postal_code": self.postal_code,
            "country": {"id": self.country_id, "name": self.country_name},
            "region": {"id": self.region_id, "name": self.region_name},
            "municipality": {"id": self.municipality_id, "name": self.municipality_name},
            "city": {"id": self.city_id, "name": self.city_name},
            "total_rent": self.total_rent,
            "net_rent": self.net_rent,
            "area_m2": self.area_m2,
            "dwelling_type": self.dwelling_type,
            "available_from": self.available_from,
            "closing_date": self.closing_date,
        }


def parse_listing(raw: dict[str, Any]) -> Listing:
    """Convert a raw Plaza API object into a normalized Listing."""
    if not isinstance(raw, dict):
        raise PlazaFetchError("Expected listing entry to be a JSON object.")

    url_key = str(raw.get("urlKey") or "").strip()
    raw_id = raw.get("id")
    if raw_id is None or str(raw_id).strip() == "":
        raw_id = raw.get("_id") or raw.get("ID") or url_key
    listing_id = str(raw_id or "").strip()
    if not listing_id:
        raise PlazaFetchError("Listing is missing both 'id' and 'urlKey'.")

    country_id, country_name = _extract_nested(raw.get("land"))
    region_id, region_name = _extract_nested(raw.get("regio"))
    municipality_id, municipality_name = _extract_nested(raw.get("municipality"))
    city_id, city_name = _extract_nested(raw.get("city"))
    dwelling_type_id, dwelling_type = _extract_nested(raw.get("dwellingType"))

    rd = raw.get("reactionData") if isinstance(raw.get("reactionData"), dict) else {}
    total_rent = (
        _parse_positive_float(rd.get("aangepasteTotaleHuurprijs"))
        or _parse_positive_float(raw.get("totalRent"))
        or _parse_positive_float(rd.get("totaleHuurprijs"))
    )
    net_rent = _parse_positive_float(raw.get("netRent")) or _parse_positive_float(
        rd.get("aangepasteNettoHuurprijs")
    )

    area_m2 = _parse_positive_float(raw.get("areaDwelling"))
    if area_m2 is None:
        for fallback_key in ("totalSurface", "oppervlakte", "surface", "woonoppervlakte"):
            area_m2 = _parse_positive_float(raw.get(fallback_key))
            if area_m2 is not None:
                break

    return Listing(
        id=listing_id,
        url_key=url_key,
        url=build_listing_url(url_key, listing_id),
        street=str(raw.get("street") or "").strip(),
        house_number=str(raw.get("houseNumber") or "").strip(),
        house_number_addition=str(raw.get("houseNumberAddition") or "").strip(),
        postal_code=str(raw.get("postalcode") or raw.get("postalCode") or "").strip(),
        country_id=country_id,
        country_name=country_name,
        region_id=region_id,
        region_name=region_name,
        municipality_id=municipality_id,
        municipality_name=municipality_name,
        city_id=city_id,
        city_name=city_name,
        total_rent=total_rent,
        net_rent=net_rent,
        area_m2=area_m2,
        dwelling_type_id=dwelling_type_id,
        dwelling_type=dwelling_type,
        available_from=_parse_iso_date(raw.get("availableFromDate")),
        closing_date=_parse_iso_date(raw.get("closingDate")),
    )


def _require_non_negative_int(meta: dict[str, Any], key: str) -> int:
    val = meta.get(key)
    if isinstance(val, bool) or not isinstance(val, int) or val < 0:
        raise IncompleteFetchError(f"API response _metadata.{key} is missing or invalid: {repr(val)[:100]}")
    return val


class PlazaClient:
    """HTTP client for the Plaza public rental listings JSON API."""

    def __init__(
        self,
        *,
        api_url: str = API_URL,
        page_limit: int = DEFAULT_PAGE_LIMIT,
        timeout: float = DEFAULT_TIMEOUT,
        session: requests.Session | None = None,
    ) -> None:
        self.api_url = api_url
        self.page_limit = max(1, int(page_limit))
        self.timeout = timeout
        if session is not None:
            self.session = session
        else:
            self.session = requests.Session()
            retry = Retry(
                total=2,
                backoff_factor=0.5,
                status_forcelist=(429, 500, 502, 503, 504),
                allowed_methods=frozenset({"POST"}),
            )
            adapter = HTTPAdapter(max_retries=retry, pool_connections=4, pool_maxsize=8)
            self.session.mount("https://", adapter)

    def _fetch_page(self, page: int) -> tuple[list[dict[str, Any]], dict[str, int]]:
        params = {
            "limit": self.page_limit,
            "locale": "en_GB",
            "page": page,
            "sort": "+reactionData.aangepasteTotaleHuurprijs",
        }
        try:
            response = self.session.post(
                self.api_url,
                headers=API_HEADERS,
                params=params,
                json=API_PAYLOAD,
                timeout=self.timeout,
                verify=True,
                allow_redirects=False,
            )
            response.raise_for_status()
        except requests.exceptions.Timeout as exc:
            raise PlazaFetchError(f"Plaza API timed out on page {page}.") from exc
        except requests.exceptions.ConnectionError as exc:
            raise PlazaFetchError(f"Could not connect to Plaza API on page {page}.") from exc
        except requests.exceptions.HTTPError as exc:
            status = getattr(exc.response, "status_code", "unknown")
            raise PlazaFetchError(f"Plaza API returned HTTP {status} on page {page}.") from exc
        except requests.exceptions.RequestException as exc:
            raise PlazaFetchError(f"Plaza API request failed on page {page}: {exc}") from exc

        try:
            body = response.json()
        except ValueError as exc:
            raise PlazaFetchError(f"Plaza API returned invalid JSON on page {page}.") from exc

        if not isinstance(body, dict):
            raise PlazaFetchError(f"Unexpected Plaza API response type on page {page}.")

        raw_items = body.get("data")
        raw_meta = body.get("_metadata")
        if not isinstance(raw_items, list):
            raise IncompleteFetchError(f"API response 'data' is missing or not a list on page {page}.")
        if not isinstance(raw_meta, dict):
            raise IncompleteFetchError(
                f"API response '_metadata' is missing or not an object on page {page}."
            )

        meta = {
            "page": _require_non_negative_int(raw_meta, "page"),
            "limit": _require_non_negative_int(raw_meta, "limit"),
            "page_count": _require_non_negative_int(raw_meta, "page_count"),
            "total_count": _require_non_negative_int(raw_meta, "total_count"),
        }
        if meta["page"] != page:
            raise IncompleteFetchError(
                f"Pagination mismatch: requested page {page}, API returned page {meta['page']}."
            )
        if meta["page_count"] > MAX_PAGES:
            raise IncompleteFetchError(
                f"Refusing to fetch {meta['page_count']} pages (exceeds limit {MAX_PAGES})."
            )
        return raw_items, meta

    def fetch_all_listings(self) -> list[Listing]:
        """Fetch every page of Plaza listings and verify completeness."""
        first_items, first_meta = self._fetch_page(0)
        expected_page_count = first_meta["page_count"]
        expected_total_count = first_meta["total_count"]
        reported_limit = first_meta["limit"] or self.page_limit

        if expected_total_count == 0 and expected_page_count == 0 and len(first_items) == 0:
            return []

        if expected_total_count > 0 and expected_page_count == 0:
            raise IncompleteFetchError(
                f"API reported total_count={expected_total_count} with page_count=0."
            )
        if expected_page_count > 1 and len(first_items) == 0:
            raise IncompleteFetchError("Page 0 returned 0 items despite multiple pages reported.")

        all_listings: list[Listing] = []
        seen_ids: set[str] = set()

        def _append_page(items: list[dict[str, Any]]) -> None:
            for raw_item in items:
                listing = parse_listing(raw_item)
                if listing.id not in seen_ids:
                    seen_ids.add(listing.id)
                    all_listings.append(listing)

        _append_page(first_items)

        pages_fetched = 1
        latest_total_count = expected_total_count

        for page in range(1, expected_page_count):
            items, meta = self._fetch_page(page)
            pages_fetched += 1
            if meta["page_count"] != expected_page_count:
                raise IncompleteFetchError(
                    f"Page count changed mid-fetch ({expected_page_count} -> {meta['page_count']})."
                )
            latest_total_count = meta["total_count"]
            if page < expected_page_count - 1 and len(items) < reported_limit:
                raise IncompleteFetchError(
                    f"Page {page} returned {len(items)} items (expected {reported_limit})."
                )
            if len(items) == 0 and len(all_listings) < latest_total_count:
                raise IncompleteFetchError(
                    f"Page {page} returned 0 items ({len(all_listings)}/{latest_total_count} fetched)."
                )
            _append_page(items)

        if pages_fetched < expected_page_count:
            raise IncompleteFetchError(
                f"Fetched {pages_fetched} of {expected_page_count} pages."
            )

        required_total = max(expected_total_count, latest_total_count)
        if len(all_listings) < required_total:
            raise IncompleteFetchError(
                f"Incomplete fetch: got {len(all_listings)} unique listings, "
                f"expected {required_total}."
            )

        logger.debug("Fetched %d listings across %d page(s).", len(all_listings), pages_fetched)
        return all_listings


def _matches_country(listing: Listing, targets: list[str]) -> bool:
    norm_name = normalize_text(listing.country_name) if listing.country_name else ""
    for target in targets:
        t = target.strip()
        if not t:
            continue
        if listing.country_id and t == listing.country_id:
            return True
        if norm_name and normalize_text(t) == norm_name:
            return True
    return False


def _matches_city(listing: Listing, targets: list[str]) -> bool:
    city_norm = normalize_text(listing.city_name) if listing.city_name else ""
    muni_norm = normalize_text(listing.municipality_name) if listing.municipality_name else ""
    country_norm = normalize_text(listing.country_name) if listing.country_name else ""

    for target in targets:
        t = target.strip()
        if not t:
            continue
        if listing.city_id and t == listing.city_id:
            return True
        if listing.municipality_id and t == listing.municipality_id:
            return True

        # Support "City, Country" syntax (e.g. "Bochum, Germany")
        if "," in t:
            c_part, country_part = [p.strip() for p in t.split(",", 1)]
            if country_part and country_norm and normalize_text(country_part) != country_norm:
                continue
            t_norm = normalize_text(c_part)
        else:
            t_norm = normalize_text(t)

        if t_norm and (t_norm == city_norm or t_norm == muni_norm):
            return True
    return False


def _matches_dwelling_type(listing: Listing, targets: list[str]) -> bool:
    # Missing dwelling type is never silently dropped
    if not listing.dwelling_type and not listing.dwelling_type_id:
        return True
    norm_type = normalize_text(listing.dwelling_type) if listing.dwelling_type else ""
    for target in targets:
        t = target.strip()
        if not t:
            continue
        if listing.dwelling_type_id and t == listing.dwelling_type_id:
            return True
        if norm_type and normalize_text(t) == norm_type:
            return True
    return False


def matches_filters(
    listing: Listing,
    locations: LocationFilter,
    filters: ListingFilters,
) -> bool:
    """Evaluate client-side location and attribute filters for a single listing.

    Listings with missing rent, area, or dwelling type are never silently dropped.
    """
    if not locations.everywhere:
        if not locations.countries and not locations.cities:
            return False
        # A union: "Germany" plus "Eindhoven" means all of Germany and also Eindhoven.
        if not _matches_country(listing, locations.countries) and not _matches_city(
            listing, locations.cities
        ):
            return False

    if filters.max_total_rent is not None and listing.total_rent is not None:
        if listing.total_rent > filters.max_total_rent:
            return False

    if filters.min_area is not None and listing.area_m2 is not None:
        if listing.area_m2 < filters.min_area:
            return False

    if filters.dwelling_types and not _matches_dwelling_type(listing, filters.dwelling_types):
        return False

    return True


def filter_listings(
    listings: list[Listing],
    locations: LocationFilter,
    filters: ListingFilters,
) -> list[Listing]:
    """Filter listings according to location and optional attribute filters."""
    return [item for item in listings if matches_filters(item, locations, filters)]


@dataclass(frozen=True)
class CitySummary:
    """Summary of a city discovered from live listings."""

    name: str
    city_id: str | None
    municipality_id: str | None
    count: int


@dataclass(frozen=True)
class CountrySummary:
    """Summary of a country and its cities discovered from live listings."""

    name: str
    country_id: str | None
    count: int
    cities: list[CitySummary]

    def to_dict(self) -> dict[str, Any]:
        return {
            "country": self.name,
            "country_id": self.country_id,
            "count": self.count,
            "cities": [
                {
                    "city": c.name,
                    "city_id": c.city_id,
                    "municipality_id": c.municipality_id,
                    "count": c.count,
                }
                for c in self.cities
            ],
        }


def discover_locations(listings: list[Listing]) -> list[CountrySummary]:
    """Group live listings by country and city with counts."""
    country_buckets: dict[tuple[str | None, str], dict[str, Any]] = {}
    for item in listings:
        c_name = item.country_name or "Unknown country"
        c_key = (item.country_id, normalize_text(c_name))
        if c_key not in country_buckets:
            country_buckets[c_key] = {
                "name": c_name,
                "id": item.country_id,
                "count": 0,
                "cities": {},
            }
        bucket = country_buckets[c_key]
        bucket["count"] += 1

        city_name = item.city_name or item.municipality_name or "Unknown city"
        city_key = (item.city_id, normalize_text(city_name))
        cities = bucket["cities"]
        if city_key not in cities:
            cities[city_key] = {
                "name": city_name,
                "city_id": item.city_id,
                "municipality_id": item.municipality_id,
                "count": 0,
            }
        cities[city_key]["count"] += 1

    summaries: list[CountrySummary] = []
    for bucket in sorted(country_buckets.values(), key=lambda b: normalize_text(b["name"])):
        city_list = [
            CitySummary(
                name=c["name"],
                city_id=c["city_id"],
                municipality_id=c["municipality_id"],
                count=c["count"],
            )
            for c in sorted(bucket["cities"].values(), key=lambda c: normalize_text(c["name"]))
        ]
        summaries.append(
            CountrySummary(
                name=bucket["name"],
                country_id=bucket["id"],
                count=bucket["count"],
                cities=city_list,
            )
        )
    return summaries


def find_unmatched_cities(configured_cities: list[str], listings: list[Listing]) -> list[str]:
    """Return configured cities that currently have 0 matching listings on Plaza."""
    unmatched: list[str] = []
    for city in configured_cities:
        cleaned = city.strip()
        if not cleaned:
            continue
        if not any(_matches_city(item, [cleaned]) for item in listings):
            unmatched.append(cleaned)
    return unmatched
