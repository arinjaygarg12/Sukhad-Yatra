"""Live pan-India city geocoder (OpenStreetMap Photon + Nominatim) with SQLite disk cache."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

import httpx

from config import (
    ENABLE_REMOTE_GEOCODING,
    GEOCODE_CACHE_TTL_SECONDS,
    NOMINATIM_BASE_URL,
    PHOTON_BASE_URL,
    is_safe_http_url,
)
from models import CityLocation, CitySearchResult
from providers.cache import DiskResponseCache

logger = logging.getLogger(__name__)

# Bounding box covering mainland India, J&K/Ladakh, NE India, Lakshadweep, and Andaman & Nicobar
INDIA_LAT_MIN = 6.0
INDIA_LAT_MAX = 37.6
INDIA_LON_MIN = 68.0
INDIA_LON_MAX = 97.6

_USER_AGENT = "SukhadYatra/2.0 (Pan-India Journey Optimizer; https://github.com/arinjaygarg12/Sukhad-Yatra)"
_ALLOWED_OSM_PLACE_TYPES = {
    "city",
    "town",
    "village",
    "municipality",
    "county",
    "district",
    "suburb",
    "locality",
    "administrative",
    "hamlet",
    "state",
    "station",
    "aerodrome",
}


def is_within_india_bounds(lat: float, lon: float) -> bool:
    """Return True when coordinates fall inside India's geographic bounding box."""
    return INDIA_LAT_MIN <= lat <= INDIA_LAT_MAX and INDIA_LON_MIN <= lon <= INDIA_LON_MAX


class IndiaGeocoder:
    """Fetches missing Indian cities, towns, and districts via Photon and Nominatim with caching."""

    def __init__(
        self,
        enabled: bool | None = None,
        photon_base_url: str = PHOTON_BASE_URL,
        nominatim_base_url: str = NOMINATIM_BASE_URL,
        cache_ttl_seconds: int = GEOCODE_CACHE_TTL_SECONDS,
        timeout_seconds: float = 4.0,
        min_request_interval_seconds: float = 0.85,
        cache: DiskResponseCache | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        self.enabled = ENABLE_REMOTE_GEOCODING if enabled is None else enabled
        self.photon_base_url = photon_base_url.rstrip("/")
        self.nominatim_base_url = nominatim_base_url.rstrip("/")
        self.cache_ttl_seconds = max(60, cache_ttl_seconds)
        self.timeout_seconds = timeout_seconds
        self.min_request_interval_seconds = max(0.0, min_request_interval_seconds)
        self._cache = cache if cache is not None else DiskResponseCache()
        self._client = client
        self._owned_client: httpx.Client | None = None
        self._client_lock = threading.Lock()
        self._rate_lock = threading.Lock()
        self._last_nominatim_call = 0.0

    def _get_client(self) -> httpx.Client:
        if self._client is not None:
            return self._client
        with self._client_lock:
            if self._owned_client is None:
                self._owned_client = httpx.Client(
                    timeout=self.timeout_seconds,
                    headers={"User-Agent": _USER_AGENT, "Accept": "application/json"},
                    follow_redirects=True,
                )
            return self._owned_client

    def _throttle_nominatim(self) -> None:
        if self.min_request_interval_seconds <= 0:
            return
        with self._rate_lock:
            elapsed = time.monotonic() - self._last_nominatim_call
            if elapsed < self.min_request_interval_seconds:
                time.sleep(self.min_request_interval_seconds - elapsed)
            self._last_nominatim_call = time.monotonic()

    def _parse_photon_features(self, payload: dict[str, Any], limit: int) -> list[CitySearchResult]:
        features = payload.get("features") or []
        if not isinstance(features, list):
            return []
        results: list[CitySearchResult] = []
        seen: set[tuple[str, str]] = set()
        for feat in features:
            if not isinstance(feat, dict):
                continue
            props = feat.get("properties") or {}
            geom = feat.get("geometry") or {}
            coords = geom.get("coordinates") or []
            if not isinstance(coords, list) or len(coords) < 2:
                continue
            try:
                lon, lat = float(coords[0]), float(coords[1])
            except (TypeError, ValueError):
                continue
            if not is_within_india_bounds(lat, lon):
                continue
            cc = str(props.get("countrycode") or "").strip().upper()
            if cc and cc != "IN":
                continue
            osm_val = str(props.get("osm_value") or props.get("type") or "").strip().lower()
            if osm_val and osm_val not in _ALLOWED_OSM_PLACE_TYPES:
                continue
            name = str(props.get("name") or props.get("city") or "").strip()
            if not name:
                continue
            state = str(props.get("state") or props.get("county") or "").strip()
            key = (name.lower(), state.lower())
            if key in seen:
                continue
            seen.add(key)
            results.append(
                CitySearchResult(
                    name=name,
                    state=state,
                    latitude=round(lat, 5),
                    longitude=round(lon, 5),
                    source="osm",
                )
            )
            if len(results) >= limit:
                break
        return results

    def _parse_nominatim_rows(self, payload: Any, limit: int) -> list[CitySearchResult]:
        if not isinstance(payload, list):
            return []
        results: list[CitySearchResult] = []
        seen: set[tuple[str, str]] = set()
        for row in payload:
            if not isinstance(row, dict):
                continue
            try:
                lat = float(row["lat"])
                lon = float(row["lon"])
            except (KeyError, TypeError, ValueError):
                continue
            if not is_within_india_bounds(lat, lon):
                continue
            addr = row.get("address") or {}
            name = str(
                row.get("name")
                or addr.get("city")
                or addr.get("town")
                or addr.get("village")
                or addr.get("county")
                or str(row.get("display_name") or "").split(",")[0]
            ).strip()
            if not name:
                continue
            state = str(addr.get("state") or addr.get("state_district") or "").strip()
            key = (name.lower(), state.lower())
            if key in seen:
                continue
            seen.add(key)
            results.append(
                CitySearchResult(
                    name=name,
                    state=state,
                    latitude=round(lat, 5),
                    longitude=round(lon, 5),
                    source="osm",
                )
            )
            if len(results) >= limit:
                break
        return results

    def search_places(self, query: str, limit: int = 8) -> list[CitySearchResult]:
        """Search Indian cities, towns, and districts via Photon with Nominatim fallback."""
        cleaned = " ".join(query.strip().split())
        if len(cleaned) < 2 or not self.enabled:
            return []

        cap = max(1, min(20, int(limit)))
        cache_key = f"geo:in:v1:{cleaned.lower()}:{cap}"
        cached = self._cache.get(cache_key)
        if isinstance(cached, list):
            return [CitySearchResult.model_validate(item) for item in cached]

        client = self._get_client()
        results: list[CitySearchResult] = []

        # 1. Photon (OSM-based, designed for fast typeahead autocomplete)
        if is_safe_http_url(self.photon_base_url):
            try:
                resp = client.get(
                    f"{self.photon_base_url}/api/",
                    params={
                        "q": cleaned,
                        "limit": min(15, cap * 2),
                        "lang": "en",
                        "bbox": f"{INDIA_LON_MIN},{INDIA_LAT_MIN},{INDIA_LON_MAX},{INDIA_LAT_MAX}",
                    },
                    timeout=self.timeout_seconds,
                )
                if resp.status_code == 200:
                    results = self._parse_photon_features(resp.json(), cap)
            except Exception as exc:
                logger.debug("Photon geocoding failed for %r: %s", cleaned, exc)

        # 2. Nominatim fallback when Photon returns nothing or is unreachable
        if not results and is_safe_http_url(self.nominatim_base_url):
            try:
                self._throttle_nominatim()
                resp = client.get(
                    f"{self.nominatim_base_url}/search",
                    params={
                        "q": cleaned,
                        "format": "jsonv2",
                        "addressdetails": 1,
                        "countrycodes": "in",
                        "limit": cap,
                    },
                    timeout=self.timeout_seconds,
                )
                if resp.status_code == 200:
                    results = self._parse_nominatim_rows(resp.json(), cap)
            except Exception as exc:
                logger.debug("Nominatim geocoding failed for %r: %s", cleaned, exc)

        if results:
            self._cache.set(
                cache_key,
                [item.model_dump() for item in results],
                self.cache_ttl_seconds,
            )
        else:
            # Brief negative cache avoids hammering external geocoders on typos
            self._cache.set(cache_key, [], 10 * 60)
        return results

    def geocode_city(self, query: str) -> CityLocation | None:
        """Resolve a single Indian city/town name to CityLocation, or None if unavailable."""
        matches = self.search_places(query, limit=3)
        if not matches:
            return None
        needle = query.strip().lower()
        chosen = next((m for m in matches if m.name.lower() == needle), matches[0])
        return CityLocation(
            name=chosen.name,
            state=chosen.state,
            latitude=chosen.latitude,
            longitude=chosen.longitude,
            aliases=[query.strip()] if query.strip().lower() != chosen.name.lower() else [],
        )
