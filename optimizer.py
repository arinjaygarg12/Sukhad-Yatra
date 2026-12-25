"""Pan-India multi-modal route filtering, 3-leg assembly, WL penalization, and ranking."""

from __future__ import annotations

import inspect
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import date, datetime, time, timedelta
from typing import Literal

from config import (
    DEFAULT_DEST_RADIUS_KM,
    DEFAULT_DESTINATION_CITY,
    DEFAULT_ORIGIN_CITY,
    DEFAULT_ORIGIN_RADIUS_KM,
    FLIGHT_BOOKING_WINDOW_DAYS,
    HUB_BUFFER_MINUTES,
    MAX_CONNECTING_WAIT_MINUTES,
    MAX_CORRIDOR_DETOUR_RATIO,
    MAX_FLIGHT_PAIRS,
    MAX_HUBS_PER_MODE,
    MAX_RAIL_PAIRS,
    MAX_TRAINS_TOTAL,
    MIN_CONNECTING_BUFFER_MINUTES,
    MIN_RAIL_RESULTS,
    PREFERENCE_CLASS_ORDER,
    PREFERENCE_WEIGHTS,
    TRAIN_BOOKING_WINDOW_DAYS,
    haversine_km,
)
from models import (
    AvailabilityStatus,
    BookingWindowInfo,
    Hub,
    LocalTransferLeg,
    OptimizationResult,
    PreferenceMode,
    RouteOption,
    TransitLeg,
    TransportMode,
)
from providers import (
    FlightProvider,
    HubProvider,
    TaxiProvider,
    TrainProvider,
    get_flight_provider,
    get_hub_provider,
    get_taxi_provider,
    get_train_provider,
)
from providers.railway_db import get_catalog_pair_counts

WL_QUOTA_MULTIPLIERS: dict[str, float] = {
    "GNWL": 1.00,
    "WL": 1.00,
    "RLWL": 1.35,
    "PQWL": 1.60,
    "TQWL": 1.85,
}

_TIER_PRIORITY: dict[str, int] = {
    "major": 0,
    "airport": 0,
    "junction": 1,
    "regional": 2,
}


def filter_hubs_within_radius(
    point_coords: tuple[float, float],
    hubs: list[Hub],
    max_radius_km: float,
    side: Literal["origin", "destination"] = "origin",
) -> tuple[list[Hub], list[Hub]]:
    """Split hubs into (included, excluded) based on straight-line distance from a city."""
    included: list[Hub] = []
    excluded: list[Hub] = []
    dist_field = (
        "distance_from_origin_km" if side == "origin" else "distance_from_destination_km"
    )

    for hub in hubs:
        distance = round(haversine_km(point_coords, (hub.latitude, hub.longitude)), 1)
        annotated = hub.model_copy(update={dist_field: distance})
        if distance <= max_radius_km:
            included.append(annotated)
        else:
            excluded.append(annotated)

    included.sort(key=lambda h: getattr(h, dist_field) or 0.0)
    excluded.sort(key=lambda h: getattr(h, dist_field) or 0.0)
    return included, excluded


def _cap_hubs_per_mode(
    hubs: list[Hub],
    side: Literal["origin", "destination"],
    limit: int,
) -> list[Hub]:
    """Keep up to `limit` hubs per mode, prioritizing proximity and major junctions."""
    dist_field = (
        "distance_from_origin_km" if side == "origin" else "distance_from_destination_km"
    )
    selected: list[Hub] = []
    for mode in ("rail", "flight"):
        mode_hubs = [h for h in hubs if h.mode == mode]
        if len(mode_hubs) <= limit:
            selected.extend(mode_hubs)
            continue
        # Keep closest hubs; within city limits (<=8km) prefer major terminals over junctions/regional
        mode_hubs.sort(
            key=lambda h: (
                (getattr(h, dist_field) or 0.0)
                + (
                    _TIER_PRIORITY.get(h.tier, 2) * 8.0
                    if (getattr(h, dist_field) or 0.0) <= 8.0
                    else (35.0 if h.tier == "regional" else _TIER_PRIORITY.get(h.tier, 2) * 10.0)
                ),
                getattr(h, dist_field) or 0.0,
            )
        )
        capped = mode_hubs[:limit]
        capped.sort(key=lambda h: getattr(h, dist_field) or 0.0)
        selected.extend(capped)
    return selected


def _pair_priority_score(
    o_hub: Hub,
    d_hub: Hub,
    direct_km: float,
    inter_hub_km: float,
    preference: PreferenceMode,
    catalog_count: int | None = None,
    preferred_origin_code: str | None = None,
    preferred_dest_code: str | None = None,
) -> float:
    """Estimate corridor quality from geometry, hub tier, selected station, and DB connectivity."""
    o_dist = o_hub.distance_from_origin_km or 0.0
    d_dist = d_hub.distance_from_destination_km or 0.0
    d_penalty = d_dist if d_dist <= 15.0 else d_dist * 1.8
    local_overhead = o_dist + d_penalty
    detour_km = max(0.0, (o_dist + inter_hub_km + d_dist) - direct_km)

    # Doorstep stations (<= 8 km) keep local terminal tie-breaker; >8km penalize junctions/regional heavily
    o_tier = (
        _TIER_PRIORITY.get(o_hub.tier, 2) * 8.0
        if o_dist <= 8.0
        else (35.0 if o_hub.tier == "regional" else _TIER_PRIORITY.get(o_hub.tier, 2) * 10.0)
    )
    d_tier = (
        _TIER_PRIORITY.get(d_hub.tier, 2) * 8.0
        if d_dist <= 8.0
        else (35.0 if d_hub.tier == "regional" else _TIER_PRIORITY.get(d_hub.tier, 2) * 10.0)
    )

    local_weight = 1.45 if preference == "fastest" else 1.0
    score = local_overhead * local_weight + detour_km * 1.2 + o_tier + d_tier
    if preferred_origin_code and o_hub.code == preferred_origin_code:
        score -= 35.0
    if preferred_dest_code and d_hub.code == preferred_dest_code:
        score -= 35.0
    if catalog_count is not None:
        if catalog_count > 0:
            score -= min(24.0, catalog_count * 2.0)
        else:
            score += 60.0
    return score


def _pick_diverse_top_pairs(
    scored_pairs: list[tuple[float, Hub, Hub]],
    limit: int,
) -> list[tuple[Hub, Hub]]:
    """Select up to `limit` best pairs; cover distinct origins and avoid repeating non-major dests."""
    if limit <= 0 or not scored_pairs:
        return []

    scored_pairs.sort(key=lambda item: item[0])
    chosen: list[tuple[Hub, Hub]] = []
    overflow: list[tuple[Hub, Hub]] = []
    seen_origin_keys: set[str] = set()
    non_major_dest_used: set[str] = set()

    for _, o_hub, d_hub in scored_pairs:
        o_dist = o_hub.distance_from_origin_km if o_hub.distance_from_origin_km is not None else 999.0
        o_key = f"station:{o_hub.code}" if o_dist <= 15.0 else f"city:{o_hub.city.lower()}"
        d_dist = (
            d_hub.distance_from_destination_km
            if d_hub.distance_from_destination_km is not None
            else 999.0
        )
        # Do not let multiple origins target the same distant non-major station in Pass 1
        non_major_repeat = d_hub.tier != "major" and d_dist > 15.0 and d_hub.code in non_major_dest_used
        if o_key not in seen_origin_keys and not non_major_repeat:
            seen_origin_keys.add(o_key)
            if d_hub.tier != "major":
                non_major_dest_used.add(d_hub.code)
            chosen.append((o_hub, d_hub))
            if len(chosen) >= limit:
                return chosen
        else:
            overflow.append((o_hub, d_hub))

    for pair in overflow:
        if len(chosen) >= limit:
            break
        chosen.append(pair)
    return chosen


def select_candidate_hub_pairs(
    origin_coords: tuple[float, float],
    dest_coords: tuple[float, float],
    origin_hubs: list[Hub],
    dest_hubs: list[Hub],
    mode_filter: TransportMode | None = None,
    trains_within_window: bool = True,
    max_hubs_per_mode: int = MAX_HUBS_PER_MODE,
    preference: PreferenceMode = "balanced",
    max_rail_pairs: int = MAX_RAIL_PAIRS,
    max_flight_pairs: int = MAX_FLIGHT_PAIRS,
    preferred_origin_code: str | None = None,
    preferred_dest_code: str | None = None,
) -> list[tuple[Hub, Hub]]:
    """Build query-driven, ranked (origin_hub, dest_hub) pairs without cartesian bloat."""
    capped_origins = _cap_hubs_per_mode(origin_hubs, "origin", max_hubs_per_mode)
    capped_dests = _cap_hubs_per_mode(dest_hubs, "destination", max_hubs_per_mode)
    if preferred_origin_code and not any(h.code == preferred_origin_code for h in capped_origins):
        match = next((h for h in origin_hubs if h.code == preferred_origin_code), None)
        if match is not None:
            capped_origins = [match, *capped_origins]
    if preferred_dest_code and not any(h.code == preferred_dest_code for h in capped_dests):
        match = next((h for h in dest_hubs if h.code == preferred_dest_code), None)
        if match is not None:
            capped_dests = [match, *capped_dests]
    direct_km = haversine_km(origin_coords, dest_coords)

    rail_scored: list[tuple[float, Hub, Hub]] = []
    flight_scored: list[tuple[float, Hub, Hub]] = []

    rail_counts = (
        get_catalog_pair_counts(
            [h.code for h in capped_origins if h.mode == "rail"],
            [h.code for h in capped_dests if h.mode == "rail"],
        )
        if trains_within_window and mode_filter != "flight"
        else {}
    )

    for o_hub in capped_origins:
        if mode_filter is not None and o_hub.mode != mode_filter:
            continue
        if o_hub.mode == "rail" and not trains_within_window:
            continue

        o_dist = o_hub.distance_from_origin_km or 0.0
        for d_hub in capped_dests:
            if d_hub.mode != o_hub.mode or d_hub.code == o_hub.code:
                continue

            inter_hub_km = haversine_km(
                (o_hub.latitude, o_hub.longitude),
                (d_hub.latitude, d_hub.longitude),
            )
            min_leg_km = 25.0 if o_hub.mode == "rail" else 180.0
            if inter_hub_km < min_leg_km:
                continue

            d_dist = d_hub.distance_from_destination_km or 0.0
            if direct_km > 120.0:
                total_path_km = o_dist + inter_hub_km + d_dist
                if total_path_km > (direct_km * MAX_CORRIDOR_DETOUR_RATIO + 60.0):
                    continue

            cat_count = (
                rail_counts.get((o_hub.code, d_hub.code), 0)
                if (o_hub.mode == "rail" and rail_counts)
                else None
            )
            rank_score = _pair_priority_score(
                o_hub,
                d_hub,
                direct_km,
                inter_hub_km,
                preference,
                catalog_count=cat_count,
                preferred_origin_code=preferred_origin_code,
                preferred_dest_code=preferred_dest_code,
            )
            if o_hub.mode == "rail":
                rail_scored.append((rank_score, o_hub, d_hub))
            else:
                flight_scored.append((rank_score, o_hub, d_hub))

    effective_rail_limit = (
        min(max_rail_pairs, 2) if preference == "fastest" and mode_filter is None else max_rail_pairs
    )
    selected_rail = _pick_diverse_top_pairs(rail_scored, effective_rail_limit)
    selected_flight = _pick_diverse_top_pairs(flight_scored, max_flight_pairs)
    return selected_rail + selected_flight


def is_viable_availability(availability: AvailabilityStatus) -> bool:
    """Return True if status is bookable and within standard WL caps.

    Excludes REGRET, GNWL/WL > 40, RLWL >= 20, PQWL >= 15, and TQWL >= 10.
    """
    status = availability.status_type
    if status == "REGRET":
        return False
    wl = availability.waitlist_number
    if status in {"GNWL", "WL"}:
        return wl <= 40
    if status == "RLWL":
        return wl < 20
    if status == "PQWL":
        return wl < 15
    if status == "TQWL":
        return wl < 10
    return True


def calculate_waitlist_penalty(availability: AvailabilityStatus) -> float:
    """Compute a progressive, quota-aware penalty for RAC, WL, and REGRET statuses."""
    status = availability.status_type
    if status in {"AVL", "CNF"}:
        return 0.0
    if status == "RAC":
        return round(min(0.35, 0.10 + 0.01 * availability.waitlist_number), 4)
    if status == "REGRET":
        return 4.0

    wl = availability.waitlist_number
    base_penalty = 0.25 + 0.018 * wl + 0.00018 * (wl**2)
    multiplier = WL_QUOTA_MULTIPLIERS.get(status, 1.0)
    return round(min(3.25, base_penalty * multiplier), 4)


def _normalize(value: float, minimum: float, maximum: float) -> float:
    """Min-max normalize into [0.0, 1.0], returning 0.0 when all values match."""
    if maximum <= minimum:
        return 0.0
    return (value - minimum) / (maximum - minimum)


def _format_minutes_hhmm(total_minutes: int) -> str:
    """Wrap any minute offset into 'HH:MM' 24-hour clock format."""
    mins = total_minutes % (24 * 60)
    return f"{mins // 60:02d}:{mins % 60:02d}"


def _parse_optional_hhmm(raw: str | None) -> int | None:
    """Parse 'HH:MM' into minutes since midnight, raising ValueError on bad syntax."""
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    parts = text.split(":", 1)
    if len(parts) != 2 or not parts[0].isdigit() or not parts[1][:2].isdigit():
        raise ValueError(f"Invalid time {raw!r}; expected HH:MM (24-hour).")
    hour = int(parts[0])
    minute = int(parts[1][:2])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"Invalid time {raw!r}; expected 00:00–23:59.")
    return hour * 60 + minute


def _circular_minute_distance(value: int, target: int) -> int:
    """Shortest distance in minutes on a 24-hour clock."""
    diff = abs((value % 1440) - (target % 1440))
    return min(diff, 1440 - diff)


def _minutes_outside_window(
    value_min: int,
    start_min: int | None,
    end_min: int | None,
) -> int:
    """Return 0 if value_min falls inside [start_min, end_min] (supports overnight wrap), else minutes outside."""
    if start_min is None and end_min is None:
        return 0
    v = value_min % 1440
    if start_min is not None and end_min is not None:
        s = start_min % 1440
        e = end_min % 1440
        if s <= e:
            if s <= v <= e:
                return 0
        else:
            # Overnight wrap e.g. 20:00 -> 06:00
            if v >= s or v <= e:
                return 0
        return min(_circular_minute_distance(v, s), _circular_minute_distance(v, e))
    if start_min is not None:
        s = start_min % 1440
        if v >= s:
            return 0
        return min(s - v, 1440 - (s - v))
    assert end_min is not None
    e = end_min % 1440
    if v <= e:
        return 0
    return min(v - e, 1440 - (v - e))


def _is_north_india_fog_season(
    travel_date: date,
    o_hub: Hub,
    d_hub: Hub,
    transfer_hub: Hub | None = None,
) -> bool:
    """Return True during peak North-India fog season (Dec 1 – Feb 15) on northern rail corridors."""
    m, day = travel_date.month, travel_date.day
    in_fog_window = (m == 12) or (m == 1) or (m == 2 and day <= 15)
    if not in_fog_window:
        return False
    hubs = [o_hub, d_hub] + ([transfer_hub] if transfer_hub else [])
    return any(h.latitude >= 24.5 for h in hubs)


def _compute_route_timing_and_risk(
    o_hub: Hub,
    d_hub: Hub,
    first_mile_leg: LocalTransferLeg,
    last_mile_leg: LocalTransferLeg,
    leg1: TransitLeg,
    buffer_minutes: int,
    travel_date: date,
    transfer_hub: Hub | None = None,
    leg2: TransitLeg | None = None,
    transfer_buffer_minutes: int = 0,
) -> dict[str, object]:
    """Compute door-to-door clock times, platform buffer suggestion, and delay advisories."""
    dep_min = _parse_hhmm_minutes(leg1.departure_time)
    reach_hub_by_min = dep_min - buffer_minutes
    leave_home_min = reach_hub_by_min - first_mile_leg.duration_minutes

    final_arr_str = leg2.arrival_time if leg2 is not None else leg1.arrival_time
    final_hub_arr_min = _parse_hhmm_minutes(final_arr_str)
    door_arr_min = final_hub_arr_min + last_mile_leg.duration_minutes

    warnings: list[str] = []
    risk_score = 0

    recommended_buffer = buffer_minutes
    is_rail = leg1.mode == "rail"
    if is_rail:
        if o_hub.tier == "major":
            recommended_buffer = max(recommended_buffer, 30)
            warnings.append(
                f"Major junction ({o_hub.code}): allow ~{recommended_buffer}m for crowd, security & platform walk."
            )
        elif o_hub.tier == "regional":
            warnings.append(
                f"Regional halt ({o_hub.code}): trains have short 1–2 min stops—be on the platform early."
            )

        fog = _is_north_india_fog_season(travel_date, o_hub, d_hub, transfer_hub)
        if fog:
            recommended_buffer = max(recommended_buffer, 35)
            risk_score += 1
            warnings.append(
                "Winter fog season (Dec–Feb): North-India rail delays of 1–4 hrs are common; check NTES live status before leaving."
            )

        longest_leg_min = max(
            leg1.duration_minutes, leg2.duration_minutes if leg2 else 0
        )
        if longest_leg_min >= 720:
            risk_score += 1
            warnings.append(
                f"Long-haul rail leg ({longest_leg_min // 60}h+): higher chance of cumulative en-route delay."
            )

        if transfer_hub is not None and leg2 is not None:
            min_safe = 180 if fog else 120
            if transfer_buffer_minutes < 120:
                risk_score += 2
                warnings.append(
                    f"Tight connection at {transfer_hub.code} ({transfer_buffer_minutes}m layover): delays on {leg1.service_id} could miss {leg2.service_id}."
                )
            elif transfer_buffer_minutes < min_safe:
                risk_score += 1
                warnings.append(
                    f"Moderate transfer buffer at {transfer_hub.code} ({transfer_buffer_minutes}m){' during fog season' if fog else ''}—monitor leg 1 running status."
                )
    else:
        if leg1.duration_minutes >= 180:
            warnings.append(
                "Multi-segment/long flight: keep extra margin for boarding gate changes & baggage claim."
            )

    arr_hour = (final_hub_arr_min % 1440) // 60
    if 0 <= arr_hour < 5 and last_mile_leg.road_distance_km >= 3.0:
        risk_score += 1
        warnings.append(
            f"Late-night arrival ({final_arr_str}): public buses may not run—plan a pre-booked cab/auto for {last_mile_leg.road_distance_km:.0f} km."
        )

    dep_hour = (dep_min % 1440) // 60
    if 0 <= dep_hour < 5 and first_mile_leg.road_distance_km >= 5.0:
        warnings.append(
            f"Early/overnight departure ({leg1.departure_time}): start early & arrange cab/auto for the {first_mile_leg.road_distance_km:.0f} km first-mile."
        )

    risk_level: Literal["low", "moderate", "high"] = (
        "high" if risk_score >= 3 else ("moderate" if risk_score >= 1 else "low")
    )
    return {
        "recommended_buffer_minutes": recommended_buffer,
        "leave_home_time": _format_minutes_hhmm(leave_home_min),
        "reach_hub_by_time": _format_minutes_hhmm(reach_hub_by_min),
        "final_arrival_time": _format_minutes_hhmm(door_arr_min),
        "delay_risk_level": risk_level,
        "delay_warnings": warnings,
    }


def compute_booking_reminders(
    travel_date: date,
    reference_date: date | None = None,
    has_next_day_leg2: bool = False,
) -> BookingWindowInfo:
    """Compute Indian Railways 60-day ARP (08:00 IST) and Tatkal opening reminders (10:00/11:00 IST)."""
    ref = reference_date or date.today()
    arp_date = travel_date - timedelta(days=TRAIN_BOOKING_WINDOW_DAYS)
    days_until_open = max(0, (arp_date - ref).days)
    arp_is_open = ref >= arp_date
    tatkal_date = travel_date - timedelta(days=1)
    leg2_tatkal = travel_date if has_next_day_leg2 else None

    return BookingWindowInfo(
        travel_date=travel_date.isoformat(),
        arp_open_date=arp_date.isoformat(),
        arp_open_ist=f"{arp_date.isoformat()} 08:00 IST",
        arp_is_open=arp_is_open,
        arp_days_until_open=days_until_open,
        tatkal_date=tatkal_date.isoformat(),
        tatkal_ac_open_ist=f"{tatkal_date.isoformat()} 10:00 IST",
        tatkal_non_ac_open_ist=f"{tatkal_date.isoformat()} 11:00 IST",
        leg2_tatkal_date=leg2_tatkal.isoformat() if leg2_tatkal else None,
        leg2_tatkal_ac_open_ist=f"{leg2_tatkal.isoformat()} 10:00 IST" if leg2_tatkal else None,
        leg2_tatkal_non_ac_open_ist=f"{leg2_tatkal.isoformat()} 11:00 IST" if leg2_tatkal else None,
    )


def score_routes(
    candidates: list[RouteOption],
    preference: PreferenceMode = "balanced",
    depart_after: str | None = None,
    depart_before: str | None = None,
    arrive_after: str | None = None,
    arrive_before: str | None = None,
    prefer_overnight: bool = False,
) -> list[RouteOption]:
    """Normalize cost/time across candidates, apply preference & time-window weights, and rank routes."""
    if not candidates:
        return []

    dep_after_min = _parse_optional_hhmm(depart_after)
    dep_before_min = _parse_optional_hhmm(depart_before)
    arr_after_min = _parse_optional_hhmm(arrive_after)
    arr_before_min = _parse_optional_hhmm(arrive_before)
    has_window = any(
        x is not None for x in (dep_after_min, dep_before_min, arr_after_min, arr_before_min)
    )

    weights = PREFERENCE_WEIGHTS[preference]
    min_cost = min(route.total_cost_inr for route in candidates)
    max_cost = max(route.total_cost_inr for route in candidates)
    min_time = min(route.total_duration_minutes for route in candidates)
    max_time = max(route.total_duration_minutes for route in candidates)

    scored: list[RouteOption] = []
    for route in candidates:
        norm_cost = _normalize(route.total_cost_inr, min_cost, max_cost)
        norm_time = _normalize(float(route.total_duration_minutes), float(min_time), float(max_time))

        dep_m = _parse_hhmm_minutes(route.transit_leg.departure_time)
        arr_str = (
            route.connecting_leg.arrival_time
            if route.connecting_leg is not None
            else route.transit_leg.arrival_time
        )
        arr_m = _parse_hhmm_minutes(arr_str)

        dep_out = _minutes_outside_window(dep_m, dep_after_min, dep_before_min)
        arr_out = _minutes_outside_window(arr_m, arr_after_min, arr_before_min)
        total_out = dep_out + arr_out
        win_match = total_out == 0
        # Soft penalty grows sharply beyond 30m outside requested window (capped at 1.2)
        win_penalty = round(min(1.2, (total_out / 180.0)), 4) if has_window and total_out > 0 else 0.0

        overnight_bonus = 0.0
        if prefer_overnight:
            dep_hr = dep_m // 60
            arr_hr = arr_m // 60
            if (20 <= dep_hr <= 23) and (5 <= arr_hr <= 10):
                overnight_bonus = -0.18
            elif (19 <= dep_hr <= 23) or (5 <= arr_hr <= 10):
                overnight_bonus = -0.06

        composite = max(
            0.0,
            weights["cost"] * norm_cost
            + weights["time"] * norm_time
            + weights["waitlist"] * route.waitlist_penalty
            + win_penalty
            + overnight_bonus,
        )
        scored.append(
            route.model_copy(
                update={
                    "score": round(composite, 4),
                    "time_window_match": win_match,
                    "time_window_penalty": win_penalty,
                }
            )
        )

    scored.sort(
        key=lambda r: (
            0 if r.transfer_hub is None else 1,
            0 if r.time_window_match else 1,
            r.score,
            r.total_cost_inr,
            r.total_duration_minutes,
        )
    )
    return [
        route.model_copy(update={"rank": idx})
        for idx, route in enumerate(scored, start=1)
    ]


def _fetch_transit_legs(
    origin_hub: Hub,
    dest_hub: Hub,
    travel_date: date,
    train_provider: TrainProvider,
    flight_provider: FlightProvider | None = None,
    preferred_classes: tuple[str, ...] | None = None,
    max_transit_fare_inr: float | None = None,
    max_classes_per_train: int | None = None,
    strict_classes: bool = False,
) -> list[TransitLeg]:
    """Dispatch transit search to the matching rail or flight provider for a hub pair."""
    if origin_hub.mode == "rail":
        params = inspect.signature(train_provider.search_trains).parameters
        kwargs: dict[str, object] = {}
        if "preferred_classes" in params:
            kwargs["preferred_classes"] = preferred_classes
        if "max_transit_fare_inr" in params:
            kwargs["max_transit_fare_inr"] = max_transit_fare_inr
        if "max_classes" in params and max_classes_per_train is not None:
            kwargs["max_classes"] = max_classes_per_train
        if "strict_classes" in params:
            kwargs["strict_classes"] = strict_classes
        return train_provider.search_trains(origin_hub, dest_hub, travel_date, **kwargs)  # type: ignore[arg-type]
    if flight_provider is None:
        return []
    return flight_provider.search_flights(origin_hub, dest_hub, travel_date)


def _append_route_option(
    candidates: list[RouteOption],
    o_hub: Hub,
    d_hub: Hub,
    first_mile_leg: LocalTransferLeg,
    last_mile_leg: LocalTransferLeg,
    leg: TransitLeg,
    max_budget_inr: float | None,
    wl_fallback_rail: list[RouteOption] | None = None,
    travel_date: date | None = None,
) -> str:
    """Assemble and append a RouteOption if viable and within budget."""
    total_cost = round(
        first_mile_leg.cost_inr + leg.cost_inr + last_mile_leg.cost_inr, 2
    )
    if max_budget_inr is not None and total_cost > max_budget_inr:
        return "over_budget"

    buffer_minutes = HUB_BUFFER_MINUTES[o_hub.mode]
    total_duration = (
        first_mile_leg.duration_minutes
        + buffer_minutes
        + leg.duration_minutes
        + last_mile_leg.duration_minutes
    )
    penalty = calculate_waitlist_penalty(leg.availability)
    meta = _compute_route_timing_and_risk(
        o_hub=o_hub,
        d_hub=d_hub,
        first_mile_leg=first_mile_leg,
        last_mile_leg=last_mile_leg,
        leg1=leg,
        buffer_minutes=buffer_minutes,
        travel_date=travel_date or date.today(),
    )
    option = RouteOption(
        origin_hub=o_hub,
        dest_hub=d_hub,
        first_mile_leg=first_mile_leg,
        transit_leg=leg,
        last_mile_leg=last_mile_leg,
        buffer_minutes=buffer_minutes,
        total_cost_inr=total_cost,
        total_duration_minutes=total_duration,
        waitlist_penalty=penalty,
        score=0.0,
        rank=0,
        **meta,  # type: ignore[arg-type]
    )
    if not is_viable_availability(leg.availability):
        if (
            wl_fallback_rail is not None
            and o_hub.mode == "rail"
            and leg.availability.status_type != "REGRET"
        ):
            wl_fallback_rail.append(option)
        return "filtered_unviable"

    candidates.append(option)
    return "added"


def _parse_hhmm_minutes(hhmm: str) -> int:
    """Convert 'HH:MM' into minutes since midnight."""
    parts = hhmm.strip().split(":", 1)
    hour = int(parts[0]) % 24
    minute = int(parts[1][:2]) % 60
    return hour * 60 + minute


def _leg1_arrival_datetime(query_date: date, dep_hhmm: str, duration_minutes: int) -> datetime:
    """Compute exact arrival datetime of leg 1 starting on query_date."""
    dep_min = _parse_hhmm_minutes(dep_hhmm)
    return datetime.combine(query_date, time(0, 0)) + timedelta(
        minutes=dep_min + max(1, int(duration_minutes))
    )


def _connection_wait_minutes(
    arr1_dt: datetime,
    leg2_date: date,
    dep2_hhmm: str,
) -> int:
    """Return layover minutes between leg 1 arrival and leg 2 departure."""
    dep2_dt = datetime.combine(leg2_date, time(0, 0)) + timedelta(
        minutes=_parse_hhmm_minutes(dep2_hhmm)
    )
    return int((dep2_dt - arr1_dt).total_seconds() // 60)


def select_connecting_major_hubs(
    origin_coords: tuple[float, float],
    dest_coords: tuple[float, float],
    origin_hubs: list[Hub],
    dest_hubs: list[Hub],
    all_hubs: list[Hub],
    origin_city_name: str,
    dest_city_name: str,
    max_hubs: int = 3,
    pair_counts: dict[tuple[str, str], int] | None = None,
) -> list[Hub]:
    """Rank nearest corridor-aligned major rail hubs for 2-part broken journeys."""
    orig_rail = [h for h in origin_hubs if h.mode == "rail"]
    dest_rail = [h for h in dest_hubs if h.mode == "rail"]
    if not orig_rail or not dest_rail:
        return []

    direct_km = max(haversine_km(origin_coords, dest_coords), 1.0)
    excluded_cities = {origin_city_name.strip().lower(), dest_city_name.strip().lower()}
    orig_codes = [h.code for h in orig_rail]
    dest_codes = [h.code for h in dest_rail]
    candidates = [
        h
        for h in all_hubs
        if h.mode == "rail"
        and h.tier == "major"
        and h.city.strip().lower() not in excluded_cities
    ]
    if pair_counts is None:
        mid_codes = [h.code for h in candidates]
        counts = get_catalog_pair_counts(orig_codes, mid_codes)
        counts.update(get_catalog_pair_counts(mid_codes, dest_codes))
    else:
        counts = pair_counts

    scored: list[tuple[tuple[int, float], Hub]] = []
    for hub in candidates:
        d1 = haversine_km(origin_coords, (hub.latitude, hub.longitude))
        d2 = haversine_km((hub.latitude, hub.longitude), dest_coords)
        if d1 < 25.0 or d2 < 25.0:
            continue
        if (d1 + d2) > direct_km * MAX_CORRIDOR_DETOUR_RATIO + 60.0:
            continue

        leg1_trains = sum(counts.get((o_c, hub.code), 0) for o_c in orig_codes)
        leg2_trains = sum(counts.get((hub.code, d_c), 0) for d_c in dest_codes)
        if counts and (leg1_trains == 0 or leg2_trains == 0):
            continue

        detour_km = max(0.0, (d1 + d2) - direct_km)
        has_both = 0 if (leg1_trains > 0 and leg2_trains > 0) else 1
        rank_val = d1 * 1.15 + detour_km * 1.5 - min(20, leg2_trains) * 5.0
        scored.append(((has_both, rank_val), hub))

    scored.sort(key=lambda item: item[0])
    chosen: list[Hub] = []
    seen_city_count: dict[str, int] = {}
    for _, hub in scored:
        city_key = hub.city.strip().lower()
        if seen_city_count.get(city_key, 0) >= 2:
            continue
        chosen.append(hub)
        seen_city_count[city_key] = seen_city_count.get(city_key, 0) + 1
        if len(chosen) >= max_hubs:
            break
    return chosen


def _append_two_part_route(
    candidates: list[RouteOption],
    o_hub: Hub,
    mid_hub: Hub,
    d_hub: Hub,
    first_mile_leg: LocalTransferLeg,
    last_mile_leg: LocalTransferLeg,
    leg1: TransitLeg,
    leg2: TransitLeg,
    wait_minutes: int,
    max_budget_inr: float | None,
    wl_fallback_rail: list[RouteOption] | None = None,
    travel_date: date | None = None,
) -> str:
    """Assemble and append a 2-part rail RouteOption via mid_hub."""
    if wait_minutes < MIN_CONNECTING_BUFFER_MINUTES or wait_minutes > MAX_CONNECTING_WAIT_MINUTES:
        return "invalid_buffer"

    total_cost = round(
        first_mile_leg.cost_inr + leg1.cost_inr + leg2.cost_inr + last_mile_leg.cost_inr, 2
    )
    if max_budget_inr is not None and total_cost > max_budget_inr:
        return "over_budget"

    buffer_minutes = HUB_BUFFER_MINUTES["rail"]
    total_duration = (
        first_mile_leg.duration_minutes
        + buffer_minutes
        + leg1.duration_minutes
        + wait_minutes
        + leg2.duration_minutes
        + last_mile_leg.duration_minutes
    )
    p1 = calculate_waitlist_penalty(leg1.availability)
    p2 = calculate_waitlist_penalty(leg2.availability)
    penalty = round(max(p1, p2) + 0.15 * min(p1, p2) + 0.08, 4)

    meta = _compute_route_timing_and_risk(
        o_hub=o_hub,
        d_hub=d_hub,
        first_mile_leg=first_mile_leg,
        last_mile_leg=last_mile_leg,
        leg1=leg1,
        buffer_minutes=buffer_minutes,
        travel_date=travel_date or date.today(),
        transfer_hub=mid_hub,
        leg2=leg2,
        transfer_buffer_minutes=wait_minutes,
    )
    option = RouteOption(
        origin_hub=o_hub,
        dest_hub=d_hub,
        first_mile_leg=first_mile_leg,
        transit_leg=leg1,
        last_mile_leg=last_mile_leg,
        transfer_hub=mid_hub,
        connecting_leg=leg2,
        transfer_buffer_minutes=wait_minutes,
        buffer_minutes=buffer_minutes,
        total_cost_inr=total_cost,
        total_duration_minutes=total_duration,
        waitlist_penalty=penalty,
        score=0.0,
        rank=0,
        **meta,  # type: ignore[arg-type]
    )
    if not (is_viable_availability(leg1.availability) and is_viable_availability(leg2.availability)):
        if (
            wl_fallback_rail is not None
            and leg1.availability.status_type != "REGRET"
            and leg2.availability.status_type != "REGRET"
        ):
            wl_fallback_rail.append(option)
        return "filtered_unviable"

    candidates.append(option)
    return "added"


def _search_two_part_rail_routes(
    origin_coords: tuple[float, float],
    dest_coords: tuple[float, float],
    origin_loc_name: str,
    dest_loc_name: str,
    included_origins: list[Hub],
    included_dests: list[Hub],
    all_hubs: list[Hub],
    query_date: date,
    ref_date: date,
    trains: TrainProvider,
    get_transfers: object,
    effective_classes: tuple[str, ...],
    max_classes_per_train: int | None,
    strict_classes: bool,
    max_budget_inr: float | None,
    max_trains_total: int,
    pace_rate_limit: bool,
    candidates: list[RouteOption],
    wl_fallback_rail: list[RouteOption],
) -> tuple[int, int]:
    """Search 2-part broken rail journeys via nearest major corridor hubs (>=90m buffer)."""
    orig_rail = sorted(
        [h for h in included_origins if h.mode == "rail"],
        key=lambda h: (0 if h.tier == "major" else 1, h.distance_from_origin_km or 999.0),
    )[:2]
    dest_rail = sorted(
        [h for h in included_dests if h.mode == "rail"],
        key=lambda h: (0 if h.tier == "major" else 1, h.distance_from_destination_km or 999.0),
    )[:2]
    major_hubs = select_connecting_major_hubs(
        origin_coords=origin_coords,
        dest_coords=dest_coords,
        origin_hubs=included_origins,
        dest_hubs=included_dests,
        all_hubs=all_hubs,
        origin_city_name=origin_loc_name,
        dest_city_name=dest_loc_name,
        max_hubs=3,
    )
    if not orig_rail or not dest_rail or not major_hubs:
        return (0, 0)

    max_train_date = ref_date + timedelta(days=TRAIN_BOOKING_WINDOW_DAYS)
    added_count = 0
    filtered_count = 0
    seen_keys: set[tuple[str, str, str, str, str, str, str]] = set()

    def _collect_pair_legs(
        o_hub: Hub,
        mid_hub: Hub,
        d_hub: Hub,
        legs1: list[TransitLeg],
        legs2_by_date: dict[date, list[TransitLeg]],
    ) -> None:
        nonlocal added_count, filtered_count
        fm, lm = get_transfers(o_hub, d_hub)  # type: ignore[operator]
        for leg1 in legs1:
            if strict_classes and effective_classes and leg1.cabin_or_class not in effective_classes:
                continue
            arr1_dt = _leg1_arrival_datetime(query_date, leg1.departure_time, leg1.duration_minutes)
            leg2_dates = [arr1_dt.date()]
            if arr1_dt.hour >= 14:
                leg2_dates.append(arr1_dt.date() + timedelta(days=1))
            for leg2_date in leg2_dates:
                for leg2 in legs2_by_date.get(leg2_date, ()):
                    if strict_classes and effective_classes and leg2.cabin_or_class not in effective_classes:
                        continue
                    wait_min = _connection_wait_minutes(arr1_dt, leg2_date, leg2.departure_time)
                    key = (
                        o_hub.code,
                        leg1.service_id,
                        leg1.cabin_or_class,
                        mid_hub.code,
                        d_hub.code,
                        leg2.service_id,
                        leg2.cabin_or_class,
                    )
                    if key in seen_keys:
                        continue
                    status = _append_two_part_route(
                        candidates,
                        o_hub,
                        mid_hub,
                        d_hub,
                        fm,
                        lm,
                        leg1,
                        leg2,
                        wait_min,
                        max_budget_inr,
                        wl_fallback_rail,
                        travel_date=query_date,
                    )
                    if status == "added":
                        seen_keys.add(key)
                        added_count += 1
                    elif status == "filtered_unviable":
                        seen_keys.add(key)
                        filtered_count += 1

    if hasattr(trains, "discover_trains") and hasattr(trains, "fetch_prioritized_batch"):
        leg1_sched: dict[tuple[str, str], list[dict[str, object]]] = {}
        needed_leg2_queries: dict[tuple[str, str, date], tuple[Hub, Hub, date]] = {}

        for o_hub in orig_rail:
            for mid_hub in major_hubs:
                try:
                    discovered1 = trains.discover_trains(  # type: ignore[attr-defined]
                        o_hub,
                        mid_hub,
                        query_date,
                        reference_date=ref_date,
                        pace_rate_limit=pace_rate_limit,
                    )
                except RuntimeError:
                    discovered1 = []
                if not discovered1:
                    continue
                leg1_sched[(o_hub.code, mid_hub.code)] = discovered1
                for tr1 in discovered1:
                    arr1_dt = _leg1_arrival_datetime(
                        query_date,
                        str(tr1.get("dep_time") or "00:00"),
                        int(tr1.get("duration_minutes") or 180),
                    )
                    cand_dates = [arr1_dt.date()]
                    if arr1_dt.hour >= 14:
                        cand_dates.append(arr1_dt.date() + timedelta(days=1))
                    for d_hub in dest_rail:
                        for c_date in cand_dates:
                            if query_date <= c_date <= max_train_date:
                                needed_leg2_queries[(mid_hub.code, d_hub.code, c_date)] = (
                                    mid_hub,
                                    d_hub,
                                    c_date,
                                )

        leg2_sched: dict[tuple[str, str, date], list[dict[str, object]]] = {}
        for q_key, (mid_hub, d_hub, c_date) in needed_leg2_queries.items():
            try:
                discovered2 = trains.discover_trains(  # type: ignore[attr-defined]
                    mid_hub,
                    d_hub,
                    c_date,
                    reference_date=ref_date,
                    pace_rate_limit=pace_rate_limit,
                )
            except RuntimeError:
                discovered2 = []
            if discovered2:
                leg2_sched[q_key] = discovered2

        matched_pairs: list[
            tuple[float, Hub, Hub, Hub, dict[str, object], dict[str, object], date, int]
        ] = []
        for o_hub in orig_rail:
            for mid_hub in major_hubs:
                for tr1 in leg1_sched.get((o_hub.code, mid_hub.code), ()):
                    dur1 = int(tr1.get("duration_minutes") or 180)
                    arr1_dt = _leg1_arrival_datetime(
                        query_date, str(tr1.get("dep_time") or "00:00"), dur1
                    )
                    cand_dates = [arr1_dt.date()]
                    if arr1_dt.hour >= 14:
                        cand_dates.append(arr1_dt.date() + timedelta(days=1))
                    for d_hub in dest_rail:
                        for c_date in cand_dates:
                            for tr2 in leg2_sched.get((mid_hub.code, d_hub.code, c_date), ()):
                                dur2 = int(tr2.get("duration_minutes") or 180)
                                wait_min = _connection_wait_minutes(
                                    arr1_dt, c_date, str(tr2.get("dep_time") or "00:00")
                                )
                                if (
                                    wait_min < MIN_CONNECTING_BUFFER_MINUTES
                                    or wait_min > MAX_CONNECTING_WAIT_MINUTES
                                ):
                                    continue
                                total_est = (
                                    (o_hub.distance_from_origin_km or 0.0) * 2.0
                                    + (d_hub.distance_from_destination_km or 0.0) * 3.0
                                    + dur1
                                    + wait_min
                                    + dur2
                                )
                                matched_pairs.append(
                                    (total_est, o_hub, mid_hub, d_hub, tr1, tr2, c_date, wait_min)
                                )

        matched_pairs.sort(key=lambda item: item[0])
        matched_pairs = matched_pairs[:12]
        if not matched_pairs:
            return (0, 0)

        fetch_cap = max(12, max_trains_total)
        unique_fetches: dict[tuple[str, str, date, str], tuple[Hub, Hub, dict[str, object], date]] = {}
        admitted_pairs = []
        for entry in matched_pairs:
            _, o_hub, mid_hub, d_hub, tr1, tr2, c_date, _ = entry
            k1 = (o_hub.code, mid_hub.code, query_date, str(tr1.get("train_no") or ""))
            k2 = (mid_hub.code, d_hub.code, c_date, str(tr2.get("train_no") or ""))
            new_needed = int(k1 not in unique_fetches) + int(k2 not in unique_fetches)
            if len(unique_fetches) + new_needed > fetch_cap and admitted_pairs:
                break
            unique_fetches[k1] = (o_hub, mid_hub, tr1, query_date)
            unique_fetches[k2] = (mid_hub, d_hub, tr2, c_date)
            admitted_pairs.append(entry)

        by_date: dict[date, list[tuple[Hub, Hub, dict[str, object], float | None]]] = {}
        for h_a, h_b, tr_d, t_date in unique_fetches.values():
            by_date.setdefault(t_date, []).append((h_a, h_b, tr_d, max_budget_inr))

        fetched_legs: dict[tuple[str, str, date, str], list[TransitLeg]] = {}
        batch_params = inspect.signature(trains.fetch_prioritized_batch).parameters  # type: ignore[attr-defined]
        batch_kwargs: dict[str, object] = {
            "preferred_classes": effective_classes,
            "pace_rate_limit": pace_rate_limit,
        }
        if "max_classes" in batch_params and max_classes_per_train is not None:
            batch_kwargs["max_classes"] = max_classes_per_train
        if "strict_classes" in batch_params:
            batch_kwargs["strict_classes"] = strict_classes

        for t_date, tasks in by_date.items():
            try:
                legs_out, _, _ = trains.fetch_prioritized_batch(  # type: ignore[attr-defined]
                    tasks,
                    t_date,
                    **batch_kwargs,
                )
            except RuntimeError:
                continue
            for h_a, h_b, leg in legs_out:
                fetched_legs.setdefault((h_a.code, h_b.code, t_date, leg.service_id), []).append(leg)

        for _, o_hub, mid_hub, d_hub, tr1, tr2, c_date, _ in admitted_pairs:
            t1_no = str(tr1.get("train_no") or "")
            t2_no = str(tr2.get("train_no") or "")
            legs1 = fetched_legs.get((o_hub.code, mid_hub.code, query_date, t1_no), [])
            legs2 = fetched_legs.get((mid_hub.code, d_hub.code, c_date, t2_no), [])
            if legs1 and legs2:
                _collect_pair_legs(o_hub, mid_hub, d_hub, legs1, {c_date: legs2})
        return (added_count, filtered_count)

    # Generic TrainProvider fallback (MockTrainProvider / simple search_trains implementations)
    for o_hub in orig_rail:
        for mid_hub in major_hubs:
            legs1 = _fetch_transit_legs(
                o_hub,
                mid_hub,
                query_date,
                trains,
                flight_provider=None,
                preferred_classes=effective_classes,
                max_transit_fare_inr=max_budget_inr,
                max_classes_per_train=max_classes_per_train,
                strict_classes=strict_classes,
            )
            if not legs1:
                continue
            needed_dates: set[date] = set()
            for leg1 in legs1:
                arr1_dt = _leg1_arrival_datetime(
                    query_date, leg1.departure_time, leg1.duration_minutes
                )
                for cand_date in (
                    [arr1_dt.date(), arr1_dt.date() + timedelta(days=1)]
                    if arr1_dt.hour >= 14
                    else [arr1_dt.date()]
                ):
                    if query_date <= cand_date <= max_train_date:
                        needed_dates.add(cand_date)
            for d_hub in dest_rail:
                legs2_by_date: dict[date, list[TransitLeg]] = {}
                for leg2_date in sorted(needed_dates):
                    legs2_by_date[leg2_date] = _fetch_transit_legs(
                        mid_hub,
                        d_hub,
                        leg2_date,
                        trains,
                        flight_provider=None,
                        preferred_classes=effective_classes,
                        max_transit_fare_inr=max_budget_inr,
                        max_classes_per_train=max_classes_per_train,
                        strict_classes=strict_classes,
                    )
                _collect_pair_legs(o_hub, mid_hub, d_hub, legs1, legs2_by_date)
    return (added_count, filtered_count)


def _train_proximity_rank(o_hub: Hub, d_hub: Hub, train: dict[str, object]) -> float:
    """Rank individual trains globally giving higher priority to nearby stations."""
    o_dist = o_hub.distance_from_origin_km or 0.0
    d_dist = d_hub.distance_from_destination_km or 0.0
    d_pen = d_dist if d_dist <= 15.0 else d_dist * 1.8
    tier_pen = (
        0.0
        if o_dist <= 8.0
        else (35.0 if o_hub.tier == "regional" else _TIER_PRIORITY.get(o_hub.tier, 2) * 10.0)
    )
    duration = float(train.get("duration_minutes") or 600)
    return (o_dist + d_pen + tier_pen) * 10.0 + duration * 0.1


def optimize_routes(
    origin_city: str = DEFAULT_ORIGIN_CITY,
    destination_city: str = DEFAULT_DESTINATION_CITY,
    travel_date: date | None = None,
    origin_radius_km: float = DEFAULT_ORIGIN_RADIUS_KM,
    dest_radius_km: float = DEFAULT_DEST_RADIUS_KM,
    preference: PreferenceMode = "balanced",
    mode_filter: TransportMode | None = None,
    max_budget_inr: float | None = None,
    max_hubs_per_mode: int = MAX_HUBS_PER_MODE,
    max_rail_pairs: int = MAX_RAIL_PAIRS,
    max_flight_pairs: int = MAX_FLIGHT_PAIRS,
    max_trains_total: int = MAX_TRAINS_TOTAL,
    pace_rate_limit: bool = False,
    preferred_classes: tuple[str, ...] | None = None,
    max_classes_per_train: int | None = None,
    strict_classes: bool = False,
    depart_after: str | None = None,
    depart_before: str | None = None,
    arrive_after: str | None = None,
    arrive_before: str | None = None,
    time_filter_strict: bool = False,
    prefer_overnight: bool = False,
    origin_station_code: str | None = None,
    dest_station_code: str | None = None,
    hub_provider: HubProvider | None = None,
    taxi_provider: TaxiProvider | None = None,
    train_provider: TrainProvider | None = None,
    flight_provider: FlightProvider | None = None,
    reference_date: date | None = None,
) -> OptimizationResult:
    """Filter origin & destination hubs by radius, assemble 3-leg routes, and rank."""
    # Validate time-window syntax up front before any hub or API calls
    _parse_optional_hhmm(depart_after)
    _parse_optional_hhmm(depart_before)
    _parse_optional_hhmm(arrive_after)
    _parse_optional_hhmm(arrive_before)

    ref_date = reference_date or date.today()
    query_date = travel_date or (ref_date + timedelta(days=1))
    days_ahead = (query_date - ref_date).days

    if days_ahead < 0:
        raise ValueError(
            f"Travel date {query_date.isoformat()} is in the past (today is {ref_date.isoformat()})."
        )
    if days_ahead > FLIGHT_BOOKING_WINDOW_DAYS:
        raise ValueError(
            f"Travel date {query_date.isoformat()} is {days_ahead} days ahead, "
            f"exceeding the {FLIGHT_BOOKING_WINDOW_DAYS}-day maximum advance window."
        )

    hubs_dir = hub_provider or get_hub_provider()
    resolve_params = inspect.signature(hubs_dir.resolve_city).parameters
    if "station_code" in resolve_params:
        origin_loc = hubs_dir.resolve_city(origin_city, station_code=origin_station_code)  # type: ignore[call-arg]
        dest_loc = hubs_dir.resolve_city(destination_city, station_code=dest_station_code)  # type: ignore[call-arg]
    else:
        origin_loc = hubs_dir.resolve_city(origin_city)
        dest_loc = hubs_dir.resolve_city(destination_city)

    # Identify exact selected station codes when picked from railways.db
    pref_origin_code = (origin_station_code or "").strip().upper() or (
        origin_loc.aliases[0].upper()
        if len(origin_loc.aliases) == 1 and 1 <= len(origin_loc.aliases[0]) <= 6 and origin_loc.aliases[0].isupper()
        else None
    )
    pref_dest_code = (dest_station_code or "").strip().upper() or (
        dest_loc.aliases[0].upper()
        if len(dest_loc.aliases) == 1 and 1 <= len(dest_loc.aliases[0]) <= 6 and dest_loc.aliases[0].isupper()
        else None
    )
    if (
        (pref_origin_code and pref_dest_code and pref_origin_code == pref_dest_code)
        or (
            origin_loc.name.strip().lower() == dest_loc.name.strip().lower()
            and haversine_km(
                (origin_loc.latitude, origin_loc.longitude),
                (dest_loc.latitude, dest_loc.longitude),
            )
            < 1.0
        )
    ):
        raise ValueError("Origin and destination stations/cities must be different.")
    all_hubs = hubs_dir.load_hubs()

    origin_coords = (origin_loc.latitude, origin_loc.longitude)
    dest_coords = (dest_loc.latitude, dest_loc.longitude)

    warnings: list[str] = []
    trains_within_window = days_ahead <= TRAIN_BOOKING_WINDOW_DAYS
    if not trains_within_window:
        warnings.append(
            f"Date is {days_ahead} days ahead (Indian Railways ARP is {TRAIN_BOOKING_WINDOW_DAYS} days). "
            f"Train bookings are not yet open; showing flights only (up to {FLIGHT_BOOKING_WINDOW_DAYS} days)."
        )

    included_origins, excluded_origins = filter_hubs_within_radius(
        point_coords=origin_coords,
        hubs=all_hubs,
        max_radius_km=origin_radius_km,
        side="origin",
    )
    included_dests, excluded_dests = filter_hubs_within_radius(
        point_coords=dest_coords,
        hubs=all_hubs,
        max_radius_km=dest_radius_km,
        side="destination",
    )

    # Force-include the exact user-selected railway station (even if low train count or not in CSV)
    if hasattr(hubs_dir, "get_station_hub"):
        if pref_origin_code:
            exact_o = hubs_dir.get_station_hub(pref_origin_code)  # type: ignore[attr-defined]
            if exact_o is not None:
                if not any(h.code == exact_o.code for h in included_origins):
                    dist = round(haversine_km(origin_coords, (exact_o.latitude, exact_o.longitude)), 1)
                    included_origins.insert(0, exact_o.model_copy(update={"distance_from_origin_km": dist}))
                    excluded_origins = [h for h in excluded_origins if h.code != exact_o.code]
                if not any(h.code == exact_o.code for h in all_hubs):
                    all_hubs = [exact_o, *all_hubs]
        if pref_dest_code:
            exact_d = hubs_dir.get_station_hub(pref_dest_code)  # type: ignore[attr-defined]
            if exact_d is not None:
                if not any(h.code == exact_d.code for h in included_dests):
                    dist = round(haversine_km(dest_coords, (exact_d.latitude, exact_d.longitude)), 1)
                    included_dests.insert(0, exact_d.model_copy(update={"distance_from_destination_km": dist}))
                    excluded_dests = [h for h in excluded_dests if h.code != exact_d.code]
                if not any(h.code == exact_d.code for h in all_hubs):
                    all_hubs = [exact_d, *all_hubs]

    # Dynamic railways.db station enrichment for non-CSV towns/cities lacking a curated hub nearby
    if hasattr(hubs_dir, "nearby_db_rail_hubs"):
        existing_codes = {h.code for h in all_hubs}
        has_near_origin_rail = any(
            h.mode == "rail" and (h.distance_from_origin_km or 999.0) <= 20.0
            for h in included_origins
        )
        has_near_dest_rail = any(
            h.mode == "rail" and (h.distance_from_destination_km or 999.0) <= 20.0
            for h in included_dests
        )
        added_db_hubs: list[Hub] = []
        if not has_near_origin_rail:
            extra_o = hubs_dir.nearby_db_rail_hubs(  # type: ignore[attr-defined]
                origin_coords, origin_radius_km, existing_codes=existing_codes, min_trains=4, limit=4
            )
            for h in extra_o:
                dist = round(haversine_km(origin_coords, (h.latitude, h.longitude)), 1)
                included_origins.append(h.model_copy(update={"distance_from_origin_km": dist}))
                added_db_hubs.append(h)
                existing_codes.add(h.code)
            if extra_o:
                included_origins.sort(key=lambda h: h.distance_from_origin_km or 0.0)
        if not has_near_dest_rail:
            extra_d = hubs_dir.nearby_db_rail_hubs(  # type: ignore[attr-defined]
                dest_coords, dest_radius_km, existing_codes=existing_codes, min_trains=4, limit=4
            )
            for h in extra_d:
                dist = round(haversine_km(dest_coords, (h.latitude, h.longitude)), 1)
                included_dests.append(h.model_copy(update={"distance_from_destination_km": dist}))
                added_db_hubs.append(h)
                existing_codes.add(h.code)
            if extra_d:
                included_dests.sort(key=lambda h: h.distance_from_destination_km or 0.0)
        if added_db_hubs:
            all_hubs = [*all_hubs, *added_db_hubs]

    first_mile_tool = taxi_provider or get_taxi_provider()
    trains = train_provider or get_train_provider()
    flights = flight_provider or get_flight_provider()

    effective_mode_filter = mode_filter
    rail_ready = not hasattr(trains, "api_ready") or trains.api_ready()
    flight_ready = not hasattr(flights, "api_ready") or flights.api_ready()

    if effective_mode_filter == "rail" and not rail_ready:
        raise RuntimeError(
            "IRCTC_DEV_API_KEY is not configured. Add IRCTC_DEV_API_KEY to .env for live trains "
            "(or set USE_MOCK_PROVIDERS=true / pass --mock)."
        )
    if effective_mode_filter == "flight" and not flight_ready:
        raise RuntimeError(
            "IGNAV_API_KEY is not configured. "
            "Add it to .env for live flights (or set USE_MOCK_PROVIDERS=true / pass --mock)."
        )
    if effective_mode_filter is None:
        if not rail_ready and not flight_ready:
            raise RuntimeError(
                "Live API credentials are not configured. Set IRCTC_DEV_API_KEY (and optionally "
                "IGNAV_API_KEY) in .env, or pass --mock."
            )
        if not rail_ready:
            effective_mode_filter = "flight"
            warnings.append(
                "Live rail search skipped: IRCTC_DEV_API_KEY is not configured."
            )
        elif not flight_ready:
            effective_mode_filter = "rail"
            warnings.append(
                "Live flight search skipped: IGNAV_API_KEY is not configured."
            )

    first_mile_cache: dict[str, LocalTransferLeg] = {}
    last_mile_cache: dict[str, LocalTransferLeg] = {}

    hub_pairs = select_candidate_hub_pairs(
        origin_coords=origin_coords,
        dest_coords=dest_coords,
        origin_hubs=included_origins,
        dest_hubs=included_dests,
        mode_filter=effective_mode_filter,
        trains_within_window=trains_within_window,
        max_hubs_per_mode=max_hubs_per_mode,
        preference=preference,
        max_rail_pairs=max_rail_pairs,
        max_flight_pairs=max_flight_pairs,
        preferred_origin_code=pref_origin_code,
        preferred_dest_code=pref_dest_code,
    )

    effective_classes = preferred_classes or PREFERENCE_CLASS_ORDER[preference]
    candidates: list[RouteOption] = []
    wl_fallback_rail: list[RouteOption] = []
    pair_errors: list[str] = []
    deferred_rail_checks = 0
    retry_after_seconds = 0
    filtered_unviable = 0

    def _get_transfers(o_hub: Hub, d_hub: Hub) -> tuple[LocalTransferLeg, LocalTransferLeg]:
        if o_hub.code not in first_mile_cache:
            first_mile_cache[o_hub.code] = first_mile_tool.get_transfer(
                origin_coords, o_hub, direction="first_mile"
            )
        if d_hub.code not in last_mile_cache:
            last_mile_cache[d_hub.code] = first_mile_tool.get_transfer(
                dest_coords, d_hub, direction="last_mile"
            )
        return first_mile_cache[o_hub.code], last_mile_cache[d_hub.code]

    rail_pairs = [(o, d) for o, d in hub_pairs if o.mode == "rail"]
    flight_pairs = [(o, d) for o, d in hub_pairs if o.mode == "flight"]

    # Run flight queries concurrently alongside prioritized rail batch discovery/checks
    flight_future: Future[list[tuple[Hub, Hub, list[TransitLeg]]]] | None = None
    flight_pool: ThreadPoolExecutor | None = None
    flight_warnings: list[str] = []
    use_prioritized_rail = bool(
        rail_pairs and hasattr(trains, "discover_trains") and hasattr(trains, "fetch_prioritized_batch")
    )

    if use_prioritized_rail and flight_pairs:
        flight_tasks: list[tuple[Hub, Hub, float | None]] = []
        for o_hub, d_hub in flight_pairs:
            fm, lm = _get_transfers(o_hub, d_hub)
            rem_b: float | None = None
            if max_budget_inr is not None:
                rem_b = round(max_budget_inr - (fm.cost_inr + lm.cost_inr), 2)
                if rem_b <= 0:
                    continue
                if rem_b < 1500.0:
                    flight_warnings.append(
                        f"Skipped flight search {o_hub.code}->{d_hub.code} to save credits "
                        f"(remaining budget ₹{rem_b:,.0f} < ₹1,500)."
                    )
                    continue
            flight_tasks.append((o_hub, d_hub, rem_b))

        if flight_tasks:
            def _fetch_all_flights() -> list[tuple[Hub, Hub, list[TransitLeg]]]:
                out_f: list[tuple[Hub, Hub, list[TransitLeg]]] = []
                for fo, fd, _rem in flight_tasks:
                    out_f.append((fo, fd, flights.search_flights(fo, fd, query_date)))
                return out_f

            flight_pool = ThreadPoolExecutor(max_workers=1)
            flight_future = flight_pool.submit(_fetch_all_flights)

    # When provider supports local discovery + prioritized batching, rank trains globally
    # by nearby station proximity, cap to max_trains_total (20), and enforce rate limit.
    if use_prioritized_rail:
        scored_rail_tasks: list[tuple[float, Hub, Hub, dict[str, object], float | None]] = []
        discovery_deferred = 0
        discovery_retry = 0
        for pair_idx, (o_hub, d_hub) in enumerate(rail_pairs):
            fm, lm = _get_transfers(o_hub, d_hub)
            rem_budget: float | None = None
            if max_budget_inr is not None:
                rem_budget = round(max_budget_inr - (fm.cost_inr + lm.cost_inr), 2)
                if rem_budget <= 0:
                    continue
            try:
                discovered = trains.discover_trains(  # type: ignore[attr-defined]
                    o_hub,
                    d_hub,
                    query_date,
                    reference_date=ref_date,
                    pace_rate_limit=pace_rate_limit,
                )
            except RuntimeError as exc:
                msg = str(exc).lower()
                if "authentication failed" in msg or "402" in msg:
                    if flight_pool is not None:
                        flight_pool.shutdown(wait=False, cancel_futures=True)
                    raise
                if "429" in msg or "rate limit" in msg:
                    discovery_deferred = len(rail_pairs) - pair_idx
                    discovery_retry = max(discovery_retry, 62)
                    break
                pair_errors.append(f"{o_hub.code}->{d_hub.code}: {exc}")
                continue
            for tr in discovered:
                scored_rail_tasks.append(
                    (_train_proximity_rank(o_hub, d_hub, tr), o_hub, d_hub, tr, rem_budget)
                )

        scored_rail_tasks.sort(key=lambda item: item[0])
        if max_trains_total > 0 and len(scored_rail_tasks) > max_trains_total:
            scored_rail_tasks = scored_rail_tasks[:max_trains_total]

        prioritized_tasks = [
            (o_hub, d_hub, tr, rem_budget)
            for _, o_hub, d_hub, tr, rem_budget in scored_rail_tasks
        ]
        batch_params = inspect.signature(trains.fetch_prioritized_batch).parameters  # type: ignore[attr-defined]
        batch_kwargs: dict[str, object] = {
            "preferred_classes": effective_classes,
            "pace_rate_limit": pace_rate_limit,
        }
        if "max_classes" in batch_params and max_classes_per_train is not None:
            batch_kwargs["max_classes"] = max_classes_per_train
        if "strict_classes" in batch_params:
            batch_kwargs["strict_classes"] = strict_classes
        batch_legs, deferred_rail_checks, retry_after_seconds = trains.fetch_prioritized_batch(  # type: ignore[attr-defined]
            prioritized_tasks,
            query_date,
            **batch_kwargs,
        )
        if discovery_deferred > 0:
            deferred_rail_checks += discovery_deferred
            retry_after_seconds = max(retry_after_seconds, discovery_retry)
        for o_hub, d_hub, leg in batch_legs:
            if strict_classes and effective_classes and leg.cabin_or_class not in effective_classes:
                continue
            fm, lm = _get_transfers(o_hub, d_hub)
            if (
                _append_route_option(
                    candidates,
                    o_hub,
                    d_hub,
                    fm,
                    lm,
                    leg,
                    max_budget_inr,
                    wl_fallback_rail,
                    travel_date=query_date,
                )
                == "filtered_unviable"
            ):
                filtered_unviable += 1

        if deferred_rail_checks > 0:
            warnings.append(
                f"Checked nearest live availability within the rate limit; "
                f"{deferred_rail_checks} check(s) deferred — retry after {retry_after_seconds}s."
            )

        warnings.extend(flight_warnings)
        if flight_future is not None:
            try:
                for fo, fd, legs_f in flight_future.result():
                    fm, lm = _get_transfers(fo, fd)
                    for leg in legs_f:
                        if (
                            _append_route_option(
                                candidates,
                                fo,
                                fd,
                                fm,
                                lm,
                                leg,
                                max_budget_inr,
                                wl_fallback_rail,
                                travel_date=query_date,
                            )
                            == "filtered_unviable"
                        ):
                            filtered_unviable += 1
            except RuntimeError as exc:
                msg = str(exc).lower()
                if "authentication failed" in msg or "limit" in msg:
                    raise
                pair_errors.append(f"flights: {exc}")
            finally:
                if flight_pool is not None:
                    flight_pool.shutdown(wait=False)
        elif flight_pool is not None:
            flight_pool.shutdown(wait=False)
        remaining_pairs = []
    else:
        remaining_pairs = hub_pairs

    for o_hub, d_hub in remaining_pairs:
        first_mile_leg, last_mile_leg = _get_transfers(o_hub, d_hub)
        remaining_budget: float | None = None
        if max_budget_inr is not None:
            remaining_budget = round(
                max_budget_inr - (first_mile_leg.cost_inr + last_mile_leg.cost_inr), 2
            )
            if remaining_budget <= 0:
                continue
        if o_hub.mode == "flight" and remaining_budget is not None and remaining_budget < 1500.0:
            warnings.append(
                f"Skipped flight search {o_hub.code}->{d_hub.code} to save credits "
                f"(remaining budget ₹{remaining_budget:,.0f} < ₹1,500)."
            )
            continue

        try:
            transit_legs = _fetch_transit_legs(
                o_hub,
                d_hub,
                query_date,
                trains,
                flights,
                preferred_classes=effective_classes,
                max_transit_fare_inr=remaining_budget,
                max_classes_per_train=max_classes_per_train,
                strict_classes=strict_classes,
            )
        except RuntimeError as exc:
            msg = str(exc).lower()
            if "authentication failed" in msg or "limit" in msg:
                raise
            pair_errors.append(f"{o_hub.code}->{d_hub.code}: {exc}")
            continue

        for leg in transit_legs:
            if (
                strict_classes
                and effective_classes
                and o_hub.mode == "rail"
                and leg.cabin_or_class not in effective_classes
            ):
                continue
            if (
                _append_route_option(
                    candidates,
                    o_hub,
                    d_hub,
                    first_mile_leg,
                    last_mile_leg,
                    leg,
                    max_budget_inr,
                    wl_fallback_rail,
                    travel_date=query_date,
                )
                == "filtered_unviable"
            ):
                filtered_unviable += 1

    rail_count = sum(1 for r in candidates if r.transit_leg.mode == "rail")
    if (
        rail_count < MIN_RAIL_RESULTS
        and trains_within_window
        and effective_mode_filter != "flight"
        and rail_ready
    ):
        two_part_added, two_part_filtered = _search_two_part_rail_routes(
            origin_coords=origin_coords,
            dest_coords=dest_coords,
            origin_loc_name=origin_loc.name,
            dest_loc_name=dest_loc.name,
            included_origins=included_origins,
            included_dests=included_dests,
            all_hubs=all_hubs,
            query_date=query_date,
            ref_date=ref_date,
            trains=trains,
            get_transfers=_get_transfers,
            effective_classes=effective_classes,
            max_classes_per_train=max_classes_per_train,
            strict_classes=strict_classes,
            max_budget_inr=max_budget_inr,
            max_trains_total=max_trains_total,
            pace_rate_limit=pace_rate_limit,
            candidates=candidates,
            wl_fallback_rail=wl_fallback_rail,
        )
        filtered_unviable += two_part_filtered
        if two_part_added > 0:
            warnings.append(
                f"Direct viable rail routes < {MIN_RAIL_RESULTS}; added {two_part_added} broken 2-part rail route(s) via major hubs (≥{MIN_CONNECTING_BUFFER_MINUTES}m buffer)."
            )

    rail_count = sum(1 for r in candidates if r.transit_leg.mode == "rail")
    if rail_count < MIN_RAIL_RESULTS and wl_fallback_rail:
        wl_fallback_rail.sort(
            key=lambda r: (r.waitlist_penalty, r.total_duration_minutes, r.total_cost_inr)
        )
        needed = MIN_RAIL_RESULTS - rail_count
        restored = wl_fallback_rail[:needed]
        candidates.extend(restored)
        filtered_unviable = max(0, filtered_unviable - len(restored))
        warnings.append(
            f"Relaxed waitlist limits for {len(restored)} option(s) to ensure at least {MIN_RAIL_RESULTS} rail results."
        )

    if filtered_unviable > 0:
        warnings.append(
            f"Filtered out {filtered_unviable} unviable option(s) (REGRET or GNWL>40 / RLWL>=20 / PQWL>=15 / TQWL>=10)."
        )

    if pair_errors:
        if not candidates:
            raise RuntimeError(pair_errors[0])
        warnings.append(f"Some hub pairs returned errors ({len(pair_errors)} skipped).")

    ranked_routes = score_routes(
        candidates,
        preference=preference,
        depart_after=depart_after,
        depart_before=depart_before,
        arrive_after=arrive_after,
        arrive_before=arrive_before,
        prefer_overnight=prefer_overnight,
    )
    has_time_window = any(
        bool(v and v.strip()) for v in (depart_after, depart_before, arrive_after, arrive_before)
    )
    if has_time_window:
        matching = [r for r in ranked_routes if r.time_window_match]
        if time_filter_strict:
            dropped = len(ranked_routes) - len(matching)
            ranked_routes = [
                r.model_copy(update={"rank": idx})
                for idx, r in enumerate(matching, start=1)
            ]
            if dropped > 0:
                warnings.append(
                    f"Strict time window hid {dropped} route(s) outside your requested departure/arrival window."
                )
        elif not matching and ranked_routes:
            warnings.append(
                "No routes fell strictly inside your time window; showing closest alternatives ranked by window fit."
            )

    has_next_day_leg2 = any(
        r.transfer_hub is not None
        and r.connecting_leg is not None
        and _leg1_arrival_datetime(
            query_date, r.transit_leg.departure_time, r.transit_leg.duration_minutes
        ).date()
        > query_date
        for r in ranked_routes
    )
    booking_info = compute_booking_reminders(
        query_date,
        reference_date=ref_date,
        has_next_day_leg2=has_next_day_leg2,
    )

    return OptimizationResult(
        origin_city=origin_loc,
        destination_city=dest_loc,
        routes=ranked_routes,
        included_origin_hubs=included_origins,
        excluded_origin_hubs=excluded_origins,
        included_dest_hubs=included_dests,
        excluded_dest_hubs=excluded_dests,
        days_ahead=days_ahead,
        deferred_rail_checks=deferred_rail_checks,
        retry_after_seconds=retry_after_seconds,
        booking_info=booking_info,
        warnings=warnings,
    )
