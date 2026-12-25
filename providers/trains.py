"""Train transit provider interfaces, live irctc.dev client, and offline mock data."""

from __future__ import annotations

import hashlib
import os
import re
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from typing import Any, Callable, Protocol

import httpx

from config import (
    IRCTC_DEV_REQUESTS_PER_MINUTE,
    MAX_TRAINS_TOTAL,
    TRAIN_BOOKING_WINDOW_DAYS,
    haversine_km,
    is_safe_http_url,
)
from models import AvailabilityStatus, Hub, TransitLeg
from providers.cache import DiskResponseCache
from providers.railway_db import LocalRailwayCatalog, estimate_irctc_fare


class TrainProvider(Protocol):
    """Interface for querying train schedules, fares, and seat availability."""

    def search_trains(
        self,
        origin_hub: Hub,
        dest_hub: Hub,
        travel_date: date,
        preferred_classes: tuple[str, ...] | None = None,
        max_transit_fare_inr: float | None = None,
    ) -> list[TransitLeg]:
        """Return candidate train legs from an origin rail hub to a destination rail hub."""
        ...


def _date_adjusted_availability(
    days_ahead: int,
    short_term: AvailabilityStatus,
    mid_term: AvailabilityStatus,
    advance: AvailabilityStatus,
) -> AvailabilityStatus:
    """Return realistic availability scaled by how far ahead the user books."""
    if days_ahead <= 5:
        return short_term
    if days_ahead <= 21:
        return mid_term
    return advance


def _format_hhmm(minutes_from_midnight: int) -> str:
    """Format total minutes into HH:MM wrap-around clock notation."""
    mins = minutes_from_midnight % (24 * 60)
    return f"{mins // 60:02d}:{mins % 60:02d}"


def _pair_seed(origin_code: str, dest_code: str) -> int:
    """Deterministic integer seed for repeatable mock corridor generation."""
    digest = hashlib.sha256(f"{origin_code}:{dest_code}".encode("utf-8")).hexdigest()
    return int(digest[:8], 16)


class MockTrainProvider:
    """Provides curated Ropar-Lucknow corridor trains plus pan-India fallback schedules."""

    def search_trains(
        self,
        origin_hub: Hub,
        dest_hub: Hub,
        travel_date: date,
        preferred_classes: tuple[str, ...] | None = None,
        max_transit_fare_inr: float | None = None,
        reference_date: date | None = None,
    ) -> list[TransitLeg]:
        """Return mock train options within the 60-day Indian Railways ARP window."""
        if origin_hub.mode != "rail" or dest_hub.mode != "rail":
            return []
        if origin_hub.code == dest_hub.code:
            return []

        today = reference_date or date.today()
        days_ahead = (travel_date - today).days
        if days_ahead < 0 or days_ahead > TRAIN_BOOKING_WINDOW_DAYS:
            return []

        curated = self._curated_corridor_trains(origin_hub.code, dest_hub.code, days_ahead)
        if curated is not None:
            return curated

        return self._synthesize_corridor_trains(origin_hub, dest_hub, days_ahead)

    def _curated_corridor_trains(
        self,
        origin_code: str,
        dest_code: str,
        days_ahead: int,
    ) -> list[TransitLeg] | None:
        """Return realistic curated mock trains for the Punjab–UP corridor."""
        avl = AvailabilityStatus.available
        rac = AvailabilityStatus.rac
        wl = AvailabilityStatus.waitlist
        regret = AvailabilityStatus.regret

        def avail(
            short_term: AvailabilityStatus,
            mid_term: AvailabilityStatus,
            advance: AvailabilityStatus,
        ) -> AvailabilityStatus:
            return _date_adjusted_availability(days_ahead, short_term, mid_term, advance)

        catalog: dict[tuple[str, str], list[TransitLeg]] = {
            ("RPAR", "LKO"): [
                TransitLeg(
                    mode="rail",
                    operator="Indian Railways",
                    service_id="12326",
                    service_name="Gurumukhi / Nangal Dam–LKO Link",
                    origin_hub_code="RPAR",
                    destination_code="LKO",
                    departure_time="07:45",
                    arrival_time="19:30",
                    duration_minutes=705,
                    cost_inr=465.0,
                    availability=avail(regret(), wl(22, "PQWL"), wl(6, "PQWL")),
                    cabin_or_class="SL",
                ),
                TransitLeg(
                    mode="rail",
                    operator="Indian Railways",
                    service_id="12326",
                    service_name="Gurumukhi / Nangal Dam–LKO Link",
                    origin_hub_code="RPAR",
                    destination_code="LKO",
                    departure_time="07:45",
                    arrival_time="19:30",
                    duration_minutes=705,
                    cost_inr=1220.0,
                    availability=avail(wl(14, "PQWL"), rac(5), avl(18)),
                    cabin_or_class="3A",
                ),
            ],
            ("RPAR", "LJN"): [
                TransitLeg(
                    mode="rail",
                    operator="Indian Railways",
                    service_id="14524",
                    service_name="Rupnagar–Lucknow Link Exp",
                    origin_hub_code="RPAR",
                    destination_code="LJN",
                    departure_time="20:10",
                    arrival_time="08:20",
                    duration_minutes=730,
                    cost_inr=1890.0,
                    availability=avail(rac(4), avl(7), avl(15)),
                    cabin_or_class="2A",
                ),
            ],
            ("SIR", "LKO"): [
                TransitLeg(
                    mode="rail",
                    operator="Indian Railways",
                    service_id="13006",
                    service_name="Amritsar–Howrah Mail",
                    origin_hub_code="SIR",
                    destination_code="LKO",
                    departure_time="22:08",
                    arrival_time="10:35",
                    duration_minutes=747,
                    cost_inr=420.0,
                    availability=avail(regret(), wl(24, "RLWL"), rac(6)),
                    cabin_or_class="SL",
                ),
                TransitLeg(
                    mode="rail",
                    operator="Indian Railways",
                    service_id="13308",
                    service_name="Ganga Sutlej Express",
                    origin_hub_code="SIR",
                    destination_code="LKO",
                    departure_time="20:42",
                    arrival_time="10:15",
                    duration_minutes=813,
                    cost_inr=1135.0,
                    availability=avail(wl(11, "RLWL"), avl(16), avl(38)),
                    cabin_or_class="3A",
                ),
            ],
            ("SIR", "BBK"): [
                TransitLeg(
                    mode="rail",
                    operator="Indian Railways",
                    service_id="13308",
                    service_name="Ganga Sutlej Express",
                    origin_hub_code="SIR",
                    destination_code="BBK",
                    departure_time="20:42",
                    arrival_time="11:08",
                    duration_minutes=866,
                    cost_inr=1165.0,
                    availability=avail(wl(8, "RLWL"), avl(14), avl(31)),
                    cabin_or_class="3A",
                ),
            ],
            ("CDG", "LKO"): [
                TransitLeg(
                    mode="rail",
                    operator="Indian Railways",
                    service_id="12232",
                    service_name="Chandigarh–Lucknow SF Exp",
                    origin_hub_code="CDG",
                    destination_code="LKO",
                    departure_time="21:05",
                    arrival_time="07:20",
                    duration_minutes=615,
                    cost_inr=435.0,
                    availability=avail(wl(38, "GNWL"), wl(16, "GNWL"), avl(74)),
                    cabin_or_class="SL",
                ),
                TransitLeg(
                    mode="rail",
                    operator="Indian Railways",
                    service_id="12232",
                    service_name="Chandigarh–Lucknow SF Exp",
                    origin_hub_code="CDG",
                    destination_code="LKO",
                    departure_time="21:05",
                    arrival_time="07:20",
                    duration_minutes=615,
                    cost_inr=1180.0,
                    availability=avail(avl(9), avl(24), avl(52)),
                    cabin_or_class="3A",
                ),
            ],
            ("CDG", "LJN"): [
                TransitLeg(
                    mode="rail",
                    operator="Indian Railways",
                    service_id="15012",
                    service_name="Chandigarh–Lucknow Jn Exp",
                    origin_hub_code="CDG",
                    destination_code="LJN",
                    departure_time="17:15",
                    arrival_time="04:20",
                    duration_minutes=665,
                    cost_inr=1140.0,
                    availability=avail(wl(8, "GNWL"), rac(3), avl(31)),
                    cabin_or_class="3A",
                ),
                TransitLeg(
                    mode="rail",
                    operator="Indian Railways",
                    service_id="15012",
                    service_name="Chandigarh–Lucknow Jn Exp",
                    origin_hub_code="CDG",
                    destination_code="LJN",
                    departure_time="17:15",
                    arrival_time="04:20",
                    duration_minutes=665,
                    cost_inr=1760.0,
                    availability=avail(avl(5), avl(11), avl(21)),
                    cabin_or_class="2A",
                ),
            ],
            ("RPJ", "LKO"): [
                TransitLeg(
                    mode="rail",
                    operator="Indian Railways",
                    service_id="13006",
                    service_name="Amritsar–Howrah Mail",
                    origin_hub_code="RPJ",
                    destination_code="LKO",
                    departure_time="22:32",
                    arrival_time="10:35",
                    duration_minutes=723,
                    cost_inr=1120.0,
                    availability=avail(wl(9, "RLWL"), avl(15), avl(42)),
                    cabin_or_class="3A",
                ),
                TransitLeg(
                    mode="rail",
                    operator="Indian Railways",
                    service_id="12332",
                    service_name="Himgiri SF Express",
                    origin_hub_code="RPJ",
                    destination_code="LKO",
                    departure_time="04:55",
                    arrival_time="14:20",
                    duration_minutes=565,
                    cost_inr=1710.0,
                    availability=avail(avl(4), avl(9), avl(18)),
                    cabin_or_class="2A",
                ),
            ],
            ("RPJ", "AYC"): [
                TransitLeg(
                    mode="rail",
                    operator="Indian Railways",
                    service_id="14650",
                    service_name="Saryu Yamuna Express",
                    origin_hub_code="RPJ",
                    destination_code="AYC",
                    departure_time="16:45",
                    arrival_time="08:30",
                    duration_minutes=945,
                    cost_inr=1240.0,
                    availability=avail(wl(7, "RLWL"), avl(13), avl(34)),
                    cabin_or_class="3A",
                ),
            ],
            ("LDH", "LKO"): [
                TransitLeg(
                    mode="rail",
                    operator="Indian Railways",
                    service_id="12238",
                    service_name="Begampura SF Express",
                    origin_hub_code="LDH",
                    destination_code="LKO",
                    departure_time="19:25",
                    arrival_time="05:50",
                    duration_minutes=625,
                    cost_inr=1210.0,
                    availability=avail(avl(11), avl(29), avl(56)),
                    cabin_or_class="3A",
                ),
                TransitLeg(
                    mode="rail",
                    operator="Indian Railways",
                    service_id="13152",
                    service_name="Jammu Tawi–Kolkata Exp",
                    origin_hub_code="LDH",
                    destination_code="LKO",
                    departure_time="02:05",
                    arrival_time="14:55",
                    duration_minutes=770,
                    cost_inr=430.0,
                    availability=avail(wl(31, "GNWL"), wl(12, "GNWL"), avl(62)),
                    cabin_or_class="SL",
                ),
            ],
            ("LDH", "CNB"): [
                TransitLeg(
                    mode="rail",
                    operator="Indian Railways",
                    service_id="15708",
                    service_name="Amrapali Express",
                    origin_hub_code="LDH",
                    destination_code="CNB",
                    departure_time="09:40",
                    arrival_time="22:15",
                    duration_minutes=755,
                    cost_inr=1170.0,
                    availability=avail(avl(10), avl(22), avl(47)),
                    cabin_or_class="3A",
                ),
            ],
            ("PTA", "LKO"): [
                TransitLeg(
                    mode="rail",
                    operator="Indian Railways",
                    service_id="14816",
                    service_name="Patiala–Lucknow Link Exp",
                    origin_hub_code="PTA",
                    destination_code="LKO",
                    departure_time="18:50",
                    arrival_time="06:40",
                    duration_minutes=710,
                    cost_inr=1150.0,
                    availability=avail(wl(12, "PQWL"), wl(4, "PQWL"), avl(24)),
                    cabin_or_class="3A",
                ),
            ],
            ("UMB", "LKO"): [
                TransitLeg(
                    mode="rail",
                    operator="Indian Railways",
                    service_id="12232",
                    service_name="Chandigarh–Lucknow SF Exp",
                    origin_hub_code="UMB",
                    destination_code="LKO",
                    departure_time="21:55",
                    arrival_time="07:20",
                    duration_minutes=565,
                    cost_inr=1090.0,
                    availability=avail(avl(12), avl(31), avl(58)),
                    cabin_or_class="3A",
                ),
                TransitLeg(
                    mode="rail",
                    operator="Indian Railways",
                    service_id="13152",
                    service_name="Jammu Tawi–Kolkata Exp",
                    origin_hub_code="UMB",
                    destination_code="LKO",
                    departure_time="04:15",
                    arrival_time="14:55",
                    duration_minutes=640,
                    cost_inr=395.0,
                    availability=avail(regret(), wl(28, "GNWL"), wl(7, "GNWL")),
                    cabin_or_class="SL",
                ),
                TransitLeg(
                    mode="rail",
                    operator="Indian Railways",
                    service_id="12332",
                    service_name="Himgiri SF Express",
                    origin_hub_code="UMB",
                    destination_code="LKO",
                    departure_time="05:25",
                    arrival_time="14:20",
                    duration_minutes=535,
                    cost_inr=1690.0,
                    availability=avail(avl(6), avl(12), avl(23)),
                    cabin_or_class="2A",
                ),
            ],
            ("UMB", "CNB"): [
                TransitLeg(
                    mode="rail",
                    operator="Indian Railways",
                    service_id="12312",
                    service_name="Netaji Express",
                    origin_hub_code="UMB",
                    destination_code="CNB",
                    departure_time="02:20",
                    arrival_time="13:45",
                    duration_minutes=685,
                    cost_inr=1080.0,
                    availability=avail(avl(7), avl(19), avl(41)),
                    cabin_or_class="3A",
                ),
            ],
            ("UMB", "ON"): [
                TransitLeg(
                    mode="rail",
                    operator="Indian Railways",
                    service_id="14218",
                    service_name="Unchahar Express",
                    origin_hub_code="UMB",
                    destination_code="ON",
                    departure_time="17:35",
                    arrival_time="05:10",
                    duration_minutes=695,
                    cost_inr=1040.0,
                    availability=avail(rac(5), avl(15), avl(38)),
                    cabin_or_class="3A",
                ),
            ],
            ("UMB", "BBK"): [
                TransitLeg(
                    mode="rail",
                    operator="Indian Railways",
                    service_id="13152",
                    service_name="Jammu Tawi–Kolkata Exp",
                    origin_hub_code="UMB",
                    destination_code="BBK",
                    departure_time="04:15",
                    arrival_time="16:05",
                    duration_minutes=710,
                    cost_inr=1120.0,
                    availability=avail(wl(10, "RLWL"), avl(14), avl(32)),
                    cabin_or_class="3A",
                ),
            ],
            ("UMB", "AYC"): [
                TransitLeg(
                    mode="rail",
                    operator="Indian Railways",
                    service_id="13308",
                    service_name="Ganga Sutlej Express",
                    origin_hub_code="UMB",
                    destination_code="AYC",
                    departure_time="22:25",
                    arrival_time="13:20",
                    duration_minutes=895,
                    cost_inr=1195.0,
                    availability=avail(wl(9, "RLWL"), avl(11), avl(29)),
                    cabin_or_class="3A",
                ),
            ],
        }

        key = (origin_code, dest_code)
        if key in catalog:
            return [leg.model_copy() for leg in catalog[key]]

        # Avoid generating duplicate synthetic options for Ropar -> Lucknow main stations
        # while allowing Kanpur/other regional destinations to synthesize fallback routes
        ropar_codes = {"RPAR", "SIR", "CDG", "KLK", "RPJ", "LDH", "PTA", "UMB"}
        lucknow_codes = {"LKO", "LJN"}
        if origin_code in ropar_codes and dest_code in lucknow_codes:
            return []
        return None

    def _synthesize_corridor_trains(
        self,
        origin_hub: Hub,
        dest_hub: Hub,
        days_ahead: int,
    ) -> list[TransitLeg]:
        """Generate realistic pan-India mock train options from inter-hub distance."""
        straight_km = haversine_km(
            (origin_hub.latitude, origin_hub.longitude),
            (dest_hub.latitude, dest_hub.longitude),
        )
        if straight_km < 35.0 or straight_km > 3600.0:
            return []

        rail_km = straight_km * 1.18
        seed = _pair_seed(origin_hub.code, dest_hub.code)
        dep_min = (6 + (seed % 16)) * 60 + ((seed >> 4) % 4) * 15
        sf_minutes = max(60, round((rail_km / 66.0) * 60))
        exp_minutes = max(75, round((rail_km / 56.0) * 60))

        train_num_sf = 12010 + (seed % 890)
        train_num_exp = 14010 + ((seed >> 3) % 890)

        sl_fare = round(max(145.0, 110.0 + rail_km * 0.56), 0)
        ac3_fare = round(max(450.0, 320.0 + rail_km * 1.48), 0)
        ac2_fare = round(max(720.0, 480.0 + rail_km * 2.15), 0)

        is_major_pair = origin_hub.tier == "major" and dest_hub.tier == "major"
        quota = "GNWL" if is_major_pair else "RLWL"

        ac3_seats_short = 6 + (seed % 9)
        ac3_seats_mid = 16 + (seed % 14)
        ac3_seats_adv = 32 + (seed % 22)
        sl_seats_adv = 48 + (seed % 42)
        ac2_seats = min(24, 5 + (seed % 6) + days_ahead // 4)

        legs = [
            TransitLeg(
                mode="rail",
                operator="Indian Railways",
                service_id=str(train_num_sf),
                service_name=f"{origin_hub.city}–{dest_hub.city} SF Exp",
                origin_hub_code=origin_hub.code,
                destination_code=dest_hub.code,
                departure_time=_format_hhmm(dep_min),
                arrival_time=_format_hhmm(dep_min + sf_minutes),
                duration_minutes=sf_minutes,
                cost_inr=ac3_fare,
                availability=_date_adjusted_availability(
                    days_ahead,
                    AvailabilityStatus.waitlist(6, quota)
                    if not is_major_pair
                    else AvailabilityStatus.available(ac3_seats_short),
                    AvailabilityStatus.available(ac3_seats_mid),
                    AvailabilityStatus.available(ac3_seats_adv),
                ),
                cabin_or_class="3A",
            ),
            TransitLeg(
                mode="rail",
                operator="Indian Railways",
                service_id=str(train_num_exp),
                service_name=f"{origin_hub.city}–{dest_hub.city} Express",
                origin_hub_code=origin_hub.code,
                destination_code=dest_hub.code,
                departure_time=_format_hhmm(dep_min + 210),
                arrival_time=_format_hhmm(dep_min + 210 + exp_minutes),
                duration_minutes=exp_minutes,
                cost_inr=sl_fare,
                availability=_date_adjusted_availability(
                    days_ahead,
                    AvailabilityStatus.regret()
                    if not is_major_pair
                    else AvailabilityStatus.waitlist(26, quota),
                    AvailabilityStatus.waitlist(12, quota),
                    AvailabilityStatus.available(sl_seats_adv),
                ),
                cabin_or_class="SL",
            ),
        ]

        if is_major_pair:
            legs.append(
                TransitLeg(
                    mode="rail",
                    operator="Indian Railways",
                    service_id=str(train_num_sf),
                    service_name=f"{origin_hub.city}–{dest_hub.city} SF Exp",
                    origin_hub_code=origin_hub.code,
                    destination_code=dest_hub.code,
                    departure_time=_format_hhmm(dep_min),
                    arrival_time=_format_hhmm(dep_min + sf_minutes),
                    duration_minutes=sf_minutes,
                    cost_inr=ac2_fare,
                    availability=AvailabilityStatus.available(ac2_seats),
                    cabin_or_class="2A",
                )
            )
        return legs


_DEFAULT_CLASS_ORDER: tuple[str, ...] = ("3A", "SL", "2A", "3E", "CC", "EC", "2S", "1A")
_NUMBER_RE = re.compile(r"(\d+)")
_FLOAT_RE = re.compile(r"(\d+(?:\.\d+)?)")
_DURATION_HM_RE = re.compile(r"(?:(\d+)\s*h)?\s*(?:(\d+)\s*m)?", re.IGNORECASE)

RequestFn = Callable[[str, dict[str, str], float], dict[str, Any]]


_POOLED_HTTP_LOCK = threading.Lock()
_POOLED_HTTP_CLIENT: httpx.Client | None = None


def _get_pooled_http_client() -> httpx.Client:
    """Return a shared persistent httpx.Client for HTTP keep-alive & connection pooling."""
    global _POOLED_HTTP_CLIENT
    if _POOLED_HTTP_CLIENT is None:
        with _POOLED_HTTP_LOCK:
            if _POOLED_HTTP_CLIENT is None:
                _POOLED_HTTP_CLIENT = httpx.Client(
                    limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
                    timeout=15.0,
                )
    return _POOLED_HTTP_CLIENT


def _default_http_get_json(url: str, headers: dict[str, str], timeout: float) -> dict[str, Any]:
    """Perform a pooled GET request and decode a JSON response via httpx."""
    try:
        resp = _get_pooled_http_client().get(url, headers=headers, timeout=timeout)
    except httpx.HTTPError as exc:
        raise RuntimeError(f"Network error contacting irctc.dev: {exc}") from exc

    if resp.status_code >= 400:
        detail = ""
        try:
            parsed = resp.json()
            if isinstance(parsed, dict):
                detail = str(parsed.get("message") or parsed.get("error") or "").strip()
        except Exception:
            detail = ""
        if resp.status_code in {401, 403}:
            raise RuntimeError(
                f"irctc.dev authentication failed (HTTP {resp.status_code}): "
                f"{detail or 'check IRCTC_DEV_API_KEY in .env'}."
            )
        if resp.status_code in {402, 429}:
            raise RuntimeError(
                f"irctc.dev credit/rate limit reached (HTTP {resp.status_code}): "
                f"{detail or 'check credits or slow down requests'}."
            )
        raise RuntimeError(f"irctc.dev HTTP {resp.status_code}: {detail or resp.reason_phrase}")

    try:
        payload = resp.json()
    except ValueError as exc:
        raise RuntimeError(f"Invalid JSON received from irctc.dev: {exc}") from exc
    if not isinstance(payload, dict):
        raise RuntimeError("Unexpected non-object JSON payload from irctc.dev.")
    return payload


def _normalize_hhmm(raw_value: Any) -> str:
    """Normalize time strings such as '16:55', '16:55:00', or '16.55' to 'HH:MM'."""
    if raw_value is None:
        return "00:00"
    cleaned = str(raw_value).strip().replace(".", ":")
    match = re.search(r"(\d{1,2}):(\d{2})", cleaned)
    if not match:
        return "00:00"
    hour = int(match.group(1)) % 24
    minute = int(match.group(2)) % 60
    return f"{hour:02d}:{minute:02d}"


def _parse_duration_minutes(raw_duration: Any, dep_hhmm: str, arr_hhmm: str) -> int:
    """Parse API duration strings ('15h 40m', '04:45', minutes) with dep->arr fallback."""
    if isinstance(raw_duration, (int, float)) and raw_duration > 0:
        return int(round(raw_duration))

    if raw_duration is not None:
        text = str(raw_duration).strip()
        if text.isdigit() and int(text) > 0:
            return int(text)
        if ":" in text and "h" not in text.lower():
            parts = text.split(":", 1)
            if parts[0].strip().isdigit() and parts[1].strip()[:2].isdigit():
                mins = int(parts[0].strip()) * 60 + int(parts[1].strip()[:2])
                if mins > 0:
                    return mins
        match = _DURATION_HM_RE.fullmatch(text)
        if match and (match.group(1) or match.group(2)):
            mins = int(match.group(1) or 0) * 60 + int(match.group(2) or 0)
            if mins > 0:
                return mins

    dep_h, dep_m = map(int, dep_hhmm.split(":"))
    arr_h, arr_m = map(int, arr_hhmm.split(":"))
    diff = (arr_h * 60 + arr_m) - (dep_h * 60 + dep_m)
    if diff <= 0:
        diff += 24 * 60
    return max(1, diff)


def _parse_positive_float(raw_value: Any) -> float | None:
    """Extract a positive float fare from numbers or currency-formatted strings."""
    if raw_value is None or isinstance(raw_value, bool):
        return None
    if isinstance(raw_value, (int, float)):
        return float(raw_value) if raw_value > 0 else None
    cleaned = str(raw_value).replace(",", "").strip()
    match = _FLOAT_RE.search(cleaned)
    if not match:
        return None
    val = float(match.group(1))
    return val if val > 0 else None


def _extract_first_number(text: str, default: int = 1) -> int:
    match = _NUMBER_RE.search(text)
    return int(match.group(1)) if match else default


def parse_irctc_availability(
    raw_status: Any,
    available_seats: int | None = None,
) -> AvailabilityStatus:
    """Parse real IRCTC availability labels into a structured AvailabilityStatus."""
    text = str(raw_status or "").strip().upper()
    if not text:
        if available_seats and available_seats > 0:
            return AvailabilityStatus.available(available_seats)
        return AvailabilityStatus.regret()

    # Check if a compound status like 'GNWL24/WL10' or 'REGRET/RLWL 13' carries a quota prefix
    quota_prefix: str | None = None
    for q in ("GNWL", "RLWL", "PQWL", "TQWL"):
        if q in text:
            quota_prefix = q
            break

    effective = text.split("/")[-1].strip() if "/" in text else text

    if (
        "REGRET" in effective
        or "NOT AVAILABLE" in effective
        or "CANCELLED" in effective
        or ("REGRET" in text and not _NUMBER_RE.search(effective))
    ):
        return AvailabilityStatus.regret()

    if "AVAILABLE" in effective or "CURR_AVBL" in effective or re.search(r"\bAVL\b", effective):
        seats = (
            available_seats
            if available_seats and available_seats > 0
            else _extract_first_number(effective, default=1)
        )
        return AvailabilityStatus.available(max(1, seats))

    if re.search(r"\bCNF\b", effective) or "CONFIRM" in effective:
        if available_seats and available_seats > 0:
            return AvailabilityStatus.available(available_seats)
        return AvailabilityStatus.confirmed(seats=1, label="CNF")

    if "RAC" in effective:
        pos = _extract_first_number(effective, default=1)
        return AvailabilityStatus.rac(max(1, pos))

    if "WL" in effective or "WAITLIST" in effective:
        pos = _extract_first_number(effective, default=1)
        wl_type = quota_prefix or "WL"
        return AvailabilityStatus.waitlist(max(1, pos), wl_type)  # type: ignore[arg-type]

    return AvailabilityStatus.regret()


def _parse_classes(raw_classes: Any) -> list[str]:
    """Normalize train class list from array or comma/space-separated string."""
    if isinstance(raw_classes, list):
        items = [str(c).strip().upper() for c in raw_classes if str(c).strip()]
    elif isinstance(raw_classes, str):
        items = [c.strip().upper() for c in re.split(r"[,|\s]+", raw_classes) if c.strip()]
    else:
        items = []
    # Deduplicate while preserving order
    seen: set[str] = set()
    ordered: list[str] = []
    for cls in items:
        if cls not in seen:
            seen.add(cls)
            ordered.append(cls)
    return ordered


def _date_matches(raw_date: Any, target: date) -> bool:
    """Check whether an API availability entry date matches the target travel date."""
    if not raw_date:
        return False
    text = str(raw_date).strip()
    candidates = {
        target.isoformat(),
        target.strftime("%d-%m-%Y"),
        f"{target.day}-{target.month}-{target.year}",
        target.strftime("%d/%m/%Y"),
    }
    return text in candidates


_WEEKDAY_KEYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def _normalize_iso_date(raw_date: Any) -> str | None:
    """Normalize '2026-11-17' or '17-11-2026' into 'YYYY-MM-DD'."""
    text = str(raw_date or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _runs_on_date(running_days: Any, target: date, day_offset: int = 0) -> bool:
    """Return True if running_days allows travel on target (adjusted for origin day offset)."""
    source_date = target - timedelta(days=max(0, day_offset))
    key = _WEEKDAY_KEYS[source_date.weekday()]

    if isinstance(running_days, dict) and running_days:
        normalized_map = {str(k).strip().lower()[:3]: v for k, v in running_days.items()}
        val = normalized_map.get(key)
        if isinstance(val, bool):
            return val
        return True

    if isinstance(running_days, list) and running_days:
        tokens = {str(d).strip().lower() for d in running_days if str(d).strip()}
        if tokens & {"daily", "all", "everyday"}:
            return True
        short_tokens = {t[:3] for t in tokens}
        if short_tokens & set(_WEEKDAY_KEYS):
            return key in short_tokens
        return True

    return True


class _RateLimitReached(Exception):
    """Internal signal when the 10-req/min live rate budget is exhausted."""

    def __init__(
        self,
        wait_seconds: float,
        partial_legs: list[TransitLeg] | None = None,
    ) -> None:
        self.wait_seconds = max(1, int(round(wait_seconds)))
        self.partial_legs = partial_legs or []
        super().__init__(f"Rate limit window reached; retry after {self.wait_seconds}s.")


class IrctcDevTrainProvider:
    """Live Indian Railways provider powered by irctc.dev with 10-rpm pacing & disk cache."""

    SEARCH_CACHE_TTL = 24 * 3600
    FARE_CACHE_TTL = 7 * 24 * 3600
    AVAIL_CACHE_TTL = 30 * 60

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        quota: str | None = None,
        preferred_classes: tuple[str, ...] | None = None,
        max_trains_per_pair: int | None = None,
        max_classes_per_train: int | None = None,
        max_trains_total: int | None = None,
        requests_per_minute: int | None = None,
        fetch_live_fares: bool | None = None,
        use_local_catalog: bool | None = None,
        timeout_seconds: float = 15.0,
        max_workers: int | None = None,
        catalog: LocalRailwayCatalog | None = None,
        cache: DiskResponseCache | None = None,
        request_fn: RequestFn | None = None,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        self.api_key = (
            api_key if api_key is not None else os.getenv("IRCTC_DEV_API_KEY", "")
        ).strip()
        self.base_url = (
            base_url
            if base_url is not None
            else os.getenv("IRCTC_DEV_BASE_URL", "https://api.irctc.dev")
        ).strip().rstrip("/")
        self.quota = (
            (quota if quota is not None else os.getenv("IRCTC_DEV_QUOTA", "GN")).strip().upper()
            or "GN"
        )

        if preferred_classes is not None:
            self.preferred_classes = tuple(c.strip().upper() for c in preferred_classes if c.strip())
        else:
            raw_pref = os.getenv("IRCTC_DEV_CLASSES", "3A,SL,2A,CC")
            parsed_pref = tuple(c.strip().upper() for c in raw_pref.split(",") if c.strip())
            self.preferred_classes = parsed_pref or _DEFAULT_CLASS_ORDER

        self.max_trains_per_pair = (
            max_trains_per_pair
            if max_trains_per_pair is not None
            else int(os.getenv("IRCTC_DEV_MAX_TRAINS_PER_PAIR", "6"))
        )
        self.max_classes_per_train = (
            max_classes_per_train
            if max_classes_per_train is not None
            else int(os.getenv("IRCTC_DEV_MAX_CLASSES_PER_TRAIN", "1"))
        )
        self.max_trains_total = (
            max_trains_total if max_trains_total is not None else MAX_TRAINS_TOTAL
        )
        self.requests_per_minute = (
            requests_per_minute
            if requests_per_minute is not None
            else IRCTC_DEV_REQUESTS_PER_MINUTE
        )
        if fetch_live_fares is not None:
            self.fetch_live_fares = fetch_live_fares
        else:
            self.fetch_live_fares = os.getenv("IRCTC_DEV_FETCH_FARES", "false").strip().lower() in {
                "1",
                "true",
                "yes",
                "on",
            }
        self.timeout_seconds = timeout_seconds
        if max_workers is not None:
            self.max_workers = max(1, max_workers)
        else:
            self.max_workers = 4 if (self.requests_per_minute <= 0 and request_fn is None) else 1
        if use_local_catalog is not None:
            self.use_local_catalog = use_local_catalog
        elif catalog is not None:
            self.use_local_catalog = True
        else:
            self.use_local_catalog = os.getenv("USE_LOCAL_RAILWAYS_DB", "false").strip().lower() in {
                "1",
                "true",
                "yes",
                "on",
            }
        self._catalog = catalog if catalog is not None else LocalRailwayCatalog()
        self._cache = cache if cache is not None else DiskResponseCache()
        self._request_fn = request_fn or _default_http_get_json
        self._sleep_fn = sleep_fn or time.sleep

    def api_ready(self) -> bool:
        """Return True if an irctc.dev API key is configured."""
        return bool(self.api_key)

    def _acquire_rate_slot(self, pace_rate_limit: bool) -> None:
        """Reserve one uncached live HTTP slot within the requests/minute window."""
        if self.requests_per_minute <= 0:
            return
        while True:
            slots_left, wait_sec = self._cache.remaining_rate_budget(
                "irctc_dev", self.requests_per_minute, window_seconds=62.0
            )
            if slots_left > 0:
                self._cache.record_rate_call("irctc_dev")
                return
            if not pace_rate_limit:
                raise _RateLimitReached(wait_sec)
            self._sleep_fn(wait_sec)

    def _get_json(
        self,
        path: str,
        params: dict[str, str],
        pace_rate_limit: bool = False,
    ) -> dict[str, Any]:
        """Execute a rate-tracked authenticated GET request against irctc.dev."""
        if not self.api_key:
            raise RuntimeError(
                "IRCTC_DEV_API_KEY is not configured. Add IRCTC_DEV_API_KEY to your .env file "
                "(or pass --mock / set USE_MOCK_PROVIDERS=true for offline testing)."
            )

        self._acquire_rate_slot(pace_rate_limit)
        if not is_safe_http_url(self.base_url):
            raise RuntimeError(f"Unsafe IRCTC_DEV_BASE_URL scheme: {self.base_url!r}")
        query = urllib.parse.urlencode(sorted(params.items()))
        url = f"{self.base_url}{path}?{query}"
        headers = {
            "x-api-key": self.api_key,
            "accept": "application/json",
        }
        return self._request_fn(url, headers, self.timeout_seconds)

    def _select_classes(
        self,
        available_classes: list[str],
        override_order: tuple[str, ...] | None = None,
        max_classes: int | None = None,
        strict_classes: bool = False,
    ) -> list[str]:
        """Choose up to max_classes classes in query-priority order."""
        order = override_order or self.preferred_classes
        if not available_classes:
            chosen = list(order)
        else:
            chosen = [c for c in order if c in available_classes]
            if not chosen and not strict_classes:
                chosen = list(available_classes)
        limit = self.max_classes_per_train if max_classes is None else max_classes
        if limit > 0:
            return chosen[:limit]
        return chosen

    def _fetch_trains_between(
        self,
        origin_code: str,
        dest_code: str,
        travel_date: date,
        pace_rate_limit: bool = False,
    ) -> list[dict[str, Any]]:
        """Discover trains via 24h-cached live irctc.dev search (or local DB if enabled)."""
        if self.use_local_catalog and self._catalog.is_available():
            return self._catalog.find_trains(
                origin_code=origin_code,
                dest_code=dest_code,
                travel_date=travel_date,
                max_results=self.max_trains_per_pair,
                reserved_only=True,
            )

        cache_key = f"irctc_dev:search:{origin_code}:{dest_code}:{travel_date.isoformat()}"
        cached = self._cache.get(cache_key)
        if isinstance(cached, list):
            return cached

        payload = self._get_json(
            "/api/v1/trains/search",
            {
                "from": origin_code,
                "to": dest_code,
                "date": travel_date.isoformat(),
            },
            pace_rate_limit=pace_rate_limit,
        )
        if payload.get("status") is False or payload.get("success") is False:
            msg = str(payload.get("message") or payload.get("error") or "").lower()
            if any(token in msg for token in ("no train", "not found", "no direct", "empty")):
                self._cache.set(cache_key, [], self.SEARCH_CACHE_TTL)
                return []
            if any(token in msg for token in ("key", "unauthoriz", "credit", "limit")):
                raise RuntimeError(f"irctc.dev error: {payload.get('message') or payload.get('error')}")
            return []

        raw_data = payload.get("data")
        if isinstance(raw_data, dict):
            raw_trains = raw_data.get("trains") or raw_data.get("data") or []
        elif raw_data is not None:
            raw_trains = raw_data
        else:
            raw_trains = payload.get("trains") or []
        if not isinstance(raw_trains, list):
            return []

        normalized: list[dict[str, Any]] = []
        parse_failures = 0
        for item in raw_trains:
            if not isinstance(item, dict):
                continue

            raw_offset = (
                item.get("fromStationDayOffset")
                if item.get("fromStationDayOffset") is not None
                else item.get("from_station_day_offset")
            )
            try:
                day_offset = max(0, int(raw_offset or 0))
            except (TypeError, ValueError):
                day_offset = 0

            running_days = (
                item.get("running_days")
                if item.get("running_days") is not None
                else item.get("runningDays")
            )
            if not _runs_on_date(running_days, travel_date, day_offset=day_offset):
                continue

            train_no = str(
                item.get("trainNo")
                or item.get("train_number")
                or item.get("trainNumber")
                or item.get("train_no")
                or ""
            ).strip()
            if not train_no:
                parse_failures += 1
                continue

            train_name = str(
                item.get("trainName") or item.get("train_name") or f"Train {train_no}"
            ).strip()
            train_type = str(
                item.get("trainType") or item.get("type") or item.get("train_type") or "Exp"
            ).strip()
            if (
                "UNRESERVED" in train_name.upper()
                or "UNRESERVED" in train_type.upper()
                or train_type.lower() in {"unreserved", "ur"}
            ):
                continue

            from_code = str(
                item.get("fromStation") or item.get("from_station") or item.get("from") or origin_code
            ).strip().upper()
            to_code = str(
                item.get("toStation") or item.get("to_station") or item.get("to") or dest_code
            ).strip().upper()
            dep_time = _normalize_hhmm(
                item.get("departure") or item.get("departure_time") or item.get("departureTime")
            )
            arr_time = _normalize_hhmm(
                item.get("arrival") or item.get("arrival_time") or item.get("arrivalTime")
            )
            duration_min = _parse_duration_minutes(
                item.get("durationMin")
                or item.get("durationStr")
                or item.get("travel_duration")
                or item.get("duration")
                or item.get("travelDuration"),
                dep_time,
                arr_time,
            )
            classes = _parse_classes(
                item.get("classes") or item.get("classes_available") or item.get("class_type")
            )
            dist_raw = (
                item.get("distance_km") or item.get("distanceKm") or item.get("distance") or 0
            )
            parsed_dist = _parse_positive_float(dist_raw)
            distance_km = int(round(parsed_dist)) if parsed_dist else 500
            normalized.append(
                {
                    "train_no": train_no,
                    "train_name": train_name,
                    "train_type": train_type,
                    "from_code": from_code,
                    "to_code": to_code,
                    "dep_time": dep_time,
                    "arr_time": arr_time,
                    "duration_minutes": duration_min,
                    "distance_km": distance_km,
                    "classes": classes,
                }
            )

        # Keep regular express/SF trains ahead of special trains before applying caps
        normalized.sort(
            key=lambda row: (
                1
                if ("SPECIAL" in str(row.get("train_type", "")).upper() or str(row.get("train_type", "")).upper() == "SPL")
                else 0,
                int(row.get("duration_minutes") or 0),
            )
        )

        if self.max_trains_per_pair > 0:
            normalized = normalized[: self.max_trains_per_pair]

        if normalized or parse_failures == 0:
            self._cache.set(cache_key, normalized, self.SEARCH_CACHE_TTL)
        return normalized

    def _fetch_train_fares(
        self,
        train_no: str,
        from_code: str,
        to_code: str,
    ) -> dict[str, float]:
        """Query GET /api/v1/trains/{trainNo}/fare?class=all (cached 7 days)."""
        cache_key = f"irctc_dev:fare:{train_no}:{from_code}:{to_code}:{self.quota}"
        cached = self._cache.get(cache_key)
        if isinstance(cached, dict):
            return {str(k): float(v) for k, v in cached.items()}

        try:
            safe_train_no = urllib.parse.quote(str(train_no).strip(), safe="")
            payload = self._get_json(
                f"/api/v1/trains/{safe_train_no}/fare",
                {
                    "from": from_code,
                    "to": to_code,
                    "class": "all",
                    "quota": self.quota,
                },
            )
        except RuntimeError as exc:
            msg = str(exc).lower()
            if "authentication failed" in msg or "limit" in msg:
                raise
            return {}

        if payload.get("success") is False or payload.get("status") is False:
            return {}

        fares: dict[str, float] = {}
        raw_fares = payload.get("fares") or (
            payload.get("data", {}).get("fares")
            if isinstance(payload.get("data"), dict)
            else None
        )
        if isinstance(raw_fares, list):
            for row in raw_fares:
                if not isinstance(row, dict):
                    continue
                cls_key = str(
                    row.get("class") or row.get("classType") or row.get("code") or ""
                ).strip().upper()
                amount = (
                    _parse_positive_float(row.get("totalFare"))
                    or _parse_positive_float(row.get("total_fare"))
                    or _parse_positive_float(row.get("fare"))
                )
                if cls_key and amount is not None:
                    fares[cls_key] = amount

        if fares:
            self._cache.set(cache_key, fares, self.FARE_CACHE_TTL)
        return fares

    def _fetch_seat_availability(
        self,
        train_no: str,
        from_code: str,
        to_code: str,
        travel_date: date,
        class_code: str,
        pace_rate_limit: bool = False,
    ) -> AvailabilityStatus | None:
        """Query 14-day calendar availability and cache every date in the returned window."""
        target_iso = travel_date.isoformat()
        cache_key = f"irctc_dev:avail:{train_no}:{from_code}:{to_code}:{class_code}:{self.quota}"
        cached_calendar = self._cache.get(cache_key)
        if isinstance(cached_calendar, dict) and target_iso in cached_calendar:
            return parse_irctc_availability(cached_calendar[target_iso])

        try:
            safe_train_no = urllib.parse.quote(str(train_no).strip(), safe="")
            payload = self._get_json(
                f"/api/v1/trains/{safe_train_no}/availability",
                {
                    "from": from_code,
                    "to": to_code,
                    "date": travel_date.strftime("%d-%m-%Y"),
                    "class": class_code,
                    "quota": self.quota,
                },
                pace_rate_limit=pace_rate_limit,
            )
        except RuntimeError as exc:
            msg = str(exc).lower()
            if "authentication failed" in msg:
                raise
            if "429" in msg or "rate limit" in msg:
                raise _RateLimitReached(62.0) from exc
            if "credit" in msg or "limit" in msg:
                raise
            return None

        if payload.get("success") is False or payload.get("status") is False:
            return None

        entries = payload.get("availability")
        if not isinstance(entries, list) and isinstance(payload.get("data"), dict):
            entries = payload["data"].get("availability")
        if not isinstance(entries, list) or not entries:
            return None

        calendar_map: dict[str, str] = (
            {str(k): str(v) for k, v in cached_calendar.items()}
            if isinstance(cached_calendar, dict)
            else {}
        )
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            entry_iso = _normalize_iso_date(entry.get("date"))
            raw_status = str(entry.get("status") or entry.get("current_status") or "").strip()
            if entry_iso and raw_status:
                calendar_map[entry_iso] = raw_status

        if calendar_map:
            self._cache.set(cache_key, calendar_map, self.AVAIL_CACHE_TTL)

        chosen_raw = calendar_map.get(target_iso)
        if chosen_raw is None:
            first_entry = next((e for e in entries if isinstance(e, dict)), None)
            if first_entry is None:
                return None
            chosen_raw = str(first_entry.get("status") or first_entry.get("current_status") or "")

        return parse_irctc_availability(chosen_raw)

    def _build_train_class_legs(
        self,
        train: dict[str, Any],
        travel_date: date,
        preferred_classes: tuple[str, ...] | None = None,
        max_transit_fare_inr: float | None = None,
        pace_rate_limit: bool = False,
        max_classes: int | None = None,
        strict_classes: bool = False,
    ) -> list[TransitLeg]:
        """Fetch cached/live fares and 14-day seat availability for selected classes."""
        classes = self._select_classes(
            train["classes"],
            override_order=preferred_classes,
            max_classes=max_classes,
            strict_classes=strict_classes,
        )
        if not classes:
            return []

        train_no = train["train_no"]
        from_code = train["from_code"]
        to_code = train["to_code"]
        distance_km = float(train.get("distance_km") or 500)
        train_type = str(train.get("train_type") or "Exp")

        fare_map = (
            self._fetch_train_fares(train_no, from_code, to_code)
            if self.fetch_live_fares
            else {}
        )
        for cls_code in classes:
            if cls_code not in fare_map or fare_map[cls_code] <= 0:
                fare_map[cls_code] = estimate_irctc_fare(cls_code, distance_km, train_type)

        candidate_classes = [
            c
            for c in classes
            if c in fare_map
            and fare_map[c] > 0
            and (max_transit_fare_inr is None or fare_map[c] <= max_transit_fare_inr)
        ]
        if not candidate_classes:
            return []

        legs: list[TransitLeg] = []
        for cls_code in candidate_classes:
            try:
                availability = self._fetch_seat_availability(
                    train_no=train_no,
                    from_code=from_code,
                    to_code=to_code,
                    travel_date=travel_date,
                    class_code=cls_code,
                    pace_rate_limit=pace_rate_limit,
                )
            except _RateLimitReached as exc:
                exc.partial_legs = legs
                raise
            if availability is None:
                continue
            legs.append(
                TransitLeg(
                    mode="rail",
                    operator="Indian Railways",
                    service_id=train_no,
                    service_name=train["train_name"],
                    origin_hub_code=from_code,
                    destination_code=to_code,
                    departure_time=train["dep_time"],
                    arrival_time=train["arr_time"],
                    duration_minutes=train["duration_minutes"],
                    cost_inr=round(fare_map[cls_code], 2),
                    availability=availability,
                    cabin_or_class=cls_code,
                )
            )
        return legs

    def discover_trains(
        self,
        origin_hub: Hub,
        dest_hub: Hub,
        travel_date: date,
        reference_date: date | None = None,
        pace_rate_limit: bool = False,
    ) -> list[dict[str, Any]]:
        """Discover candidate trains between two rail hubs."""
        if origin_hub.mode != "rail" or dest_hub.mode != "rail" or origin_hub.code == dest_hub.code:
            return []
        today = reference_date or date.today()
        days_ahead = (travel_date - today).days
        if days_ahead < 0 or days_ahead > TRAIN_BOOKING_WINDOW_DAYS:
            return []
        try:
            return self._fetch_trains_between(
                origin_hub.code, dest_hub.code, travel_date, pace_rate_limit=pace_rate_limit
            )
        except _RateLimitReached as exc:
            raise RuntimeError(str(exc)) from exc

    def fetch_prioritized_batch(
        self,
        prioritized_tasks: list[tuple[Hub, Hub, dict[str, Any], float | None]],
        travel_date: date,
        preferred_classes: tuple[str, ...] | None = None,
        pace_rate_limit: bool = False,
        max_classes: int | None = None,
        strict_classes: bool = False,
    ) -> tuple[list[tuple[Hub, Hub, TransitLeg]], int, int]:
        """Check availability in nearby-first order up to 10/min (or paced up to 20 total)."""
        if not prioritized_tasks:
            return ([], 0, 0)
        if not self.api_ready():
            raise RuntimeError(
                "IRCTC_DEV_API_KEY is not configured. Add IRCTC_DEV_API_KEY to your .env file "
                "(or pass --mock / set USE_MOCK_PROVIDERS=true for offline testing)."
            )

        capped_tasks = (
            prioritized_tasks[: self.max_trains_total]
            if self.max_trains_total > 0
            else prioritized_tasks
        )
        results: list[tuple[Hub, Hub, TransitLeg]] = []
        deferred = 0
        retry_after = 0

        if self.max_workers > 1 and self.requests_per_minute <= 0 and len(capped_tasks) > 1:
            def _run_task(
                task: tuple[Hub, Hub, dict[str, Any], float | None],
            ) -> tuple[list[tuple[Hub, Hub, TransitLeg]], int | None]:
                o_h, d_h, tr, m_fare = task
                try:
                    legs = self._build_train_class_legs(
                        tr,
                        travel_date,
                        preferred_classes=preferred_classes,
                        max_transit_fare_inr=m_fare,
                        pace_rate_limit=False,
                        max_classes=max_classes,
                        strict_classes=strict_classes,
                    )
                    return ([(o_h, d_h, lg) for lg in legs], None)
                except _RateLimitReached as exc:
                    return ([(o_h, d_h, lg) for lg in exc.partial_legs], exc.wait_seconds)

            with ThreadPoolExecutor(max_workers=min(self.max_workers, len(capped_tasks))) as pool:
                for chunk, wait_sec in pool.map(_run_task, capped_tasks):
                    results.extend(chunk)
                    if wait_sec is not None:
                        deferred += 1
                        retry_after = max(retry_after, wait_sec)
            return (results, deferred, retry_after)

        for idx, (o_hub, d_hub, train, max_fare) in enumerate(capped_tasks):
            try:
                legs = self._build_train_class_legs(
                    train,
                    travel_date,
                    preferred_classes=preferred_classes,
                    max_transit_fare_inr=max_fare,
                    pace_rate_limit=pace_rate_limit,
                    max_classes=max_classes,
                    strict_classes=strict_classes,
                )
                for leg in legs:
                    results.append((o_hub, d_hub, leg))
            except _RateLimitReached as exc:
                for leg in exc.partial_legs:
                    results.append((o_hub, d_hub, leg))
                deferred = len(capped_tasks) - idx
                retry_after = exc.wait_seconds
                break

        return (results, deferred, retry_after)

    def search_trains(
        self,
        origin_hub: Hub,
        dest_hub: Hub,
        travel_date: date,
        preferred_classes: tuple[str, ...] | None = None,
        max_transit_fare_inr: float | None = None,
        reference_date: date | None = None,
        max_classes: int | None = None,
        strict_classes: bool = False,
    ) -> list[TransitLeg]:
        """Query live irctc.dev schedules, fares, and 14-day seat availability."""
        if not self.api_ready():
            raise RuntimeError(
                "IRCTC_DEV_API_KEY is not configured. Add IRCTC_DEV_API_KEY to your .env file "
                "(or pass --mock / set USE_MOCK_PROVIDERS=true for offline testing)."
            )

        try:
            trains = self.discover_trains(
                origin_hub, dest_hub, travel_date, reference_date=reference_date
            )
        except RuntimeError as exc:
            if "rate limit" in str(exc).lower() or "429" in str(exc).lower():
                return []
            raise
        if not trains:
            return []

        legs: list[TransitLeg] = []
        for train in trains:
            try:
                legs.extend(
                    self._build_train_class_legs(
                        train,
                        travel_date,
                        preferred_classes=preferred_classes,
                        max_transit_fare_inr=max_transit_fare_inr,
                        pace_rate_limit=False,
                        max_classes=max_classes,
                        strict_classes=strict_classes,
                    )
                )
            except _RateLimitReached:
                break
        return legs
