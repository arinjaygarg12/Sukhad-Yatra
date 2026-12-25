"""Flight transit provider interfaces, pan-India date-aware mock data, and Ignav Flight API."""

from __future__ import annotations

import hashlib
import os
import re
import threading
from datetime import date
from typing import Any, Protocol

import httpx

from config import FLIGHT_BOOKING_WINDOW_DAYS, haversine_km, is_safe_http_url
from models import AvailabilityStatus, Hub, TransitLeg
from providers.cache import DiskResponseCache

_FLIGHT_HTTP_LOCK = threading.Lock()
_FLIGHT_HTTP_CLIENT: httpx.Client | None = None


def _get_flight_http_client() -> httpx.Client:
    """Return a shared persistent httpx.Client for Ignav API keep-alive pooling."""
    global _FLIGHT_HTTP_CLIENT
    if _FLIGHT_HTTP_CLIENT is None:
        with _FLIGHT_HTTP_LOCK:
            if _FLIGHT_HTTP_CLIENT is None:
                _FLIGHT_HTTP_CLIENT = httpx.Client(
                    limits=httpx.Limits(max_connections=10, max_keepalive_connections=5),
                    timeout=20.0,
                )
    return _FLIGHT_HTTP_CLIENT


class FlightProvider(Protocol):
    """Interface for querying flight offers from an origin airport to a destination airport."""

    def search_flights(
        self,
        origin_hub: Hub,
        dest_hub: Hub,
        travel_date: date,
    ) -> list[TransitLeg]:
        """Return candidate flight legs from origin_hub to dest_hub."""
        ...


def _fare_multiplier(days_ahead: int) -> float:
    """Reflect realistic advance-booking fare discounts vs. last-minute pricing."""
    if days_ahead <= 3:
        return 1.0
    if days_ahead <= 14:
        return 0.90
    if days_ahead <= 60:
        return 0.80
    return 0.72


def _format_hhmm(minutes_from_midnight: int) -> str:
    """Format total minutes into HH:MM wrap-around clock notation."""
    mins = minutes_from_midnight % (24 * 60)
    return f"{mins // 60:02d}:{mins % 60:02d}"


def _pair_seed(origin_code: str, dest_code: str) -> int:
    """Deterministic seed for repeatable mock flight schedules."""
    digest = hashlib.sha256(f"{origin_code}->{dest_code}".encode("utf-8")).hexdigest()
    return int(digest[:8], 16)


class MockFlightProvider:
    """Provides realistic, date-aware mock flights up to 180 days ahead across India."""

    def search_flights(
        self,
        origin_hub: Hub,
        dest_hub: Hub,
        travel_date: date,
        reference_date: date | None = None,
    ) -> list[TransitLeg]:
        """Return mock flight options within the 180-day booking window."""
        if origin_hub.mode != "flight" or dest_hub.mode != "flight":
            return []
        if origin_hub.code == dest_hub.code:
            return []
        # Sahnewal (LUH) lacks broad trunk connectivity for long-haul routes
        if "LUH" in {origin_hub.code, dest_hub.code}:
            return []

        today = reference_date or date.today()
        days_ahead = (travel_date - today).days
        if days_ahead < 0 or days_ahead > FLIGHT_BOOKING_WINDOW_DAYS:
            return []

        mult = _fare_multiplier(days_ahead)
        if origin_hub.code == "IXC" and dest_hub.code == "LKO":
            return [
                TransitLeg(
                    mode="flight",
                    operator="IndiGo",
                    service_id="6E-6421",
                    service_name="IndiGo Non-Stop",
                    origin_hub_code="IXC",
                    destination_code="LKO",
                    departure_time="09:15",
                    arrival_time="10:40",
                    duration_minutes=85,
                    cost_inr=round(4450.0 * mult, 0),
                    availability=AvailabilityStatus.available(min(18, 7 + days_ahead // 12)),
                    cabin_or_class="Economy",
                ),
                TransitLeg(
                    mode="flight",
                    operator="IndiGo",
                    service_id="6E-218",
                    service_name="IndiGo Non-Stop",
                    origin_hub_code="IXC",
                    destination_code="LKO",
                    departure_time="18:40",
                    arrival_time="20:10",
                    duration_minutes=90,
                    cost_inr=round(5190.0 * mult, 0),
                    availability=AvailabilityStatus.available(min(22, 11 + days_ahead // 12)),
                    cabin_or_class="Economy",
                ),
                TransitLeg(
                    mode="flight",
                    operator="Air India",
                    service_id="AI-462/811",
                    service_name="Air India 1-Stop (via DEL)",
                    origin_hub_code="IXC",
                    destination_code="LKO",
                    departure_time="11:30",
                    arrival_time="15:50",
                    duration_minutes=260,
                    cost_inr=round(6250.0 * mult, 0),
                    availability=AvailabilityStatus.available(min(14, 5 + days_ahead // 15)),
                    cabin_or_class="Economy",
                ),
            ]

        straight_km = haversine_km(
            (origin_hub.latitude, origin_hub.longitude),
            (dest_hub.latitude, dest_hub.longitude),
        )
        if straight_km < 180.0:
            return []

        seed = _pair_seed(origin_hub.code, dest_hub.code)
        dep_min = (7 + (seed % 11)) * 60 + ((seed >> 4) % 4) * 15
        flight_min = max(55, round(38 + (straight_km / 12.2)))
        base_fare = 2400.0 + straight_km * 3.8
        flight_num = 200 + (seed % 700)

        legs = [
            TransitLeg(
                mode="flight",
                operator="IndiGo",
                service_id=f"6E-{flight_num}",
                service_name="IndiGo Non-Stop",
                origin_hub_code=origin_hub.code,
                destination_code=dest_hub.code,
                departure_time=_format_hhmm(dep_min),
                arrival_time=_format_hhmm(dep_min + flight_min),
                duration_minutes=flight_min,
                cost_inr=round(base_fare * mult, 0),
                availability=AvailabilityStatus.available(min(24, 6 + (seed % 7) + days_ahead // 12)),
                cabin_or_class="Economy",
            )
        ]

        if straight_km >= 350.0:
            one_stop_min = flight_min + 145
            legs.append(
                TransitLeg(
                    mode="flight",
                    operator="Air India",
                    service_id=f"AI-{400 + (seed % 500)}",
                    service_name="Air India 1-Stop",
                    origin_hub_code=origin_hub.code,
                    destination_code=dest_hub.code,
                    departure_time=_format_hhmm(dep_min + 180),
                    arrival_time=_format_hhmm(dep_min + 180 + one_stop_min),
                    duration_minutes=one_stop_min,
                    cost_inr=round((base_fare * 1.25) * mult, 0),
                    availability=AvailabilityStatus.available(min(16, 4 + (seed % 5) + days_ahead // 15)),
                    cabin_or_class="Economy",
                )
            )
        return legs


_HHMM_RE = re.compile(r"(\d{1,2}:\d{2})")


def _extract_hhmm(raw_time: str) -> str:
    """Extract 'HH:MM' from ISO timestamps like '2026-12-25T15:10:00'."""
    match = _HHMM_RE.search(str(raw_time or "").strip())
    if not match:
        return "00:00"
    h, m = map(int, match.group(1).split(":"))
    return f"{h % 24:02d}:{m % 60:02d}"


class IgnavFlightProvider:
    """Live domestic/international flights via Ignav Flight API with 12h SQLite disk cache."""

    DEFAULT_CACHE_HOURS = 12
    DEFAULT_BASE_URL = "https://ignav.com/api"
    _USD_TO_INR_FALLBACK = 85.0

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        max_offers: int = 5,
        cache_ttl_seconds: int | None = None,
        timeout_seconds: float = 20.0,
        cache: DiskResponseCache | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        self.api_key = (
            api_key if api_key is not None else os.getenv("IGNAV_API_KEY", "")
        ).strip()
        self.base_url = (
            base_url if base_url is not None else os.getenv("IGNAV_BASE_URL", self.DEFAULT_BASE_URL)
        ).strip().rstrip("/")
        self.max_offers = max(1, max_offers)
        cache_hours = int(os.getenv("IGNAV_FLIGHT_CACHE_HOURS", str(self.DEFAULT_CACHE_HOURS)))
        self.cache_ttl_seconds = (
            cache_ttl_seconds
            if cache_ttl_seconds is not None
            else max(1, cache_hours) * 3600
        )
        self.timeout_seconds = timeout_seconds
        self._cache = cache or DiskResponseCache()
        self._client = client

    def api_ready(self) -> bool:
        """Return True if an Ignav API key is configured."""
        return bool(self.api_key)

    def _fetch_one_way_payload(
        self,
        origin_code: str,
        dest_code: str,
        travel_date: date,
    ) -> dict[str, Any]:
        if not is_safe_http_url(self.base_url):
            raise RuntimeError(f"Unsafe IGNAV_BASE_URL scheme: {self.base_url!r}")
        url = f"{self.base_url}/fares/one-way"
        headers = {
            "X-Api-Key": self.api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        body = {
            "origin": origin_code,
            "destination": dest_code,
            "departure_date": travel_date.isoformat(),
        }
        if self._client is not None:
            resp = self._client.post(url, headers=headers, json=body, timeout=self.timeout_seconds)
        else:
            resp = _get_flight_http_client().post(
                url, headers=headers, json=body, timeout=self.timeout_seconds
            )

        if resp.status_code in {401, 403}:
            raise RuntimeError("Ignav authentication failed. Verify IGNAV_API_KEY in .env.")
        if resp.status_code in {402, 429}:
            raise RuntimeError(f"Ignav quota / rate limit reached (HTTP {resp.status_code}).")
        resp.raise_for_status()
        payload = resp.json()
        return payload if isinstance(payload, dict) else {}

    def search_flights(
        self,
        origin_hub: Hub,
        dest_hub: Hub,
        travel_date: date,
    ) -> list[TransitLeg]:
        """Query Ignav POST /api/fares/one-way for origin_hub -> dest_hub (with 12h disk cache)."""
        if origin_hub.mode != "flight" or dest_hub.mode != "flight" or origin_hub.code == dest_hub.code:
            return []

        straight_km = haversine_km(
            (origin_hub.latitude, origin_hub.longitude),
            (dest_hub.latitude, dest_hub.longitude),
        )
        if straight_km < 180.0:
            return []

        days_ahead = (travel_date - date.today()).days
        if days_ahead < 0 or days_ahead > FLIGHT_BOOKING_WINDOW_DAYS:
            return []

        if not self.api_ready():
            raise RuntimeError(
                "IGNAV_API_KEY is not configured. Add it to .env "
                "(or set USE_MOCK_PROVIDERS=true for offline testing)."
            )

        cache_key = (
            f"ignav:flights:{origin_hub.code}:{dest_hub.code}:{travel_date.isoformat()}:{self.max_offers}"
        )
        cached = self._cache.get(cache_key)
        if isinstance(cached, list):
            return [TransitLeg.model_validate(item) for item in cached]

        payload = self._fetch_one_way_payload(origin_hub.code, dest_hub.code, travel_date)
        raw_itins = payload.get("itineraries") or []
        if not isinstance(raw_itins, list):
            raw_itins = []

        legs: list[TransitLeg] = []
        for itin in raw_itins:
            if not isinstance(itin, dict):
                continue
            price_obj = itin.get("price") or {}
            try:
                amount = float(price_obj.get("amount") or 0.0)
            except (TypeError, ValueError):
                continue
            if amount <= 0:
                continue
            currency = str(price_obj.get("currency") or "INR").strip().upper()
            cost_inr = amount if currency == "INR" else (
                amount * self._USD_TO_INR_FALLBACK if currency == "USD" else amount
            )

            outbound = itin.get("outbound") or {}
            segments = outbound.get("segments") or []
            if not isinstance(segments, list) or not segments:
                continue

            first_seg = segments[0]
            last_seg = segments[-1]
            operator_name = str(
                outbound.get("carrier")
                or first_seg.get("operating_carrier_name")
                or first_seg.get("marketing_carrier_code")
                or "Airline"
            ).strip()
            flight_nums = "/".join(
                f"{s.get('marketing_carrier_code', '')}-{s.get('flight_number', '')}".strip("-")
                for s in segments
            ) or operator_name
            stops_label = "Non-Stop" if len(segments) == 1 else f"{len(segments) - 1}-Stop"

            dep_time = _extract_hhmm(
                str(first_seg.get("departure_time_local") or first_seg.get("departure_time_utc") or "")
            )
            arr_time = _extract_hhmm(
                str(last_seg.get("arrival_time_local") or last_seg.get("arrival_time_utc") or "")
            )
            try:
                duration_min = max(
                    1,
                    int(
                        outbound.get("duration_minutes")
                        or sum(int(s.get("duration_minutes") or 0) for s in segments)
                        or 90
                    ),
                )
            except (TypeError, ValueError):
                duration_min = 90

            cabin = str(itin.get("cabin_class") or "Economy").strip().title()
            legs.append(
                TransitLeg(
                    mode="flight",
                    operator=operator_name,
                    service_id=flight_nums,
                    service_name=f"{operator_name} {stops_label}",
                    origin_hub_code=origin_hub.code,
                    destination_code=dest_hub.code,
                    departure_time=dep_time,
                    arrival_time=arr_time,
                    duration_minutes=duration_min,
                    cost_inr=round(cost_inr, 2),
                    availability=AvailabilityStatus.available(9),
                    cabin_or_class=cabin,
                )
            )

        legs.sort(key=lambda leg: (leg.cost_inr, leg.duration_minutes))
        legs = legs[: self.max_offers]
        self._cache.set(cache_key, [leg.model_dump() for leg in legs], self.cache_ttl_seconds)
        return legs
