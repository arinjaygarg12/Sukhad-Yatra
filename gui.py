"""Interactive 3D desktop GUI for the Pan-India Multi-Modal Journey Optimizer (Windows-ready).

Drop-in replacement for gui.py: preserves all public functions, classes, constants,
backend API calls, and local optimizer fallback using only Python stdlib + httpx.
"""

from __future__ import annotations

import calendar
import ctypes
import json
import math
import sys
import threading
import time
import tkinter as tk
from datetime import date, timedelta
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Callable

import httpx

from config import (
    APP_CLIENT_TOKEN,
    BACKEND_URL,
    CACHE_DIR,
    DEFAULT_DEST_RADIUS_KM,
    DEFAULT_DESTINATION_CITY,
    DEFAULT_ORIGIN_CITY,
    DEFAULT_ORIGIN_RADIUS_KM,
    FLIGHT_BOOKING_WINDOW_DAYS,
    LOCAL_TRANSFER_RATE_PER_KM,
    MAX_RAIL_PAIRS,
    MAX_TRAINS_TOTAL,
    TRAIN_BOOKING_WINDOW_DAYS,
    use_mock_providers,
)
from models import AvailabilityStatus, OptimizationResult, PreferenceMode, RouteOption, TransportMode
from optimizer import optimize_routes
from providers import get_flight_provider, get_hub_provider, get_train_provider


BACKEND_WAKE_COOLDOWN_SECONDS = 15 * 60
BACKEND_STATE_PATH = CACHE_DIR / "backend_state.json"
BACKEND_MAX_HTTP_500_ATTEMPTS = 3
BACKEND_RETRY_BACKOFF_SECONDS = (2.0, 4.0)


def load_last_backend_call_ts(state_path: Path = BACKEND_STATE_PATH) -> float | None:
    """Return Unix timestamp of the most recent backend call, or None if unavailable."""
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        val = float(data.get("last_call_ts"))
        return val if val > 0 else None
    except Exception:
        return None


def record_backend_call_ts(
    ts: float | None = None,
    state_path: Path = BACKEND_STATE_PATH,
) -> None:
    """Persist the Unix timestamp of the most recent backend call locally."""
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"last_call_ts": float(time.time() if ts is None else ts)}
        state_path.write_text(json.dumps(payload), encoding="utf-8")
    except Exception:
        pass


def should_wake_backend(
    now_ts: float | None = None,
    cooldown_seconds: int = BACKEND_WAKE_COOLDOWN_SECONDS,
    state_path: Path = BACKEND_STATE_PATH,
) -> bool:
    """Return True if no backend call was recorded within the last cooldown_seconds."""
    last = load_last_backend_call_ts(state_path)
    if last is None:
        return True
    now = time.time() if now_ts is None else now_ts
    return (now - last) >= cooldown_seconds


def _is_retryable_backend_response(resp: httpx.Response) -> bool:
    """Return True for transient cold-start/gateway HTTP errors (500, 503, 504, and non-auth 502)."""
    if resp.status_code in {500, 503, 504}:
        return True
    if resp.status_code == 502:
        detail = ""
        try:
            detail = str(resp.json().get("detail") or "").lower()
        except Exception:
            detail = ""
        permanent_markers = (
            "authentication failed",
            "invalid api key",
            "not configured",
            "credit",
            "http 401",
            "http 402",
            "http 403",
        )
        return not any(marker in detail for marker in permanent_markers)
    return False


def _post_optimize_with_500_retry(
    url: str,
    payload: dict[str, object],
    headers: dict[str, str],
    timeout: float = 60.0,
    max_500_attempts: int = BACKEND_MAX_HTTP_500_ATTEMPTS,
    retry_delays: tuple[float, ...] = BACKEND_RETRY_BACKOFF_SECONDS,
    client: httpx.Client | None = None,
    on_retry: Callable[[int, int], None] | None = None,
) -> httpx.Response:
    """POST to /api/optimize, retrying up to max_500_attempts total on 500/502/503/504 or transient DNS/network errors."""
    attempts = max(1, int(max_500_attempts))
    last_resp: httpx.Response | None = None
    last_exc: httpx.HTTPError | None = None
    for attempt in range(attempts):
        try:
            if client is not None:
                resp = client.post(url, json=payload, headers=headers, timeout=timeout)
            else:
                resp = httpx.post(url, json=payload, headers=headers, timeout=timeout)
        except (
            httpx.ConnectError,
            httpx.ConnectTimeout,
            httpx.ReadTimeout,
            httpx.RemoteProtocolError,
        ) as exc:
            last_exc = exc
            if attempt == attempts - 1:
                raise
            if on_retry is not None:
                on_retry(attempt + 2, attempts)
            delay = retry_delays[min(attempt, len(retry_delays) - 1)] if retry_delays else 0.0
            if delay > 0:
                time.sleep(delay)
            continue

        last_resp = resp
        if not _is_retryable_backend_response(resp) or attempt == attempts - 1:
            return resp
        if on_retry is not None:
            on_retry(attempt + 2, attempts)
        delay = retry_delays[min(attempt, len(retry_delays) - 1)] if retry_delays else 0.0
        if delay > 0:
            time.sleep(delay)
    if last_exc is not None:
        raise last_exc
    assert last_resp is not None
    return last_resp


def wake_backend_if_needed(
    backend_url: str,
    cooldown_seconds: int = BACKEND_WAKE_COOLDOWN_SECONDS,
    state_path: Path = BACKEND_STATE_PATH,
    now_ts: float | None = None,
    client: httpx.Client | None = None,
    origin_city: str = DEFAULT_ORIGIN_CITY,
    destination_city: str = DEFAULT_DESTINATION_CITY,
    travel_date: date | None = None,
    app_token: str = "",
    max_500_attempts: int = BACKEND_MAX_HTTP_500_ATTEMPTS,
    retry_delays: tuple[float, ...] = BACKEND_RETRY_BACKOFF_SECONDS,
    use_mock: bool = False,
) -> bool:
    """Silently warm backend via default origin -> destination POST if last call >= 15 mins ago.

    Retries up to 2 more times (3 total attempts) if HTTP 500 is returned. Never displays results.
    """
    base = backend_url.strip().rstrip("/")
    if not base:
        return False
    now = time.time() if now_ts is None else now_ts
    if not should_wake_backend(now_ts=now, cooldown_seconds=cooldown_seconds, state_path=state_path):
        return False

    url = f"{base}/api/optimize"
    headers: dict[str, str] = {"Content-Type": "application/json"}
    if app_token.strip():
        headers["X-App-Token"] = app_token.strip()
    t_date = travel_date or (date.today() + timedelta(days=10))
    payload: dict[str, object] = {
        "origin_city": origin_city,
        "destination_city": destination_city,
        "travel_date": t_date.isoformat(),
        "origin_radius_km": float(DEFAULT_ORIGIN_RADIUS_KM),
        "dest_radius_km": float(DEFAULT_DEST_RADIUS_KM),
        "preference": "balanced",
        "mode_filter": "rail",
        "max_budget_inr": None,
        "preferred_classes": ["SL", "3A"],
        "max_classes_per_train": 2,
        "strict_classes": False,
        "max_rail_pairs": MAX_RAIL_PAIRS,
        "max_trains_total": MAX_TRAINS_TOTAL,
        "use_mock": use_mock,
    }
    try:
        resp = _post_optimize_with_500_retry(
            url=url,
            payload=payload,
            headers=headers,
            timeout=60.0,
            max_500_attempts=max_500_attempts,
            retry_delays=retry_delays,
            client=client,
        )
        if resp.status_code < 500:
            record_backend_call_ts(ts=now, state_path=state_path)
            return True
    except httpx.HTTPError:
        return False
    return False


def fetch_routes_from_backend(
    backend_url: str,
    origin_city: str,
    destination_city: str,
    travel_date: date,
    origin_radius_km: float,
    dest_radius_km: float,
    preference: PreferenceMode,
    mode_filter: TransportMode | None,
    max_budget_inr: float | None,
    preferred_classes: tuple[str, ...] | None,
    max_classes_per_train: int | None,
    strict_classes: bool,
    max_rail_pairs: int = MAX_RAIL_PAIRS,
    max_trains_total: int = MAX_TRAINS_TOTAL,
    use_mock: bool = False,
    app_token: str = "",
    origin_station_code: str | None = None,
    destination_station_code: str | None = None,
    captcha_id: str | None = None,
    captcha_answer: str | None = None,
    captcha_token: str | None = None,
    client: httpx.Client | None = None,
    max_500_attempts: int = BACKEND_MAX_HTTP_500_ATTEMPTS,
    retry_delays: tuple[float, ...] = BACKEND_RETRY_BACKOFF_SECONDS,
    state_path: Path = BACKEND_STATE_PATH,
    on_retry: Callable[[int, int], None] | None = None,
) -> OptimizationResult:
    """Call POST {backend_url}/api/optimize (retrying up to 3 total attempts on HTTP 500)."""
    url = f"{backend_url.rstrip('/')}/api/optimize"
    headers: dict[str, str] = {"Content-Type": "application/json"}
    if app_token.strip():
        headers["X-App-Token"] = app_token.strip()
    if captcha_token and captcha_token.strip():
        headers["X-Captcha-Token"] = captcha_token.strip()
    payload: dict[str, object] = {
        "origin_city": origin_city,
        "destination_city": destination_city,
        "origin_station_code": origin_station_code,
        "destination_station_code": destination_station_code,
        "travel_date": travel_date.isoformat(),
        "origin_radius_km": origin_radius_km,
        "dest_radius_km": dest_radius_km,
        "preference": preference,
        "mode_filter": mode_filter,
        "max_budget_inr": max_budget_inr,
        "preferred_classes": list(preferred_classes) if preferred_classes else None,
        "max_classes_per_train": max_classes_per_train,
        "strict_classes": strict_classes,
        "max_rail_pairs": max_rail_pairs,
        "max_trains_total": max_trains_total,
        "use_mock": use_mock,
        "captcha_id": captcha_id,
        "captcha_answer": captcha_answer,
    }
    try:
        resp = _post_optimize_with_500_retry(
            url=url,
            payload=payload,
            headers=headers,
            timeout=60.0,
            max_500_attempts=max_500_attempts,
            retry_delays=retry_delays,
            client=client,
            on_retry=on_retry,
        )
    except httpx.HTTPError as exc:
        raise RuntimeError(f"Could not reach backend server: {exc}") from exc

    if resp.status_code < 500:
        record_backend_call_ts(state_path=state_path)

    if resp.status_code >= 400:
        detail = ""
        try:
            detail = str(resp.json().get("detail") or "")
        except Exception:
            detail = resp.text[:200]
        raise RuntimeError(f"Backend error (HTTP {resp.status_code}): {detail or resp.reason_phrase}")

    return OptimizationResult.model_validate(resp.json())


def format_duration(minutes: int) -> str:
    """Format duration in minutes as 'Xh Ym'."""
    hours, rem = divmod(minutes, 60)
    if hours == 0:
        return f"{rem}m"
    return f"{hours}h {rem:02d}m"


def status_tag_for(status: AvailabilityStatus) -> str:
    """Map availability status to a row color tag."""
    kind = status.status_type
    if kind in {"AVL", "CNF"}:
        return "avl"
    if kind == "REGRET":
        return "regret"
    if kind == "RAC":
        return "warn"
    if kind in {"GNWL", "WL"} and status.waitlist_number <= 15:
        return "warn"
    if kind == "RLWL" and status.waitlist_number <= 8:
        return "warn"
    return "danger"


def format_route_row(route: RouteOption) -> tuple[str, ...]:
    """Format a RouteOption into display cells for the GUI table."""
    leg = route.transit_leg
    leg2 = route.connecting_leg
    fm = route.first_mile_leg
    lm = route.last_mile_leg
    local_cost = fm.cost_inr + lm.cost_inr
    if route.transfer_hub is not None and leg2 is not None:
        corridor = f"{route.origin_hub.code} → {route.transfer_hub.code} → {route.dest_hub.code}"
        mode_label = "Rail (2-leg)"
        service = f"{leg.service_id} → {leg2.service_id} (via {route.transfer_hub.code})"
        cls_label = f"{leg.cabin_or_class}+{leg2.cabin_or_class}"
        timing = f"{leg.departure_time} → {leg2.arrival_time}"
        main_cost = leg.cost_inr + leg2.cost_inr
        main_dur = leg.duration_minutes + route.transfer_buffer_minutes + leg2.duration_minutes
        avail_label = f"{leg.availability.raw_label} / {leg2.availability.raw_label}"
    else:
        corridor = f"{route.origin_hub.code} → {route.dest_hub.code}"
        mode_label = "Train" if leg.mode == "rail" else "Flight"
        service = f"{leg.service_id} · {leg.service_name}"
        cls_label = leg.cabin_or_class
        timing = f"{leg.departure_time} → {leg.arrival_time}"
        main_cost = leg.cost_inr
        main_dur = leg.duration_minutes
        avail_label = leg.availability.raw_label

    return (
        f"#{route.rank}",
        corridor,
        mode_label,
        service,
        cls_label,
        timing,
        f"₹{local_cost:,.0f} ({fm.cost_inr:,.0f}+{lm.cost_inr:,.0f})",
        f"₹{main_cost:,.0f} ({format_duration(main_dur)})",
        avail_label,
        f"₹{route.total_cost_inr:,.0f}",
        format_duration(route.total_duration_minutes),
        f"{route.score:.3f}",
    )


def format_route_breakdown(route: RouteOption) -> str:
    """Build a human-friendly leg-by-leg summary string for the selected route."""
    fm = route.first_mile_leg
    leg = route.transit_leg
    leg2 = route.connecting_leg
    lm = route.last_mile_leg
    if route.transfer_hub is not None and leg2 is not None:
        mid = route.transfer_hub
        return (
            f"Selected #{route.rank}: {route.origin_hub.name} ({route.origin_hub.code}) → "
            f"{mid.name} ({mid.code}) → {route.dest_hub.name} ({route.dest_hub.code})\n"
            f"1) First-Mile ({fm.label}): {fm.road_distance_km:.1f} km · ₹{fm.cost_inr:,.0f}   |   "
            f"2) Train 1: {leg.service_id} ({leg.cabin_or_class}, {leg.availability.raw_label}) "
            f"{leg.departure_time}→{leg.arrival_time} · ₹{leg.cost_inr:,.0f}   |   "
            f"3) Hub Wait ({mid.code}): {format_duration(route.transfer_buffer_minutes)}   |   "
            f"4) Train 2: {leg2.service_id} ({leg2.cabin_or_class}, {leg2.availability.raw_label}) "
            f"{leg2.departure_time}→{leg2.arrival_time} · ₹{leg2.cost_inr:,.0f}   |   "
            f"5) Last-Mile ({lm.label}): {lm.road_distance_km:.1f} km · ₹{lm.cost_inr:,.0f}"
        )
    return (
        f"Selected #{route.rank}: {route.origin_hub.name} ({route.origin_hub.code}) → "
        f"{route.dest_hub.name} ({route.dest_hub.code})\n"
        f"1) First-Mile ({fm.label}): {fm.road_distance_km:.1f} km · "
        f"~{format_duration(fm.duration_minutes)} · ₹{fm.cost_inr:,.0f}   |   "
        f"2) Main {leg.mode.title()}: {leg.service_id} ({leg.cabin_or_class}, "
        f"{leg.availability.raw_label}) · {format_duration(leg.duration_minutes)} "
        f"(+{route.buffer_minutes}m boarding buffer) · ₹{leg.cost_inr:,.0f}   |   "
        f"3) Last-Mile ({lm.label}): {lm.road_distance_km:.1f} km · "
        f"~{format_duration(lm.duration_minutes)} · ₹{lm.cost_inr:,.0f}"
    )


def _enable_windows_hidpi() -> None:
    """Improve font and widget sharpness on Windows 10/11 HiDPI screens."""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass


def parse_class_choice(
    choice: str,
) -> tuple[tuple[str, ...] | None, int | None, bool]:
    """Map GUI class selector value to (preferred_classes, max_classes_per_train, strict_classes)."""
    val = choice.strip()
    if val in {"Auto (1/train)", "Auto (Best 1)"}:
        return (None, 1, False)
    if val == "SL+3AC":
        return (("3A", "SL"), 2, False)
    if val == "Top 2 (Pref)":
        return (None, 2, False)
    if val == "SL+3AC+2AC":
        return (("3A", "SL", "2A"), 3, False)
    if val == "Top 3 (Pref)":
        return (None, 3, False)
    if val:
        return ((val.upper(),), 1, True)
    return (None, None, False)


DEFAULT_TRANSPORT_MODE = "rail"


def filter_cities(cities: list[str], query: str) -> list[str]:
    """Filter city names case-insensitively, ranking prefix matches before substring matches."""
    q = query.strip().lower()
    if not q:
        return list(cities)
    starts = [c for c in cities if c.lower().startswith(q)]
    contains = [c for c in cities if q in c.lower() and not c.lower().startswith(q)]
    return starts + contains


def _hex_to_rgb(color: str) -> tuple[int, int, int]:
    c = color.strip().lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


def _blend_hex(c1: str, c2: str, t: float) -> str:
    """Linearly blend two hex colors with t in [0, 1] (0 -> c1, 1 -> c2)."""
    t = max(0.0, min(1.0, t))
    r1, g1, b1 = _hex_to_rgb(c1)
    r2, g2, b2 = _hex_to_rgb(c2)
    r = int(round(r1 + (r2 - r1) * t))
    g = int(round(g1 + (g2 - g1) * t))
    b = int(round(b1 + (b2 - b1) * t))
    return f"#{r:02x}{g:02x}{b:02x}"


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


THEMES: dict[str, dict[str, str]] = {
    "dark": {
        "bg": "#09100f",
        "surface": "#101917",
        "surface_alt": "#162320",
        "border": "#213430",
        "fg": "#eef6f3",
        "muted": "#8da69e",
        "price_fg": "#2dd4bf",
        "hover_bg": "#1b2b27",
        "input_bg": "#0c1514",
        "input_fg": "#eef6f3",
        "button_bg": "#162320",
        "button_active": "#213430",
        "accent": "#14b8a6",
        "accent_active": "#0d9488",
        "accent_glow": "#2dd4bf",
        "accent_fg": "#04211e",
        "select_bg": "#0d9488",
        "select_fg": "#ffffff",
        "avl_bg": "#0b3129",
        "avl_fg": "#6ee7b7",
        "warn_bg": "#3b2408",
        "warn_fg": "#fcd34d",
        "danger_bg": "#3c1414",
        "danger_fg": "#fca5a5",
        "regret_bg": "#7f1d1d",
        "regret_fg": "#ffffff",
        "today_bg": "#0d3d33",
        # 3D Travel Map palette (Obsidian Atlas + Luminous Teal)
        "scene_bg": "#0a1d27",
        "scene_shallow": "#112f3d",
        "scene_halo": "#0f2a36",
        "map_shadow": "#050f14",
        "map_side": "#0d2a22",
        "map_side_light": "#164438",
        "map_top": "#16332c",
        "map_edge": "#2dd4bf",
        "map_outline": "#5eead4",
        "river_color": "#38bdf8",
        "island_fill": "#1c4036",
        "rail_color": "#2dd4bf",
        "flight_color": "#60a5fa",
        "bus_color": "#fbbf24",
        "origin_color": "#34d399",
        "dest_color": "#fb7185",
        "transfer_color": "#c084fc",
        "hub_color": "#5eead4",
        "town_lbl": "#d9eee7",
        "hud_bg": "#101917",
        "hud_border": "#213430",
        "card_shadow": "#050a09",
        "specular": "#21403a",
        "casing_color": "#09100f",
        "prio_bg": "#14b8a6",
        "prio_fg": "#04211e",
    },
    "light": {
        "bg": "#f4f6f3",
        "surface": "#ffffff",
        "surface_alt": "#eaf0eb",
        "border": "#d8e1da",
        "fg": "#0f2019",
        "muted": "#566b61",
        "price_fg": "#0f766e",
        "hover_bg": "#f0f5f1",
        "input_bg": "#f7faf8",
        "input_fg": "#0f2019",
        "button_bg": "#eaf0eb",
        "button_active": "#d8e4dc",
        "accent": "#0f766e",
        "accent_active": "#0d5f59",
        "accent_glow": "#14b8a6",
        "accent_fg": "#ffffff",
        "select_bg": "#0f766e",
        "select_fg": "#ffffff",
        "avl_bg": "#dcfce7",
        "avl_fg": "#166534",
        "warn_bg": "#fef3c7",
        "warn_fg": "#92400e",
        "danger_bg": "#fee2e2",
        "danger_fg": "#991b1b",
        "regret_bg": "#b91c1c",
        "regret_fg": "#ffffff",
        "today_bg": "#ccfbf1",
        # 3D Travel Map palette (Transit Atlas Paper + Cerulean Water)
        "scene_bg": "#c9e2f2",
        "scene_shallow": "#e8f3fa",
        "scene_halo": "#d7eaf7",
        "map_shadow": "#90b5cc",
        "map_side": "#3e705c",
        "map_side_light": "#619b82",
        "map_top": "#edf5ef",
        "map_edge": "#4c8a72",
        "map_outline": "#ffffff",
        "river_color": "#58a8dd",
        "island_fill": "#dce9e0",
        "rail_color": "#0d9488",
        "flight_color": "#2563eb",
        "bus_color": "#d97706",
        "origin_color": "#16a34a",
        "dest_color": "#e11d48",
        "transfer_color": "#7c3aed",
        "hub_color": "#0f766e",
        "town_lbl": "#1e3a2f",
        "hud_bg": "#ffffff",
        "hud_border": "#d8e1da",
        "card_shadow": "#a9c1cf",
        "specular": "#ffffff",
        "casing_color": "#ffffff",
        "prio_bg": "#0f766e",
        "prio_fg": "#ffffff",
    },
}


# Accurate Survey of India boundary (267 simplified vertices from datameet/maps india-soi.geojson)
INDIA_OUTLINE: list[tuple[float, float]] = [
    (19.08, 84.769), (18.358, 83.993), (18.301, 84.118), (17.03, 82.306), (16.555, 82.313),
    (16.303, 81.709), (16.36, 81.313), (15.763, 81.007), (15.857, 80.498), (15.557, 80.135),
    (14.141, 80.13), (13.293, 80.346), (11.744, 79.767), (10.287, 79.879), (10.264, 79.299),
    (9.479, 78.895), (9.281, 79.188), (9.048, 78.213), (8.371, 78.067), (8.078, 77.553),
    (8.126, 77.31), (8.898, 76.55), (11.168, 75.823), (12.831, 74.828), (13.639, 74.76),
    (14.52, 74.309), (14.625, 74.43), (14.797, 74.095), (14.875, 74.25), (15.084, 73.914),
    (15.411, 73.784), (15.436, 73.936), (16.057, 73.459), (19.851, 72.643), (20.571, 72.886),
    (21.276, 72.587), (21.55, 72.742), (21.583, 72.608), (21.668, 72.835), (21.664, 72.538),
    (21.954, 72.637), (21.981, 72.505), (22.208, 72.592), (22.278, 72.916), (22.197, 72.486),
    (22.376, 72.362), (21.932, 72.278), (22.109, 72.3), (21.983, 72.147), (21.628, 72.306),
    (21.197, 72.114), (20.691, 70.822), (21.105, 70.1), (22.308, 68.936), (22.48, 69.067),
    (22.258, 69.233), (22.552, 70.163), (23.075, 70.493), (22.778, 69.446), (23.155, 68.653),
    (23.548, 68.484), (23.875, 68.761), (23.759, 68.525), (24.313, 68.806), (24.17, 70.016),
    (24.422, 70.574), (24.217, 70.711), (24.399, 71.115), (25.706, 70.658), (25.709, 70.276),
    (25.935, 70.099), (26.551, 70.173), (26.753, 69.506), (27.173, 69.584), (28.012, 70.374),
    (27.708, 70.883), (27.963, 71.899), (28.769, 72.389), (29.03, 72.947), (29.941, 73.4),
    (30.187, 73.967), (30.489, 73.935), (31.073, 74.695), (31.14, 74.517), (31.887, 74.613),
    (32.235, 75.378), (32.474, 75.106), (32.482, 74.685), (32.835, 74.701), (32.759, 74.371),
    (33.09, 73.628), (34.377, 73.391), (35.11, 74.135), (35.226, 73.716), (35.526, 73.785),
    (35.63, 73.273), (35.878, 73.1), (35.917, 72.534), (36.262, 72.595), (36.7, 73.085),
    (36.699, 73.884), (36.912, 73.69), (36.806, 74.056), (37.078, 74.694), (36.906, 74.922),
    (37.055, 75.333), (36.573, 75.769), (36.184, 76.644), (35.845, 76.812), (35.718, 77.358),
    (35.477, 77.382), (35.456, 77.983), (35.607, 77.952), (35.995, 79.378), (35.607, 80.292),
    (34.715, 80.069), (34.474, 79.509), (34.017, 79.427), (33.976, 78.906), (33.617, 79.107),
    (33.632, 78.917), (33.381, 78.954), (33.26, 79.453), (33.012, 79.332), (32.738, 79.627),
    (32.338, 78.985), (32.697, 78.769), (32.58, 78.46), (32.242, 78.456), (31.995, 78.788),
    (31.514, 78.722), (31.266, 78.895), (31.434, 79.145), (31.032, 79.428), (30.975, 79.867),
    (30.759, 80.239), (30.573, 80.23), (30.247, 81.034), (29.749, 80.374), (28.829, 80.07),
    (28.358, 81.215), (27.858, 81.891), (27.728, 82.714), (27.501, 82.742), (27.329, 83.312),
    (27.478, 83.402), (27.345, 83.867), (27.519, 84.154), (27.337, 84.626), (27.047, 84.646),
    (26.758, 85.213), (26.872, 85.637), (26.568, 85.852), (26.617, 86.346), (26.424, 86.735),
    (26.586, 87.072), (26.348, 87.341), (26.486, 87.891), (26.353, 88.02), (26.729, 88.189),
    (27.112, 87.991), (27.962, 88.143), (28.131, 88.63), (28.011, 88.841), (27.565, 88.775),
    (27.326, 88.929), (27.143, 88.758), (26.808, 89.137), (26.847, 92.059), (27.287, 92.125),
    (27.479, 92.023), (27.484, 91.652), (27.855, 91.549), (27.715, 91.924), (27.82, 92.565),
    (28.125, 92.692), (28.333, 93.224), (28.64, 93.342), (28.671, 93.931), (29.348, 94.634),
    (29.034, 95.452), (29.46, 96.092), (29.253, 96.397), (29.074, 96.119), (28.902, 96.17),
    (29.075, 96.529), (28.774, 96.619), (28.408, 96.266), (28.46, 96.666), (28.192, 97.401),
    (27.887, 97.389), (27.612, 96.897), (27.092, 97.145), (27.372, 96.712), (27.277, 96.234),
    (26.613, 95.154), (26.073, 95.184), (25.395, 94.643), (24.935, 94.717), (23.847, 94.159),
    (24.109, 93.345), (23.135, 93.391), (23.044, 93.131), (22.258, 93.206), (21.944, 92.908),
    (22.151, 92.716), (21.979, 92.61), (23.715, 92.282), (23.728, 91.956), (23.096, 91.835),
    (22.944, 91.622), (23.282, 91.416), (23.075, 91.371), (23.601, 91.163), (24.105, 91.382),
    (24.137, 91.907), (24.339, 91.928), (24.422, 92.172), (24.904, 92.244), (24.868, 92.498),
    (25.032, 92.438), (25.295, 89.838), (25.942, 89.887), (26.222, 89.696), (25.968, 89.581),
    (26.011, 89.358), (26.4, 89.091), (26.405, 88.915), (26.241, 89.05), (26.265, 88.676),
    (26.625, 88.403), (26.357, 88.528), (26.147, 88.183), (25.796, 88.114), (25.267, 89.013),
    (25.209, 88.444), (24.944, 88.398), (24.93, 88.142), (24.664, 88.014), (24.275, 88.74),
    (23.644, 88.565), (23.497, 88.802), (23.255, 88.724), (23.215, 88.998), (23.008, 88.85),
    (22.61, 88.957), (22.433, 88.853), (22.549, 88.672), (22.225, 88.954), (22.213, 88.639),
    (22.339, 88.666), (21.913, 88.607), (21.97, 88.376), (21.73, 88.266), (22.167, 88.203),
    (22.441, 87.883), (22.099, 88.189), (22.1, 87.959), (21.701, 87.815), (21.358, 86.951),
    (20.793, 86.974), (20.745, 86.794), (20.715, 87.057), (20.479, 86.726), (20.326, 86.784),
    (19.952, 86.375), (19.575, 85.337),
]

SRI_LANKA_OUTLINE: list[tuple[float, float]] = [
    (9.68, 80.05), (8.85, 81.10), (7.60, 81.82), (6.12, 81.18),
    (5.98, 80.22), (7.02, 79.84), (8.62, 79.82),
]

ANDAMAN_POLYS: list[list[tuple[float, float]]] = [
    [(12.916, 92.899), (12.497, 92.968), (12.406, 92.915), (12.437, 92.808), (12.32, 92.895), (12.3, 92.72), (12.609, 92.685), (12.675, 92.789), (12.827, 92.724)],
    [(13.571, 93.03), (13.336, 93.09), (13.344, 92.95), (13.272, 93.066), (13.083, 93.035), (13.013, 92.972), (13.08, 92.904), (12.972, 92.939), (12.877, 92.842), (13.4, 92.842)],
    [(12.24, 92.697), (12.046, 92.783), (11.799, 92.681), (11.919, 92.788), (11.702, 92.755), (11.654, 92.665), (11.665, 92.757), (11.478, 92.712), (11.849, 92.514), (11.947, 92.563), (11.858, 92.606)],
    [(7.241, 93.849), (7.002, 93.948), (6.756, 93.828), (7.126, 93.656)],
    [(10.897, 92.518), (10.576, 92.568), (10.532, 92.386), (10.783, 92.377)],
    [(12.304, 92.826), (12.198, 92.882), (12.064, 92.765), (12.251, 92.743)],
]

ANDAMAN_DOTS: list[tuple[float, float]] = [
    (11.07, 72.73), (10.57, 72.64), (10.10, 73.00), (8.28, 73.05),
]

MAJOR_RIVERS: list[list[tuple[float, float]]] = [
    [(30.8, 79.0), (29.5, 78.1), (27.2, 79.5), (25.4, 81.8), (25.6, 85.1), (25.0, 87.8), (23.8, 88.2), (22.0, 88.2)],
    [(31.0, 78.4), (28.6, 77.2), (27.2, 78.0), (25.4, 81.8)],
    [(22.7, 81.7), (23.1, 79.9), (22.4, 77.0), (21.7, 72.7)],
    [(20.0, 73.7), (19.1, 76.8), (18.7, 79.6), (16.9, 82.2)],
    [(17.9, 73.7), (16.8, 75.9), (16.5, 80.6), (15.9, 81.1)],
    [(12.4, 75.6), (12.2, 76.9), (10.8, 78.7), (11.1, 79.8)],
]

# Built-in fallback coordinates (lat, lon, short code, priority tier 1=major)
CITY_COORDS: dict[str, tuple[float, float, str, int]] = {
    "new delhi": (28.6139, 77.2090, "DEL", 1),
    "delhi": (28.6139, 77.2090, "DEL", 1),
    "mumbai": (19.0760, 72.8777, "BOM", 1),
    "bengaluru": (12.9716, 77.5946, "BLR", 1),
    "bangalore": (12.9716, 77.5946, "BLR", 1),
    "chennai": (13.0827, 80.2707, "MAA", 1),
    "kolkata": (22.5726, 88.3639, "CCU", 1),
    "hyderabad": (17.3850, 78.4867, "HYD", 1),
    "ahmedabad": (23.0225, 72.5714, "AMD", 1),
    "pune": (18.5204, 73.8567, "PNQ", 1),
    "jaipur": (26.9124, 75.7873, "JAI", 1),
    "lucknow": (26.8467, 80.9462, "LKO", 1),
    "kochi": (9.9312, 76.2673, "COK", 1),
    "guwahati": (26.1445, 91.7362, "GAU", 1),
    "bhopal": (23.2599, 77.4126, "BPL", 1),
    "nagpur": (21.1458, 79.0882, "NGP", 1),
    "patna": (25.5941, 85.1376, "PAT", 1),
    "bhubaneswar": (20.2961, 85.8245, "BBI", 1),
    "chandigarh": (30.7333, 76.7794, "IXC", 1),
    "goa": (15.4909, 73.8278, "GOI", 1),
    "panaji": (15.4909, 73.8278, "GOI", 2),
    "varanasi": (25.3176, 82.9739, "VNS", 2),
    "indore": (22.7196, 75.8577, "IDR", 2),
    "surat": (21.1702, 72.8311, "STV", 2),
    "visakhapatnam": (17.6868, 83.2185, "VTZ", 1),
    "thiruvananthapuram": (8.5241, 76.9366, "TRV", 1),
    "trivandrum": (8.5241, 76.9366, "TRV", 1),
    "amritsar": (31.6340, 74.8723, "ATQ", 2),
    "srinagar": (34.0837, 74.7973, "SXR", 1),
    "leh": (34.1526, 77.5771, "IXL", 2),
    "jammu": (32.7266, 74.8570, "IXJ", 2),
    "dehradun": (30.3165, 78.0322, "DED", 2),
    "shimla": (31.1048, 77.1734, "SLV", 3),
    "agra": (27.1767, 78.0081, "AGR", 2),
    "kanpur": (26.4499, 80.3319, "CNB", 2),
    "prayagraj": (25.4358, 81.8463, "PRYJ", 2),
    "allahabad": (25.4358, 81.8463, "PRYJ", 2),
    "gorakhpur": (26.7606, 83.3732, "GKP", 3),
    "ranchi": (23.3441, 85.3096, "IXR", 2),
    "raipur": (21.2514, 81.6296, "RPR", 2),
    "jodhpur": (26.2389, 73.0243, "JDH", 2),
    "udaipur": (24.5854, 73.7125, "UDR", 2),
    "kota": (25.2138, 75.8648, "KOTA", 3),
    "ajmer": (26.4499, 74.6399, "AII", 3),
    "bikaner": (28.0229, 73.3119, "BKN", 3),
    "vadodara": (22.3072, 73.1812, "BDQ", 2),
    "rajkot": (22.3039, 70.8022, "RAJ", 2),
    "gwalior": (26.2183, 78.1828, "GWL", 3),
    "jabalpur": (23.1815, 79.9864, "JLR", 3),
    "jhansi": (25.4484, 78.5685, "VGLJ", 3),
    "nashik": (19.9975, 73.7898, "ISK", 3),
    "aurangabad": (19.8762, 75.3433, "IXU", 3),
    "chhatrapati sambhajinagar": (19.8762, 75.3433, "IXU", 3),
    "vijayawada": (16.5062, 80.6480, "VGA", 2),
    "tirupati": (13.6288, 79.4192, "TIR", 3),
    "coimbatore": (11.0168, 76.9558, "CJB", 2),
    "madurai": (9.9252, 78.1198, "IXM", 2),
    "tiruchirappalli": (10.7905, 78.7047, "TRZ", 3),
    "mysuru": (12.2958, 76.6394, "MYQ", 3),
    "mangaluru": (12.9141, 74.8560, "IXE", 2),
    "hubballi": (15.3647, 75.1240, "HBX", 3),
    "kozhikode": (11.2588, 75.7804, "CCJ", 2),
    "siliguri": (26.7271, 88.3953, "IXB", 2),
    "njp": (26.6836, 88.4426, "NJP", 2),
    "shillong": (25.5788, 91.8933, "SHL", 3),
    "imphal": (24.8170, 93.9368, "IMF", 2),
    "agartala": (23.8315, 91.2868, "IXA", 2),
    "dimapur": (25.9091, 93.7266, "DMU", 3),
    "aizawl": (23.7271, 92.7176, "AJL", 3),
    "gangtok": (27.3314, 88.6138, "GTK", 3),
    "dhanbad": (23.7957, 86.4304, "DHN", 3),
    "jamshedpur": (22.8046, 86.2029, "IXW", 3),
    "puri": (19.8135, 85.8312, "PURI", 3),
    "haridwar": (29.9457, 78.1642, "HW", 3),
    "ludhiana": (30.9010, 75.8573, "LDH", 3),
    "noida": (28.5355, 77.3910, "NOI", 3),
    "gurugram": (28.4595, 77.0266, "GGN", 3),
    "gurgaon": (28.4595, 77.0266, "GGN", 3),
    "faridabad": (28.4089, 77.3178, "FDB", 3),
    "ghaziabad": (28.6692, 77.4538, "GZB", 3),
    "puducherry": (11.9416, 79.8083, "PNY", 3),
    "secunderabad": (17.4399, 78.4983, "SC", 3),
}

# Featured ambient corridors connecting major hubs for a living 3D transit network
AMBIENT_NETWORK: list[tuple[str, str, str]] = [
    ("New Delhi", "Mumbai", "flight"),
    ("New Delhi", "Kolkata", "rail"),
    ("New Delhi", "Bengaluru", "flight"),
    ("Mumbai", "Bengaluru", "rail"),
    ("Mumbai", "Ahmedabad", "rail"),
    ("Chennai", "Bengaluru", "bus"),
    ("Chennai", "Kolkata", "flight"),
    ("Hyderabad", "Chennai", "rail"),
    ("Hyderabad", "Pune", "bus"),
    ("Kolkata", "Guwahati", "rail"),
    ("Nagpur", "Bhopal", "rail"),
    ("Jaipur", "Ahmedabad", "bus"),
    ("Kochi", "Bengaluru", "bus"),
    ("Patna", "Lucknow", "rail"),
    ("Bhubaneswar", "Visakhapatnam", "rail"),
]

# Deterministic ambient star / particle coordinates in 3D space (x, y, z, size_tier)
_AMBIENT_STARS: list[tuple[float, float, float, int]] = [
    (
        math.sin(i * 12.9898) * 32.0,
        2.0 + ((i * 7.31) % 16.0),
        math.cos(i * 78.233) * 30.0,
        1 if i % 4 == 0 else 0,
    )
    for i in range(44)
]


def _gui_font(size: int, bold: bool = False) -> tuple[str, ...]:
    family = "Segoe UI" if sys.platform == "win32" else "Sans"
    return (family, size, "bold") if bold else (family, size)


def _draw_rounded_rect(
    canvas: tk.Canvas,
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    radius: int,
    fill: str,
    border: str,
    tags: str = "",
    border_width: int = 1,
) -> None:
    """Draw a crisp rounded rectangle with true 90-degree corner arcs on a Tkinter Canvas."""
    if x2 <= x1 + 4 or y2 <= y1 + 4:
        return
    r = min(radius, max(2, (min(x2 - x1, y2 - y1)) // 2))
    kw: dict[str, object] = {"tags": tags} if tags else {}
    canvas.create_oval(x1, y1, x1 + 2 * r, y1 + 2 * r, fill=fill, outline="", **kw)
    canvas.create_oval(x2 - 2 * r, y1, x2, y1 + 2 * r, fill=fill, outline="", **kw)
    canvas.create_oval(x1, y2 - 2 * r, x1 + 2 * r, y2, fill=fill, outline="", **kw)
    canvas.create_oval(x2 - 2 * r, y2 - 2 * r, x2, y2, fill=fill, outline="", **kw)
    canvas.create_rectangle(x1 + r, y1, x2 - r, y2, fill=fill, outline="", **kw)
    canvas.create_rectangle(x1, y1 + r, x2, y2 - r, fill=fill, outline="", **kw)
    if border:
        canvas.create_arc(
            x1, y1, x1 + 2 * r, y1 + 2 * r, start=90, extent=90, style=tk.ARC, outline=border, width=border_width, **kw
        )
        canvas.create_arc(
            x2 - 2 * r, y1, x2, y1 + 2 * r, start=0, extent=90, style=tk.ARC, outline=border, width=border_width, **kw
        )
        canvas.create_arc(
            x1, y2 - 2 * r, x1 + 2 * r, y2, start=180, extent=90, style=tk.ARC, outline=border, width=border_width, **kw
        )
        canvas.create_arc(
            x2 - 2 * r, y2 - 2 * r, x2, y2, start=270, extent=90, style=tk.ARC, outline=border, width=border_width, **kw
        )
        canvas.create_line(x1 + r, y1, x2 - r, y1, fill=border, width=border_width, **kw)
        canvas.create_line(x1 + r, y2, x2 - r, y2, fill=border, width=border_width, **kw)
        canvas.create_line(x1, y1 + r, x1, y2 - r, fill=border, width=border_width, **kw)
        canvas.create_line(x2, y1 + r, x2, y2 - r, fill=border, width=border_width, **kw)


def _draw_3d_card(
    canvas: tk.Canvas,
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    radius: int,
    fill: str,
    border: str,
    shadow: str,
    specular: str,
    elevation: int = 4,
    tags: str = "",
) -> None:
    """Draw a layered 3D beveled card with drop shadow and subtle top specular highlight."""
    if elevation > 0:
        _draw_rounded_rect(
            canvas, x1, y1 + elevation, x2, y2 + elevation, radius, shadow, "", tags=tags
        )
    _draw_rounded_rect(canvas, x1, y1, x2, y2, radius, fill, border, tags=tags)
    if specular and (x2 - x1) > radius * 3:
        kw: dict[str, object] = {"tags": tags} if tags else {}
        canvas.create_line(x1 + radius, y1 + 1, x2 - radius, y1 + 1, fill=specular, width=1, **kw)


def format_route_card_data(route: RouteOption) -> dict[str, object]:
    """Build structured corridor, price/time, multi-line trains, and breakdown data for UI display."""
    leg = route.transit_leg
    leg2 = route.connecting_leg
    fm = route.first_mile_leg
    lm = route.last_mile_leg

    price_time = f"₹{route.total_cost_inr:,.0f}  ·  {format_duration(route.total_duration_minutes)}"
    if route.transfer_hub is not None and leg2 is not None:
        mid = route.transfer_hub
        corridor = f"{route.origin_hub.code} → {mid.code} → {route.dest_hub.code}"
        train_lines = [
            (
                f"1) {leg.service_id} · {leg.service_name}  "
                f"({leg.origin_hub_code} {leg.departure_time} → {mid.code} {leg.arrival_time} · "
                f"{format_duration(leg.duration_minutes)})",
                False,
            ),
            (
                f"    {route.origin_hub.name} ({route.origin_hub.code})  →  {mid.name} ({mid.code})",
                True,
            ),
            (
                f"    ↳ Transfer wait at {mid.name} ({mid.code}): {format_duration(route.transfer_buffer_minutes)}",
                True,
            ),
            (
                f"2) {leg2.service_id} · {leg2.service_name}  "
                f"({mid.code} {leg2.departure_time} → {leg2.destination_code} {leg2.arrival_time} · "
                f"{format_duration(leg2.duration_minutes)})",
                False,
            ),
            (
                f"    {mid.name} ({mid.code})  →  {route.dest_hub.name} ({route.dest_hub.code})",
                True,
            ),
        ]
        avail_pills = [
            (f"1) {leg.cabin_or_class} · {leg.availability.raw_label}", status_tag_for(leg.availability)),
            (f"2) {leg2.cabin_or_class} · {leg2.availability.raw_label}", status_tag_for(leg2.availability)),
        ]
        breakdown_lines = [
            f"First-Mile to {route.origin_hub.name} ({fm.hub_code}, {fm.road_distance_km:.1f} km): {format_duration(fm.duration_minutes)} · ₹{fm.cost_inr:,.0f}",
            f"Train 1 ({leg.service_id} {leg.cabin_or_class}): {format_duration(leg.duration_minutes)} (+{route.buffer_minutes}m boarding) · ₹{leg.cost_inr:,.0f}",
            f"Transfer Hub Wait at {mid.name} ({mid.code}): {format_duration(route.transfer_buffer_minutes)} · ₹0",
            f"Train 2 ({leg2.service_id} {leg2.cabin_or_class}): {format_duration(leg2.duration_minutes)} · ₹{leg2.cost_inr:,.0f}",
            f"Last-Mile from {route.dest_hub.name} ({lm.hub_code}, {lm.road_distance_km:.1f} km): {format_duration(lm.duration_minutes)} · ₹{lm.cost_inr:,.0f}",
            f"Total: ₹{route.total_cost_inr:,.0f} · {format_duration(route.total_duration_minutes)} · Score {route.score:.3f}",
        ]
    else:
        corridor = f"{route.origin_hub.code} → {route.dest_hub.code}"
        train_lines = [
            (f"{leg.service_id} · {leg.service_name}", False),
            (
                f"{leg.origin_hub_code} {leg.departure_time}  →  {leg.destination_code} {leg.arrival_time}  "
                f"({format_duration(leg.duration_minutes)})",
                True,
            ),
            (
                f"{route.origin_hub.name} ({route.origin_hub.code})  →  {route.dest_hub.name} ({route.dest_hub.code})",
                True,
            ),
        ]
        avail_pills = [
            (f"{leg.cabin_or_class} · {leg.availability.raw_label}", status_tag_for(leg.availability)),
        ]
        breakdown_lines = [
            f"First-Mile to {route.origin_hub.name} ({fm.hub_code}, {fm.road_distance_km:.1f} km): {format_duration(fm.duration_minutes)} · ₹{fm.cost_inr:,.0f}",
            f"{leg.mode.title()} ({leg.service_id} {leg.cabin_or_class}): {format_duration(leg.duration_minutes)} (+{route.buffer_minutes}m boarding) · ₹{leg.cost_inr:,.0f}",
            f"Last-Mile from {route.dest_hub.name} ({lm.hub_code}, {lm.road_distance_km:.1f} km): {format_duration(lm.duration_minutes)} · ₹{lm.cost_inr:,.0f}",
            f"Total: ₹{route.total_cost_inr:,.0f} · {format_duration(route.total_duration_minutes)} · Score {route.score:.3f}",
        ]

    origin_nearby = (route.origin_hub.distance_from_origin_km or 0.0) > 15.0
    dest_nearby = (route.dest_hub.distance_from_destination_km or 0.0) > 15.0

    return {
        "rank": f"#{route.rank}",
        "corridor": corridor,
        "price_time": price_time,
        "train_lines": train_lines,
        "avail_pills": avail_pills,
        "breakdown_lines": breakdown_lines,
        "is_nearby": origin_nearby or dest_nearby,
    }


class RoundedButton(tk.Canvas):
    """Tactile 3D canvas-drawn rounded pill/CTA button with depth bevel and hover lift."""

    def __init__(
        self,
        parent: tk.Misc,
        text: str = "",
        textvariable: tk.StringVar | None = None,
        command: Callable[[], None] | None = None,
        radius: int = 12,
        padx: int = 16,
        pady: int = 8,
        font: tuple[str, ...] | None = None,
        accent: bool = False,
        palette: dict[str, str] | None = None,
        surface_key: str = "surface",
    ) -> None:
        self._text_var = textvariable
        self._static_text = text
        self._command = command
        self._radius = radius
        self._padx = padx
        self._pady = pady
        self._accent = accent
        self._surface_key = surface_key
        self._hovered = False
        self._pressed = False
        self._font = font or _gui_font(11, bold=accent)
        self._palette = palette or THEMES["dark"]

        super().__init__(
            parent,
            highlightthickness=0,
            bd=0,
            cursor="hand2",
            bg=self._palette[self._surface_key],
        )
        if self._text_var is not None:
            self._text_var.trace_add("write", lambda *_: self._fit_and_draw())

        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<Configure>", lambda _e: self._redraw())
        self._fit_and_draw()

    def _current_text(self) -> str:
        return self._text_var.get() if self._text_var is not None else self._static_text

    def apply_theme(self, palette: dict[str, str]) -> None:
        self._palette = palette
        self._fit_and_draw()

    def _fit_and_draw(self) -> None:
        import tkinter.font as tkfont

        f = tkfont.Font(font=self._font)
        txt = self._current_text()
        w = max(38, f.measure(txt) + self._padx * 2)
        h = max(36, f.metrics("linespace") + self._pady * 2 + 3)
        self.configure(width=w, height=h, bg=self._palette[self._surface_key])
        self._redraw()

    def _redraw(self) -> None:
        self.delete("all")
        p = self._palette
        self.configure(bg=p[self._surface_key])
        w = max(self.winfo_width(), int(self["width"]))
        h = max(self.winfo_height(), int(self["height"]))

        if self._accent:
            fill = _blend_hex(p["accent"], p["accent_glow"], 0.22) if self._hovered else p["accent"]
            if self._pressed:
                fill = p["accent_active"]
            fg = p["accent_fg"]
            border = p["accent_glow"] if self._hovered else _blend_hex(p["accent"], p["accent_glow"], 0.45)
            bevel = _blend_hex(p["accent_active"], "#000000", 0.32)
            spec = _blend_hex(fill, "#ffffff", 0.42)
        else:
            fill = p["button_active"] if (self._hovered or self._pressed) else p["button_bg"]
            fg = p["fg"]
            border = p["accent_glow"] if self._hovered else p["border"]
            bevel = p["card_shadow"]
            spec = _blend_hex(fill, "#ffffff", 0.16)

        depth = 0 if self._pressed else 3
        y1 = 3 if self._pressed else 1
        y2 = h - 2 if self._pressed else h - 4
        if depth > 0:
            _draw_rounded_rect(self, 1, y1 + depth, w - 2, y2 + depth, self._radius, bevel, "")
        _draw_rounded_rect(self, 1, y1, w - 2, y2, self._radius, fill, border)
        if w > self._radius * 3:
            self.create_line(1 + self._radius, y1 + 1, w - 2 - self._radius, y1 + 1, fill=spec)
        self.create_text(w // 2, (y1 + y2) // 2, text=self._current_text(), fill=fg, font=self._font)

    def _on_enter(self, _e: tk.Event[tk.Misc]) -> None:
        self._hovered = True
        self._redraw()

    def _on_leave(self, _e: tk.Event[tk.Misc]) -> None:
        self._hovered = False
        self._pressed = False
        self._redraw()

    def _on_press(self, _e: tk.Event[tk.Misc]) -> None:
        self._pressed = True
        self._redraw()

    def _on_release(self, event: tk.Event[tk.Misc]) -> None:
        was_pressed = self._pressed
        self._pressed = False
        self._redraw()
        if was_pressed and 0 <= event.x <= self.winfo_width() and 0 <= event.y <= self.winfo_height():
            if self._command is not None:
                self._command()


class RoundedInputBox(tk.Canvas):
    """Canvas-drawn rounded container with subtle inset shadow for borderless text entries."""

    def __init__(
        self,
        parent: tk.Misc,
        palette: dict[str, str],
        radius: int = 12,
        padx: int = 12,
        pady: int = 7,
        surface_key: str = "surface",
    ) -> None:
        self._palette = palette
        self._radius = radius
        self._padx = padx
        self._pady = pady
        self._surface_key = surface_key
        self._focused = False

        super().__init__(
            parent,
            highlightthickness=0,
            bd=0,
            bg=palette[surface_key],
            height=40,
        )
        self.inner = tk.Frame(self, bg=palette["input_bg"], bd=0, highlightthickness=0)
        self._win_id = self.create_window(padx, pady, anchor=tk.NW, window=self.inner)
        self.bind("<Configure>", self._on_configure)
        self.inner.bind("<Configure>", self._sync_size)

    def set_focused(self, focused: bool) -> None:
        self._focused = focused
        self._redraw()

    def apply_theme(self, palette: dict[str, str]) -> None:
        self._palette = palette
        self.configure(bg=palette[self._surface_key])
        self.inner.configure(bg=palette["input_bg"])
        self._redraw()

    def _sync_size(self, _e: tk.Event[tk.Misc] | None = None) -> None:
        self.inner.update_idletasks()
        w = max(78, self.inner.winfo_reqwidth() + self._padx * 2)
        h = max(36, self.inner.winfo_reqheight() + self._pady * 2)
        if int(self["width"]) != w or int(self["height"]) != h:
            self.configure(width=w, height=h)
        self._redraw()

    def _on_configure(self, _e: tk.Event[tk.Misc] | None = None) -> None:
        w = max(self.winfo_width(), int(self["width"]))
        h = max(self.winfo_height(), int(self["height"]))
        self.coords(self._win_id, self._padx, self._pady)
        self.itemconfigure(
            self._win_id,
            width=max(20, w - self._padx * 2),
            height=max(20, h - self._pady * 2),
        )
        self._redraw()

    def _redraw(self) -> None:
        self.delete("bg_shape")
        p = self._palette
        w = max(self.winfo_width(), int(self["width"]))
        h = max(self.winfo_height(), int(self["height"]))
        border = p["accent_glow"] if self._focused else p["border"]
        _draw_rounded_rect(
            self, 1, 1, w - 2, h - 2, self._radius, p["input_bg"], border, tags="bg_shape"
        )
        self.tag_lower("bg_shape")


class RoundedDropdown(tk.Canvas):
    """Rounded dropdown selector with floating dark/light menu."""

    def __init__(
        self,
        parent: tk.Misc,
        textvariable: tk.StringVar,
        values: list[str],
        palette: dict[str, str],
        width_chars: int = 10,
        radius: int = 12,
        padx: int = 12,
        pady: int = 8,
        surface_key: str = "surface",
    ) -> None:
        self._var = textvariable
        self._values = values
        self._palette = palette
        self._width_chars = width_chars
        self._radius = radius
        self._padx = padx
        self._pady = pady
        self._surface_key = surface_key
        self._hovered = False
        self._popup: tk.Toplevel | None = None
        self._font = _gui_font(11)

        super().__init__(
            parent,
            highlightthickness=0,
            bd=0,
            cursor="hand2",
            bg=palette[surface_key],
        )
        self._var.trace_add("write", lambda *_: self._redraw())
        self.bind("<Enter>", lambda _e: self._set_hover(True))
        self.bind("<Leave>", lambda _e: self._set_hover(False))
        self.bind("<Button-1>", self._toggle_menu)
        self.bind("<Configure>", lambda _e: self._redraw())
        self._fit_size()

    def apply_theme(self, palette: dict[str, str]) -> None:
        self._palette = palette
        self._fit_size()

    def _fit_size(self) -> None:
        import tkinter.font as tkfont

        f = tkfont.Font(font=self._font)
        sample = max(self._values, key=len) if self._values else ("M" * self._width_chars)
        min_w = f.measure("M" * self._width_chars)
        w = max(min_w, f.measure(f"{sample}  ▾")) + self._padx * 2
        h = max(36, f.metrics("linespace") + self._pady * 2)
        self.configure(width=w, height=h, bg=self._palette[self._surface_key])
        self._redraw()

    def _set_hover(self, state: bool) -> None:
        self._hovered = state
        self._redraw()

    def _redraw(self) -> None:
        self.delete("all")
        p = self._palette
        self.configure(bg=p[self._surface_key])
        w = max(self.winfo_width(), int(self["width"]))
        h = max(self.winfo_height(), int(self["height"]))
        border = p["accent_glow"] if self._hovered else p["border"]
        _draw_rounded_rect(self, 1, 1, w - 2, h - 2, self._radius, p["input_bg"], border)
        self.create_text(
            self._padx,
            h // 2,
            text=self._var.get(),
            fill=p["input_fg"],
            font=self._font,
            anchor=tk.W,
        )
        self.create_text(
            w - self._padx,
            h // 2,
            text="▾",
            fill=p["muted"],
            font=self._font,
            anchor=tk.E,
        )

    def _toggle_menu(self, _e: tk.Event[tk.Misc]) -> None:
        if self._popup is not None and self._popup.winfo_exists():
            self._close_menu()
            return
        p = self._palette
        self._popup = tk.Toplevel(self)
        self._popup.overrideredirect(True)
        self._popup.configure(bg=p["accent_glow"], padx=1, pady=1)
        lb = tk.Listbox(
            self._popup,
            bg=p["surface"],
            fg=p["fg"],
            selectbackground=p["select_bg"],
            selectforeground=p["select_fg"],
            relief=tk.FLAT,
            bd=0,
            highlightthickness=0,
            activestyle="none",
            font=self._font,
            height=min(10, len(self._values)),
        )
        lb.pack(fill=tk.BOTH, expand=True)
        cur = self._var.get()
        for idx, val in enumerate(self._values):
            lb.insert(tk.END, val)
            if val == cur:
                lb.selection_set(idx)
                lb.activate(idx)

        def _choose(_evt: tk.Event[tk.Misc] | None = None) -> None:
            sel = lb.curselection()
            if sel:
                self._var.set(lb.get(sel[0]))
            self._close_menu()

        lb.bind("<ButtonRelease-1>", _choose)
        lb.bind("<Return>", _choose)
        lb.bind("<Escape>", lambda _e: self._close_menu())
        self._popup.bind("<FocusOut>", lambda _e: self.after(120, self._close_menu))

        self.update_idletasks()
        x = self.winfo_rootx()
        y = self.winfo_rooty() - min(lb.winfo_reqheight() + 6, 230)
        if y < 24:
            y = self.winfo_rooty() + self.winfo_height() + 3
        w = max(self.winfo_width(), 120)
        h = lb.winfo_reqheight() + 4
        self._popup.geometry(f"{w}x{h}+{x}+{y}")
        self._popup.lift()
        lb.focus_set()

    def _close_menu(self) -> None:
        if self._popup is not None and self._popup.winfo_exists():
            self._popup.destroy()
        self._popup = None


class CityAutocompleteEntry(RoundedInputBox):
    """Rounded city input with instant floating dropdown suggestions as you type."""

    def __init__(
        self,
        parent: tk.Misc,
        textvariable: tk.StringVar,
        cities: list[str],
        palette: dict[str, str],
        width: int = 16,
    ) -> None:
        super().__init__(parent, palette=palette, radius=12, padx=10, pady=7)
        self._var = textvariable
        self._cities = cities
        self._popup: tk.Toplevel | None = None
        self._listbox: tk.Listbox | None = None
        self._close_job: str | None = None

        font = _gui_font(11)
        self.entry = tk.Entry(
            self.inner,
            textvariable=self._var,
            width=width,
            relief=tk.FLAT,
            bd=0,
            highlightthickness=0,
            bg=palette["input_bg"],
            fg=palette["input_fg"],
            insertbackground=palette["fg"],
            font=font,
        )
        self.entry.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self._arrow = tk.Label(
            self.inner,
            text="▾",
            bg=palette["input_bg"],
            fg=palette["muted"],
            cursor="hand2",
            font=font,
            padx=3,
        )
        self._arrow.pack(side=tk.RIGHT, fill=tk.Y)
        self._sync_size()

        self.entry.bind("<FocusIn>", lambda _e: self.set_focused(True))
        self.entry.bind("<KeyRelease>", self._on_key)
        self.entry.bind("<Down>", self._on_down)
        self.entry.bind("<Up>", self._on_up)
        self.entry.bind("<Return>", self._on_enter)
        self.entry.bind("<Escape>", lambda _e: self.hide_popup())
        self.entry.bind("<FocusOut>", self._schedule_hide)
        self._arrow.bind("<Button-1>", self._toggle_all)

    def apply_theme(self, palette: dict[str, str]) -> None:
        super().apply_theme(palette)
        self.entry.configure(
            bg=palette["input_bg"],
            fg=palette["input_fg"],
            insertbackground=palette["fg"],
        )
        self._arrow.configure(bg=palette["input_bg"], fg=palette["muted"])
        if self._popup is not None and self._listbox is not None:
            self._listbox.configure(
                bg=palette["surface"],
                fg=palette["fg"],
                selectbackground=palette["select_bg"],
                selectforeground=palette["select_fg"],
            )

    def _toggle_all(self, _event: tk.Event[tk.Misc]) -> None:
        if self._popup is not None:
            self.hide_popup()
        else:
            self.entry.focus_set()
            self._show_matches(list(self._cities))

    def _on_key(self, event: tk.Event[tk.Misc]) -> None:
        if event.keysym in {"Up", "Down", "Return", "Escape", "Tab", "Shift_L", "Shift_R"}:
            return
        matches = filter_cities(self._cities, self._var.get())
        if matches:
            self._show_matches(matches)
        else:
            self.hide_popup()

    def _show_matches(self, matches: list[str]) -> None:
        if self._close_job is not None:
            self.after_cancel(self._close_job)
            self._close_job = None

        p = self._palette
        if self._popup is None or not self._popup.winfo_exists():
            self._popup = tk.Toplevel(self)
            self._popup.overrideredirect(True)
            self._popup.configure(bg=p["accent_glow"], padx=1, pady=1)
            font = _gui_font(11)
            self._listbox = tk.Listbox(
                self._popup,
                bg=p["surface"],
                fg=p["fg"],
                selectbackground=p["select_bg"],
                selectforeground=p["select_fg"],
                relief=tk.FLAT,
                bd=0,
                highlightthickness=0,
                activestyle="none",
                font=font,
                height=min(8, max(1, len(matches))),
            )
            self._listbox.pack(fill=tk.BOTH, expand=True)
            self._listbox.bind("<ButtonRelease-1>", lambda _e: self._pick_selected())
            self._listbox.bind("<Return>", lambda _e: self._pick_selected())
            self._listbox.bind("<Escape>", lambda _e: self.hide_popup())

        assert self._listbox is not None
        self._listbox.delete(0, tk.END)
        for city in matches[:30]:
            self._listbox.insert(tk.END, city)
        self._listbox.configure(height=min(8, max(1, len(matches[:30]))))
        if matches:
            self._listbox.selection_clear(0, tk.END)
            self._listbox.selection_set(0)
            self._listbox.activate(0)

        self.update_idletasks()
        x = self.winfo_rootx()
        h = self._listbox.winfo_reqheight() + 4
        y = self.winfo_rooty() - h - 4
        if y < 24:
            y = self.winfo_rooty() + self.winfo_height() + 3
        w = max(self.winfo_width(), 210)
        self._popup.geometry(f"{w}x{h}+{x}+{y}")
        self._popup.lift()

    def _on_down(self, _e: tk.Event[tk.Misc]) -> str:
        if self._popup is None or not self._popup.winfo_exists():
            self._show_matches(filter_cities(self._cities, self._var.get()))
            return "break"
        assert self._listbox is not None
        cur = self._listbox.curselection()
        nxt = 0 if not cur else min(self._listbox.size() - 1, cur[0] + 1)
        self._listbox.selection_clear(0, tk.END)
        self._listbox.selection_set(nxt)
        self._listbox.see(nxt)
        return "break"

    def _on_up(self, _e: tk.Event[tk.Misc]) -> str:
        if self._popup is None or not self._popup.winfo_exists():
            return "break"
        assert self._listbox is not None
        cur = self._listbox.curselection()
        prv = 0 if not cur else max(0, cur[0] - 1)
        self._listbox.selection_clear(0, tk.END)
        self._listbox.selection_set(prv)
        self._listbox.see(prv)
        return "break"

    def _on_enter(self, _e: tk.Event[tk.Misc]) -> str | None:
        if self._popup is not None and self._popup.winfo_exists():
            self._pick_selected()
            return "break"
        return None

    def _pick_selected(self) -> None:
        if self._listbox is None:
            return
        sel = self._listbox.curselection()
        if sel:
            self._var.set(self._listbox.get(sel[0]))
        self.hide_popup()

    def _schedule_hide(self, _e: tk.Event[tk.Misc]) -> None:
        self.set_focused(False)
        if self._close_job is not None:
            self.after_cancel(self._close_job)
        self._close_job = self.after(140, self.hide_popup)

    def hide_popup(self) -> None:
        if self._close_job is not None:
            self.after_cancel(self._close_job)
            self._close_job = None
        if self._popup is not None and self._popup.winfo_exists():
            self._popup.destroy()
        self._popup = None
        self._listbox = None


class IndiaMap3DCanvas(tk.Canvas):
    """Vibrant Google-Maps-style lush green 3D India travel map.

    Features:
    - Accurate Survey of India boundary (267 vertices + Andaman & Nicobar polygons + Sri Lanka)
    - Bright cerulean ocean backdrop with shallow coastal halo and green 3D terrain relief (no grid)
    - Strictly corridor-locked camera focused on the selected From -> To region
    - Clickable multi-modal route lines with casing borders and animated travel markers
    - Prominent '★ Highest Priority' badge directly on the winning route line
    - Floating bottom-right Route Details Card opened when clicking any route line
    """

    def __init__(
        self,
        parent: tk.Misc,
        palette: dict[str, str],
        city_coords: dict[str, tuple[float, float, str, int]],
        on_pick_city: Callable[[str, str], None] | None = None,
        on_mode_change: Callable[[str], None] | None = None,
        on_open_results: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent, bg=palette["scene_bg"], highlightthickness=0, bd=0)
        self._palette = palette
        self._city_coords = city_coords
        self._on_pick_city = on_pick_city
        self._on_mode_change = on_mode_change
        self._on_open_results = on_open_results

        # Geographic projection constants
        self._lat0 = 22.0
        self._lon0 = 81.5
        self._cos_lat0 = math.cos(math.radians(self._lat0))
        self._world_scale = 1.0

        # Domain state
        self._origin_name = DEFAULT_ORIGIN_CITY
        self._dest_name = DEFAULT_DESTINATION_CITY
        self._active_mode = "rail"
        self._priority = "balanced"
        self._origin_radius_km = float(DEFAULT_ORIGIN_RADIUS_KM)
        self._dest_radius_km = float(DEFAULT_DEST_RADIUS_KM)
        self._status_line = "Ready — click 'Find Trains' to search"
        self._result_summary = ""
        self._active_result_route: RouteOption | None = None
        self._result_routes: list[RouteOption] = []
        self._has_search_results = False
        self._corridor_routes: list[dict[str, object]] = []
        self._selected_route_id: str | None = None
        self._hovered_route_id: str | None = None

        # Corridor-locked 3D camera state
        self._focus_x = 0.0
        self._focus_z = 0.0
        self._target_focus_x = 0.0
        self._target_focus_z = 0.0
        self._yaw = -0.14
        self._target_yaw = -0.14
        self._pitch = 0.88
        self._target_pitch = 0.88
        self._zoom = 2.0
        self._target_zoom = 2.0
        self._min_zoom = 1.8
        self._max_zoom = 4.2
        self._dragging = False
        self._drag_moved = False
        self._last_x = 0
        self._last_y = 0

        # Hitboxes
        self._route_paths: list[dict[str, object]] = []
        self._ui_hitboxes: list[tuple[int, int, int, int, str]] = []
        self._hovered_ui: str | None = None

        # Animation loop
        self._phase = 0.0
        self._active = True
        self._anim_job: str | None = None

        # Precompute accurate Survey of India geometry in local 3D world coords
        self._india_pts = [self._latlon_to_xz(lat, lon) for lat, lon in INDIA_OUTLINE]
        self._sri_lanka_pts = [self._latlon_to_xz(lat, lon) for lat, lon in SRI_LANKA_OUTLINE]
        self._andaman_polys = [
            [self._latlon_to_xz(lat, lon) for lat, lon in poly] for poly in ANDAMAN_POLYS
        ]
        self._lakshadweep_pts = [self._latlon_to_xz(lat, lon) for lat, lon in ANDAMAN_DOTS]
        self._river_lines = [
            [self._latlon_to_xz(lat, lon) for lat, lon in rv] for rv in MAJOR_RIVERS
        ]
        self._hubs = self._build_hub_list()

        # Subtle lush green relief patches (lat, lon, r_lat, r_lon, dark_shift)
        self._green_zones = [
            (13.5, 75.5, 5.6, 2.0, 0.28),   # Western Ghats deep green
            (26.0, 93.0, 3.6, 4.4, 0.26),   # Northeast hills
            (32.8, 76.5, 4.0, 4.2, 0.22),   # Himalayan green belt
            (19.5, 83.2, 3.0, 2.4, 0.20),   # Eastern Ghats
            (21.2, 78.2, 4.8, 5.4, -0.14),  # Central sunlit meadow
            (26.2, 80.5, 3.0, 6.8, -0.16),  # Gangetic plains lighter green
        ]

        self._rebuild_corridor_routes()
        self._fit_camera_to_corridor(instant=True)

        # Bind events
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<B1-Motion>", self._on_drag)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<Motion>", self._on_motion)
        self.bind("<Leave>", self._on_leave)
        self.bind("<Double-Button-1>", lambda _e: self._fit_camera_to_corridor(instant=False))
        self.bind("<MouseWheel>", self._on_wheel)
        self.bind("<Button-4>", lambda _e: self._step_zoom(1.14))
        self.bind("<Button-5>", lambda _e: self._step_zoom(1 / 1.14))
        self.bind("<Configure>", lambda _e: self._render())
        self.bind("<Destroy>", self._on_destroy)

        self._schedule_tick()

    def _build_hub_list(self) -> list[tuple[str, float, float, str, int]]:
        seen_codes: set[str] = set()
        preferred = [
            "New Delhi", "Mumbai", "Bengaluru", "Chennai", "Kolkata", "Hyderabad",
            "Ahmedabad", "Pune", "Jaipur", "Lucknow", "Kochi", "Guwahati",
            "Bhopal", "Nagpur", "Patna", "Bhubaneswar", "Chandigarh", "Goa",
            "Varanasi", "Indore", "Surat", "Vadodara", "Udaipur", "Kota",
            "Nashik", "Agra", "Kanpur", "Visakhapatnam", "Vijayawada",
            "Thiruvananthapuram", "Amritsar", "Srinagar", "Ranchi", "Raipur",
            "Jodhpur", "Coimbatore", "Madurai",
        ]
        hubs: list[tuple[str, float, float, str, int]] = []
        for name in preferred:
            rec = self._city_coords.get(name.lower())
            if rec and rec[2] not in seen_codes:
                seen_codes.add(rec[2])
                hubs.append((name, rec[0], rec[1], rec[2], rec[3]))
        return hubs

    def _latlon_to_xz(self, lat: float, lon: float) -> tuple[float, float]:
        x = (lon - self._lon0) * self._cos_lat0 * self._world_scale
        z = -(lat - self._lat0) * self._world_scale
        return x, z

    def _resolve_city(self, name: str) -> tuple[str, float, float, str]:
        q = name.strip().lower()
        if q in self._city_coords:
            lat, lon, code, _ = self._city_coords[q]
            return name.strip(), lat, lon, code
        for key, (lat, lon, code, _) in self._city_coords.items():
            if q and (key.startswith(q) or q.startswith(key)):
                return name.strip(), lat, lon, code
        return name.strip() or "New Delhi", 28.6139, 77.2090, name.strip()[:3].upper() or "DEL"

    def _measure_px(self, text: str, font_spec: tuple[str, ...]) -> int:
        import tkinter.font as tkfont

        return tkfont.Font(font=font_spec).measure(text)

    def _project(
        self, x: float, y: float, z: float, cx: float, cy: float, fov: float
    ) -> tuple[float, float, float]:
        lx = x - self._focus_x
        lz = z - self._focus_z
        cyaw, syaw = math.cos(self._yaw), math.sin(self._yaw)
        cp, sp = math.cos(self._pitch), math.sin(self._pitch)
        rx = lx * cyaw - lz * syaw
        rz = lx * syaw + lz * cyaw
        ry = y * cp - rz * sp
        rz2 = y * sp + rz * cp
        cam_dist = 36.0 / max(0.8, self._zoom)
        denom = max(2.5, cam_dist + rz2)
        factor = fov / denom
        return cx + rx * factor, cy - ry * factor, rz2

    def _fit_camera_to_corridor(self, instant: bool = False) -> None:
        _, olat, olon, _ = self._resolve_city(self._origin_name)
        _, dlat, dlon, _ = self._resolve_city(self._dest_name)
        ox, oz = self._latlon_to_xz(olat, olon)
        dx, dz = self._latlon_to_xz(dlat, dlon)
        mid_x = (ox + dx) * 0.5
        mid_z = (oz + dz) * 0.5
        span = max(3.6, math.hypot(ox - dx, oz - dz))

        # Zoom comfortably inside the From -> To corridor while allowing wider zoom-out/zoom-in
        ideal_zoom = max(1.35, min(4.2, 20.5 / (span * 1.55)))
        self._target_focus_x = mid_x
        self._target_focus_z = mid_z
        self._min_zoom = max(0.65, ideal_zoom * 0.50)
        self._max_zoom = max(4.5, ideal_zoom * 2.8)
        self._target_zoom = ideal_zoom
        ang = math.atan2(dz - oz, dx - ox)
        self._target_yaw = max(-0.38, min(0.38, -ang * 0.14))
        if instant:
            self._focus_x = self._target_focus_x
            self._focus_z = self._target_focus_z
            self._zoom = self._target_zoom
            self._yaw = self._target_yaw

    def _rebuild_corridor_routes(self) -> None:
        # Never show fabricated fares/trains/planes before the user runs a search.
        if not self._has_search_results or not self._result_routes:
            self._corridor_routes = []
            return

        _, olat, olon, _ = self._resolve_city(self._origin_name)
        _, dlat, dlon, _ = self._resolve_city(self._dest_name)
        dist = max(100.0, _haversine_km(olat, olon, dlat, dlon))

        # Show up to 3 real routes returned by the search (selected route always included)
        chosen: list[RouteOption] = []
        if self._active_result_route is not None:
            chosen.append(self._active_result_route)
        for rt in self._result_routes:
            if len(chosen) >= 3:
                break
            if any(
                c.rank == rt.rank
                and c.transit_leg.service_id == rt.transit_leg.service_id
                and c.transit_leg.cabin_or_class == rt.transit_leg.cabin_or_class
                for c in chosen
            ):
                continue
            chosen.append(rt)

        bow_offsets = (0.0, 1.15, -1.25)
        routes: list[dict[str, object]] = []
        for idx, rt in enumerate(chosen):
            rmode = "flight" if rt.transit_leg.mode == "flight" else "rail"
            rid = f"route_{rt.rank}"
            if rt.transfer_hub is not None and rt.connecting_leg is not None:
                svc = f"{rt.transit_leg.service_id}+{rt.connecting_leg.service_id} (via {rt.transfer_hub.code})"
                cls_lbl = f"{rt.transit_leg.cabin_or_class}+{rt.connecting_leg.cabin_or_class}"
                avail_lbl = f"{rt.transit_leg.availability.raw_label} / {rt.connecting_leg.availability.raw_label}"
                timing_lbl = f"{rt.transit_leg.departure_time} → {rt.connecting_leg.arrival_time}"
            else:
                svc = f"{rt.transit_leg.service_id} · {rt.transit_leg.service_name}"
                cls_lbl = rt.transit_leg.cabin_or_class
                avail_lbl = rt.transit_leg.availability.raw_label
                timing_lbl = f"{rt.transit_leg.departure_time} → {rt.transit_leg.arrival_time}"

            routes.append({
                "id": rid,
                "mode": rmode,
                "label": "Airways" if rmode == "flight" else f"Train #{rt.rank}",
                "service": svc,
                "cls": cls_lbl,
                "avail": avail_lbl,
                "timing": timing_lbl,
                "dist_km": round(dist),
                "total_min": int(rt.total_duration_minutes),
                "total_cost": round(rt.total_cost_inr),
                "fm_km": round(rt.first_mile_leg.road_distance_km, 1),
                "fm_cost": round(rt.first_mile_leg.cost_inr),
                "lm_km": round(rt.last_mile_leg.road_distance_km, 1),
                "lm_cost": round(rt.last_mile_leg.cost_inr),
                "peak_h": max(1.8, min(4.2, dist / 430.0)) if rmode == "flight" else max(0.75, min(2.1, dist / 950.0)),
                "bow": bow_offsets[idx % len(bow_offsets)] if len(chosen) > 1 else 0.0,
                "dashed": rt.transfer_hub is not None,
                "rank": rt.rank,
                "is_highest_priority": rt.rank == 1,
            })

        self._corridor_routes = routes

    def apply_theme(self, palette: dict[str, str]) -> None:
        self._palette = palette
        self.configure(bg=palette["scene_bg"])
        self._render()

    def set_active(self, active: bool) -> None:
        self._active = active
        if active and self._anim_job is None:
            self._schedule_tick()

    def sync_trip(
        self,
        origin: str,
        dest: str,
        mode: str,
        origin_radius_km: float = DEFAULT_ORIGIN_RADIUS_KM,
        dest_radius_km: float = DEFAULT_DEST_RADIUS_KM,
        priority: str = "balanced",
    ) -> None:
        corridor_changed = (
            origin.strip().lower() != self._origin_name.lower()
            or dest.strip().lower() != self._dest_name.lower()
        )
        mode_changed = mode != self._active_mode
        self._origin_name = origin.strip() or DEFAULT_ORIGIN_CITY
        self._dest_name = dest.strip() or DEFAULT_DESTINATION_CITY
        self._active_mode = mode
        self._priority = priority or "balanced"
        self._origin_radius_km = max(10.0, min(300.0, origin_radius_km))
        self._dest_radius_km = max(10.0, min(300.0, dest_radius_km))
        if corridor_changed or mode_changed:
            self._has_search_results = False
            self._result_routes = []
            self._active_result_route = None
            self._selected_route_id = None
            if corridor_changed:
                self._fit_camera_to_corridor(instant=False)
        self._rebuild_corridor_routes()
        self._render()

    def set_result_routes(
        self,
        routes: list[RouteOption],
        selected: RouteOption | None = None,
        summary: str = "",
    ) -> None:
        self._result_routes = list(routes)
        self._has_search_results = bool(routes)
        self._active_result_route = selected if selected is not None else (routes[0] if routes else None)
        self._result_summary = summary
        self._rebuild_corridor_routes()
        if self._active_result_route is not None:
            self._selected_route_id = f"route_{self._active_result_route.rank}"
            self._fit_camera_to_corridor(instant=False)
        else:
            self._selected_route_id = None
        self._render()

    def set_result_route(self, route: RouteOption | None, summary: str = "") -> None:
        if route is None:
            self.set_result_routes([], selected=None, summary=summary)
            return
        if self._result_routes:
            self._active_result_route = route
            self._has_search_results = True
            self._result_summary = summary
            self._rebuild_corridor_routes()
            self._selected_route_id = f"route_{route.rank}"
            self._render()
        else:
            self.set_result_routes([route], selected=route, summary=summary)

    def trigger_swap_pulse(self) -> None:
        self._selected_route_id = None
        self._fit_camera_to_corridor(instant=False)
        self._render()

    def set_status_line(self, text: str) -> None:
        self._status_line = text
        self._render()

    def reset_camera(self) -> None:
        self._target_pitch = 0.88
        self._fit_camera_to_corridor(instant=False)

    def _step_zoom(self, mult: float) -> None:
        self._target_zoom = max(self._min_zoom, min(self._max_zoom, self._target_zoom * mult))

    def _on_wheel(self, event: tk.Event[tk.Misc]) -> None:
        if event.delta > 0:
            self._step_zoom(1.12)
        elif event.delta < 0:
            self._step_zoom(1 / 1.12)

    @staticmethod
    def _pt_to_seg_dist(px: float, py: float, x1: float, y1: float, x2: float, y2: float) -> float:
        dx, dy = x2 - x1, y2 - y1
        len2 = dx * dx + dy * dy or 1.0
        t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / len2))
        return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))

    def _hit_route_line(self, mx: float, my: float) -> str | None:
        best_id: str | None = None
        best_d = 16.0
        for rp in self._route_paths:
            badge = rp.get("badge")
            if isinstance(badge, tuple):
                bx1, by1, bx2, by2 = badge
                if bx1 <= mx <= bx2 and by1 <= my <= by2:
                    return str(rp["id"])
            pts: list[tuple[float, float]] = rp["pts"]  # type: ignore[assignment]
            for i in range(len(pts) - 1):
                d = self._pt_to_seg_dist(mx, my, pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1])
                if d < best_d:
                    best_d = d
                    best_id = str(rp["id"])
        return best_id

    def _on_press(self, event: tk.Event[tk.Misc]) -> None:
        for x1, y1, x2, y2, action in self._ui_hitboxes:
            if x1 <= event.x <= x2 and y1 <= event.y <= y2:
                self._handle_ui_action(action)
                return
        self._dragging = True
        self._drag_moved = False
        self._last_x = event.x
        self._last_y = event.y

    def _on_drag(self, event: tk.Event[tk.Misc]) -> None:
        if not self._dragging:
            return
        dx = event.x - self._last_x
        dy = event.y - self._last_y
        if abs(dx) > 2 or abs(dy) > 2:
            self._drag_moved = True
        self._last_x = event.x
        self._last_y = event.y
        self._target_yaw = max(-0.85, min(0.85, self._target_yaw + dx * 0.0075))
        self._target_pitch = max(0.45, min(1.42, self._target_pitch + dy * 0.007))
        self._yaw = self._target_yaw
        self._pitch = self._target_pitch
        self._render()

    def _on_release(self, event: tk.Event[tk.Misc]) -> None:
        was_drag = self._drag_moved
        self._dragging = False
        self._drag_moved = False
        if not was_drag:
            hit = self._hit_route_line(event.x, event.y)
            if hit is not None:
                self._selected_route_id = hit
                self._render()

    def _on_motion(self, event: tk.Event[tk.Misc]) -> None:
        ui_hit: str | None = None
        for x1, y1, x2, y2, action in self._ui_hitboxes:
            if x1 <= event.x <= x2 and y1 <= event.y <= y2:
                ui_hit = action
                break
        if ui_hit != self._hovered_ui:
            self._hovered_ui = ui_hit
        if ui_hit is not None:
            self.configure(cursor="hand2")
            return
        hit_r = self._hit_route_line(event.x, event.y)
        if hit_r != self._hovered_route_id:
            self._hovered_route_id = hit_r
        self.configure(cursor="hand2" if hit_r else "fleur")

    def _on_leave(self, _e: tk.Event[tk.Misc]) -> None:
        self._hovered_ui = None
        self._hovered_route_id = None

    def _handle_ui_action(self, action: str) -> None:
        if action == "cam_reset":
            self.reset_camera()
        elif action == "cam_zoom_in":
            self._step_zoom(1.18)
        elif action == "cam_zoom_out":
            self._step_zoom(1 / 1.18)
        elif action == "cam_tilt":
            self._target_pitch = 0.80 if self._target_pitch > 1.10 else 1.32
        elif action == "rd_close":
            self._selected_route_id = None
        elif action == "rd_results":
            if self._on_open_results is not None:
                self._on_open_results()
        elif action.startswith("mode:"):
            new_mode = action.split(":", 1)[1]
            self._active_mode = new_mode
            self._has_search_results = False
            self._result_routes = []
            self._active_result_route = None
            self._selected_route_id = None
            self._rebuild_corridor_routes()
            if self._on_mode_change is not None:
                self._on_mode_change(new_mode)
        self._render()

    def _on_destroy(self, _e: tk.Event[tk.Misc]) -> None:
        if self._anim_job is not None:
            try:
                self.after_cancel(self._anim_job)
            except Exception:
                pass
            self._anim_job = None

    def _schedule_tick(self) -> None:
        if not self.winfo_exists():
            return
        self._anim_job = self.after(36, self._tick)

    def _tick(self) -> None:
        self._anim_job = None
        if not self.winfo_exists():
            return
        if self._active:
            self._phase += 0.018
            self._focus_x += (self._target_focus_x - self._focus_x) * 0.14
            self._focus_z += (self._target_focus_z - self._focus_z) * 0.14
            self._zoom += (self._target_zoom - self._zoom) * 0.14
            self._yaw += (self._target_yaw - self._yaw) * 0.14
            self._pitch += (self._target_pitch - self._pitch) * 0.14
            self._render()
        self._schedule_tick()

    def _draw_google_pin(
        self, sx: float, sy: float, color: str, label: str, p: dict[str, str]
    ) -> None:
        # Soft ground shadow
        self.create_oval(sx - 8, sy - 2, sx + 8, sy + 5, fill=p["map_side"], outline="")
        # Teardrop travel pin polygon
        self.create_polygon(
            sx, sy,
            sx - 10, sy - 16,
            sx - 12, sy - 24,
            sx, sy - 28,
            sx + 12, sy - 24,
            sx + 10, sy - 16,
            fill=color, outline="#ffffff", width=2, smooth=True,
        )
        self.create_oval(sx - 12, sy - 35, sx + 12, sy - 11, fill=color, outline="#ffffff", width=2)
        self.create_oval(sx - 4.5, sy - 27.5, sx + 4.5, sy - 18.5, fill="#ffffff", outline="")
        # Crisp rounded city label pill
        lf = _gui_font(10, bold=True)
        lw = self._measure_px(label, lf) + 18
        lx1 = int(sx - lw / 2)
        ly1 = int(sy - 62)
        _draw_3d_card(
            self, lx1, ly1, lx1 + lw, ly1 + 24, 10,
            p["hud_bg"], color, p["card_shadow"], p["specular"], elevation=2
        )
        self.create_text(sx, ly1 + 12, text=label, fill=p["fg"], font=lf)

    def _render(self) -> None:
        w = max(self.winfo_width(), 400)
        h = max(self.winfo_height(), 300)
        self.delete("all")
        self._ui_hitboxes = []
        self._route_paths = []

        p = self._palette
        cx = w * 0.50
        cy = h * 0.52
        fov = min(w * 1.12, h * 1.55)

        # 1. Pure vibrant ocean backdrop (NO GRID, NO STARS)
        top_y = 0.42
        bot_y = -0.18

        # Soft ocean shadow beneath India
        shadow_poly: list[float] = []
        for x, z in self._india_pts:
            sx, sy, _ = self._project(x + 0.22, -0.26, z + 0.34, cx, cy, fov)
            shadow_poly.extend((sx, sy))
        if len(shadow_poly) >= 6:
            self.create_polygon(*shadow_poly, fill=p["map_shadow"], outline="")

        # Shallow coastal water halo around India
        shallow_pts: list[float] = []
        for x, z in self._india_pts:
            sx, sy, _ = self._project(x, -0.16, z, cx, cy, fov)
            shallow_pts.extend((sx, sy))
        if len(shallow_pts) >= 6:
            edge_sh = shallow_pts + shallow_pts[:2]
            self.create_line(*edge_sh, fill=p["scene_halo"], width=26, joinstyle=tk.ROUND)
            self.create_line(*edge_sh, fill=p["scene_shallow"], width=14, joinstyle=tk.ROUND)

        # Sri Lanka green island context
        sl_top: list[float] = []
        for x, z in self._sri_lanka_pts:
            sx, sy, _ = self._project(x, 0.24, z, cx, cy, fov)
            sl_top.extend((sx, sy))
        if len(sl_top) >= 6:
            self.create_polygon(*sl_top, fill=p["island_fill"], outline=p["map_edge"], width=1)

        # 2. Extruded 3D Green Cliff / Bevel Walls (Survey of India 267 vertices)
        top_proj = [self._project(x, top_y, z, cx, cy, fov) for x, z in self._india_pts]
        bot_proj = [self._project(x, bot_y, z, cx, cy, fov) for x, z in self._india_pts]
        n_pts = len(self._india_pts)
        walls: list[tuple[float, int, int]] = []
        for i in range(n_pts):
            j = (i + 1) % n_pts
            z_avg = (top_proj[i][2] + top_proj[j][2] + bot_proj[i][2] + bot_proj[j][2]) * 0.25
            walls.append((z_avg, i, j))
        walls.sort(key=lambda item: item[0], reverse=True)
        for _, i, j in walls:
            x1, z1 = self._india_pts[i]
            x2, z2 = self._india_pts[j]
            nx = z2 - z1
            nz = -(x2 - x1)
            nlen = math.hypot(nx, nz) or 1.0
            lit = max(0.0, min(1.0, 0.5 + ((nx * -0.55 + nz * 0.83) / nlen) * 0.5))
            side_col = _blend_hex(p["map_side"], p["map_side_light"], lit)
            self.create_polygon(
                top_proj[i][0], top_proj[i][1],
                top_proj[j][0], top_proj[j][1],
                bot_proj[j][0], bot_proj[j][1],
                bot_proj[i][0], bot_proj[i][1],
                fill=side_col, outline="",
            )

        # 3. Lush Green India Land Surface (clean clipped silhouette, zero ocean bleed)
        top_flat = [c for pt in top_proj for c in (pt[0], pt[1])]
        self.create_polygon(*top_flat, fill=p["map_top"], outline="")

        # Major authentic rivers across India
        rw = max(2, min(4, int(round(self._zoom * 0.9))))
        for rv in self._river_lines:
            rpts: list[float] = []
            for rx_w, rz_w in rv:
                rp = self._project(rx_w, top_y + 0.015, rz_w, cx, cy, fov)
                rpts.extend((rp[0], rp[1]))
            if len(rpts) >= 4:
                self.create_line(*rpts, fill=p["river_color"], width=rw, smooth=True, capstyle=tk.ROUND)

        # Crisp Google Maps double coastline border
        edge_pts = top_flat + [top_proj[0][0], top_proj[0][1]]
        self.create_line(*edge_pts, fill=p["map_edge"], width=3, joinstyle=tk.ROUND)
        self.create_line(*edge_pts, fill=p["map_outline"], width=1, joinstyle=tk.ROUND)

        # Andaman & Nicobar real polygons + Lakshadweep dots
        for poly in self._andaman_polys:
            apts: list[float] = []
            for ax, az in poly:
                ap = self._project(ax, 0.22, az, cx, cy, fov)
                apts.extend((ap[0], ap[1]))
            if len(apts) >= 6:
                self.create_polygon(*apts, fill=p["island_fill"], outline=p["map_edge"], width=1)
        for lx_w, lz_w in self._lakshadweep_pts:
            lp = self._project(lx_w, 0.14, lz_w, cx, cy, fov)
            self.create_oval(lp[0] - 2, lp[1] - 2, lp[0] + 2, lp[1] + 2, fill=p["island_fill"], outline="")

        # 4. Resolve Origin / Destination + draw nearby regional towns
        orig_name, orig_lat, orig_lon, orig_code = self._resolve_city(self._origin_name)
        dest_name, dest_lat, dest_lon, dest_code = self._resolve_city(self._dest_name)
        orig_xz = self._latlon_to_xz(orig_lat, orig_lon)
        dest_xz = self._latlon_to_xz(dest_lat, dest_lon)
        dist_km = _haversine_km(orig_lat, orig_lon, dest_lat, dest_lon)

        placed_towns: list[tuple[float, float]] = []
        tf = _gui_font(9, bold=True)
        for name, lat, lon, code, _ in self._hubs:
            if code in {orig_code, dest_code}:
                continue
            tx_w, tz_w = self._latlon_to_xz(lat, lon)
            tp = self._project(tx_w, top_y + 0.02, tz_w, cx, cy, fov)
            if tp[0] < 32 or tp[0] > w - 32 or tp[1] < 32 or tp[1] > h - 32:
                continue
            self.create_oval(tp[0] - 3, tp[1] - 3, tp[0] + 3, tp[1] + 3, fill=p["hud_bg"], outline=p["hub_color"], width=1.5)
            if not any(math.hypot(tp[0] - qx, tp[1] - qy) < 62 for qx, qy in placed_towns):
                placed_towns.append((tp[0], tp[1]))
                self.create_text(tp[0], tp[1] + 12, text=name, fill=p["town_lbl"], font=tf)

        # 5. Clickable Google-Maps-Style Multi-Modal Routes + ★ Highest Priority ON THE LINE
        dx, dz = dest_xz[0] - orig_xz[0], dest_xz[1] - orig_xz[1]
        seg_len = math.hypot(dx, dz) or 1.0
        nx, nz = -dz / seg_len, dx / seg_len

        draw_order = sorted(self._corridor_routes, key=lambda r: 1 if r["is_highest_priority"] else 0)
        secondary_idx = 0
        for rt in draw_order:
            rid = str(rt["id"])
            rmode = str(rt["mode"])
            is_top = bool(rt["is_highest_priority"])
            is_sel = self._selected_route_id == rid
            is_hov = self._hovered_route_id == rid
            col = p["flight_color"] if rmode == "flight" else (p["bus_color"] if rmode == "bus" else p["rail_color"])
            peak_h = float(rt["peak_h"])  # type: ignore[arg-type]
            bow_lat = float(rt["bow"])  # type: ignore[arg-type]
            dashed = bool(rt["dashed"])

            steps = 30
            pts_screen: list[tuple[float, float]] = []
            flat_line: list[float] = []
            flat_ground: list[float] = []
            for i in range(steps + 1):
                t = i / steps
                b = math.sin(t * math.pi) * bow_lat
                wx = orig_xz[0] + dx * t + nx * b
                wz = orig_xz[1] + dz * t + nz * b
                wy = top_y + 0.08 + math.sin(t * math.pi) * peak_h
                sp = self._project(wx, wy, wz, cx, cy, fov)
                gp = self._project(wx, top_y + 0.02, wz, cx, cy, fov)
                pts_screen.append((sp[0], sp[1]))
                flat_line.extend((sp[0], sp[1]))
                flat_ground.extend((gp[0], gp[1]))

            # Terrain shadow beneath elevated line
            self.create_line(*flat_ground, fill=p["map_side"], width=3, smooth=True, capstyle=tk.ROUND)

            # Thick casing + bright route line
            line_w = (6 if is_top else 4) + (2 if (is_sel or is_hov) else 0)
            case_col = "#facc15" if (is_sel or is_hov) else p["casing_color"]
            ckw: dict[str, object] = {"fill": case_col, "width": line_w + 4, "smooth": True, "capstyle": tk.ROUND}
            lkw: dict[str, object] = {"fill": col, "width": line_w, "smooth": True, "capstyle": tk.ROUND}
            if dashed:
                ckw["dash"] = (10, 7)
                lkw["dash"] = (10, 7)
            self.create_line(*flat_line, **ckw)
            self.create_line(*flat_line, **lkw)

            # Animated moving vehicle icon
            spd = 0.22 if rmode == "flight" else (0.14 if rmode == "rail" else 0.18)
            off = 0.35 if rmode == "rail" else (0.65 if rmode == "bus" else 0.0)
            tv = (self._phase * spd + off) % 1.0
            tp_prev = max(0.0, tv - 0.06)
            bv = math.sin(tv * math.pi) * bow_lat
            bp = math.sin(tp_prev * math.pi) * bow_lat
            vp = self._project(orig_xz[0] + dx * tv + nx * bv, top_y + 0.08 + math.sin(tv * math.pi) * peak_h, orig_xz[1] + dz * tv + nz * bv, cx, cy, fov)
            pp = self._project(orig_xz[0] + dx * tp_prev + nx * bp, top_y + 0.08 + math.sin(tp_prev * math.pi) * peak_h, orig_xz[1] + dz * tp_prev + nz * bp, cx, cy, fov)
            if rmode == "flight":
                ang = math.atan2(vp[1] - pp[1], vp[0] - pp[0])
                self.create_polygon(
                    vp[0] + math.cos(ang) * 10, vp[1] + math.sin(ang) * 10,
                    vp[0] + math.cos(ang + 2.4) * 8, vp[1] + math.sin(ang + 2.4) * 8,
                    vp[0] + math.cos(ang - 2.4) * 8, vp[1] + math.sin(ang - 2.4) * 8,
                    fill="#ffffff", outline=col, width=2,
                )
            else:
                self.create_oval(vp[0] - 5, vp[1] - 5, vp[0] + 5, vp[1] + 5, fill="#ffffff", outline=col, width=2)

            # Staggered badge placement along the line so labels stay crisp and separated
            if is_top:
                mid_pt = pts_screen[int(len(pts_screen) * 0.50)]
                l1 = f"★ Highest Priority · {rt['label']}"
                l2 = f"₹{int(rt['total_cost']):,} · {format_duration(int(rt['total_min']))}"  # type: ignore[arg-type]
                f1, f2 = _gui_font(9, bold=True), _gui_font(8, bold=True)
                bw = max(self._measure_px(l1, f1), self._measure_px(l2, f2)) + 24
                bh = 38
                bx1 = int(mid_pt[0] - bw / 2)
                by1 = int(mid_pt[1] - bh / 2)
                _draw_rounded_rect(self, bx1, by1, bx1 + bw, by1 + bh, 11, p["prio_bg"], "#ffffff", border_width=2)
                self.create_text(mid_pt[0], by1 + 13, text=l1, fill=p["prio_fg"], font=f1)
                self.create_text(mid_pt[0], by1 + 27, text=l2, fill=p["prio_fg"], font=f2)
                badge = (bx1, by1, bx1 + bw, by1 + bh)
            else:
                frac = 0.28 if secondary_idx == 0 else 0.72
                secondary_idx += 1
                mid_pt = pts_screen[int(len(pts_screen) * frac)]
                txt = f"{rt['label']} · {format_duration(int(rt['total_min']))}"  # type: ignore[arg-type]
                ft = _gui_font(8, bold=True)
                bw = self._measure_px(txt, ft) + 18
                bh = 22
                bx1 = int(mid_pt[0] - bw / 2)
                by1 = int(mid_pt[1] - bh / 2)
                _draw_rounded_rect(self, bx1, by1, bx1 + bw, by1 + bh, 9, p["hud_bg"], col, border_width=2)
                self.create_text(mid_pt[0], by1 + bh / 2, text=txt, fill=p["fg"], font=ft)
                badge = (bx1, by1, bx1 + bw, by1 + bh)

            self._route_paths.append({"id": rid, "pts": pts_screen, "badge": badge})

        # 6. Google Maps Teardrop Pins for Origin & Destination
        op = self._project(orig_xz[0], top_y + 0.06, orig_xz[1], cx, cy, fov)
        dp = self._project(dest_xz[0], top_y + 0.06, dest_xz[1], cx, cy, fov)
        self._draw_google_pin(op[0], op[1], p["origin_color"], orig_name, p)
        self._draw_google_pin(dp[0], dp[1], p["dest_color"], dest_name, p)

        # 7. Crisp Floating HUD Overlays
        self._draw_hero_overlay(w, p, orig_name, dest_name, orig_code, dest_code, dist_km)
        self._draw_camera_hud(w, p)
        self._draw_mode_chips(h, p)
        self._draw_bottom_right_route_card(w, h, p, orig_name, dest_name, orig_code, dest_code)

    def _draw_hero_overlay(
        self, w: int, p: dict[str, str], orig: str, dest: str, ocode: str, dcode: str, dist_km: float
    ) -> None:
        x1, y1 = 12, 12
        compact = w < 720
        eyebrow = "● CORRIDOR" if compact else "● FOCUSED CORRIDOR"
        headline = f"{ocode} → {dcode}" if compact else f"{orig} ({ocode}) → {dest} ({dcode})"
        sub = f"~{dist_km:,.0f} km" if compact else f"~{dist_km:,.0f} km · Drag to orbit · Scroll to zoom"
        f_eye, f_head, f_sub = _gui_font(8, bold=True), _gui_font(11 if compact else 12, bold=True), _gui_font(8)
        max_w = max(140, w - 250) if compact else w - 280
        cw = min(
            max_w,
            max(165 if compact else 240, max(self._measure_px(eyebrow, f_eye), self._measure_px(headline, f_head), self._measure_px(sub, f_sub)) + 28),
        )
        ch = 64 if compact else 70
        _draw_3d_card(self, x1, y1, x1 + cw, y1 + ch, 13, p["hud_bg"], p["hud_border"], p["card_shadow"], p["specular"], elevation=3)
        self.create_text(x1 + 12, y1 + 14, text=eyebrow, fill=p["accent"], font=f_eye, anchor=tk.W)
        self.create_text(x1 + 12, y1 + 34, text=headline, fill=p["fg"], font=f_head, anchor=tk.W)
        self.create_text(x1 + 12, y1 + 52, text=sub, fill=p["muted"], font=f_sub, anchor=tk.W)

    def _draw_camera_hud(self, w: int, p: dict[str, str]) -> None:
        bf = _gui_font(9, bold=True)
        compact = w < 720
        btns = [
            ("cam_zoom_out", "−", 28),
            ("cam_zoom_in", "+", 28),
            ("cam_tilt", "3D" if compact else "3D Tilt", max(40 if compact else 60, self._measure_px("3D" if compact else "3D Tilt", bf) + 14)),
            ("cam_reset", "⟲" if compact else "⟲ Refit", max(34 if compact else 60, self._measure_px("⟲" if compact else "⟲ Refit", bf) + 14)),
        ]
        rx = w - 12
        y1 = 12
        for action, label, bw in reversed(btns):
            x1 = rx - bw
            hover = self._hovered_ui == action
            fill = p["button_active"] if hover else p["hud_bg"]
            border = p["accent"] if hover else p["hud_border"]
            _draw_3d_card(self, x1, y1, rx, y1 + 28, 9, fill, border, p["card_shadow"], p["specular"], elevation=2)
            self.create_text((x1 + rx) / 2, y1 + 14, text=label, fill=p["fg"], font=bf)
            self._ui_hitboxes.append((x1, y1, rx, y1 + 28, action))
            rx = x1 - 5
        if not compact:
            hint = "Drag to orbit · Scroll to zoom" if not self._corridor_routes else "Drag to orbit · Click any route line"
            self.create_text(w - 12, y1 + 41, text=hint, fill=p["town_lbl"], font=_gui_font(8, bold=True), anchor=tk.E)

    def _draw_mode_chips(self, h: int, p: dict[str, str]) -> None:
        chips = [
            ("mode:rail", "Train", p["rail_color"], self._active_mode == "rail"),
            ("mode:all", "All", p["accent"], self._active_mode == "all"),
            ("mode:flight", "Airways", p["flight_color"], self._active_mode == "flight"),
        ]
        x = 12
        y1 = h - 40
        for action, label, col, active in chips:
            cf = _gui_font(9, bold=True)
            cw = max(56, self._measure_px(label, cf) + 20)
            fill = col if active else p["hud_bg"]
            fg = "#ffffff" if active else p["fg"]
            border = col if active else p["hud_border"]
            _draw_3d_card(self, x, y1, x + cw, y1 + 28, 10, fill, border, p["card_shadow"], p["specular"], elevation=2)
            self.create_text(x + cw / 2, y1 + 14, text=label, fill=fg, font=cf)
            self._ui_hitboxes.append((x, y1, x + cw, y1 + 28, action))
            x += cw + 6

    def _draw_bottom_right_route_card(
        self, w: int, h: int, p: dict[str, str], orig: str, dest: str, ocode: str, dcode: str
    ) -> None:
        if not self._corridor_routes:
            if w >= 420:
                cta = "Find Trains" if self._active_mode == "rail" else ("Find Flights" if self._active_mode == "flight" else "Find Routes")
                hint = f"Press '{cta}' to load routes"
                hf = _gui_font(8, bold=True)
                hw = self._measure_px(hint, hf) + 22
                x1, y1 = w - 12 - hw, h - 40
                _draw_3d_card(self, x1, y1, w - 12, y1 + 28, 10, p["hud_bg"], p["hud_border"], p["card_shadow"], p["specular"], elevation=2)
                self.create_text(x1 + hw / 2, y1 + 14, text=hint, fill=p["muted"], font=hf)
            return
        rt = next((r for r in self._corridor_routes if r["id"] == self._selected_route_id), None)
        if rt is None:
            hint = "Click a route line for details"
            hf = _gui_font(8, bold=True)
            hw = self._measure_px(hint, hf) + 22
            x1, y1 = w - 12 - hw, h - 40
            _draw_3d_card(self, x1, y1, w - 12, y1 + 28, 10, p["hud_bg"], p["hud_border"], p["card_shadow"], p["specular"], elevation=2)
            self.create_text(x1 + hw / 2, y1 + 14, text=hint, fill=p["muted"], font=hf)
            return

        cw = min(332, max(250, w - 24))
        ch = 178
        x1, y1 = w - 12 - cw, h - 46 - ch if w < 560 else h - 12 - ch
        col = p["flight_color"] if rt["mode"] == "flight" else (p["bus_color"] if rt["mode"] == "bus" else p["rail_color"])
        is_top = bool(rt["is_highest_priority"])
        _draw_3d_card(self, x1, y1, x1 + cw, y1 + ch, 15, p["hud_bg"], p["accent"] if is_top else col, p["card_shadow"], p["specular"], elevation=4)

        # Priority badge + Mode badge
        ptxt = "★ Highest Priority" if is_top else f"Option #{rt['rank']}"
        pf = _gui_font(8, bold=True)
        pw = self._measure_px(ptxt, pf) + 18
        _draw_rounded_rect(self, x1 + 14, y1 + 12, x1 + 14 + pw, y1 + 32, 9, p["prio_bg"] if is_top else p["button_bg"], "")
        self.create_text(x1 + 14 + pw / 2, y1 + 22, text=ptxt, fill=p["prio_fg"] if is_top else p["fg"], font=pf)

        mtxt = str(rt["label"])
        mw = self._measure_px(mtxt, pf) + 16
        _draw_rounded_rect(self, x1 + 20 + pw, y1 + 12, x1 + 20 + pw + mw, y1 + 32, 9, p["hud_bg"], col, border_width=1)
        self.create_text(x1 + 20 + pw + mw / 2, y1 + 22, text=mtxt, fill=col, font=pf)

        # Close button (×)
        cx1, cy1, cx2, cy2 = x1 + cw - 34, y1 + 12, x1 + cw - 12, y1 + 32
        _draw_rounded_rect(self, cx1, cy1, cx2, cy2, 7, p["button_bg"], p["hud_border"])
        self.create_text((cx1 + cx2) / 2, (cy1 + cy2) / 2, text="×", fill=p["fg"], font=_gui_font(11, bold=True))
        self._ui_hitboxes.append((cx1, cy1, cx2, cy2, "rd_close"))

        # Corridor + Price / Duration
        self.create_text(x1 + 14, y1 + 48, text=f"{orig} ({ocode}) → {dest} ({dcode})", fill=p["fg"], font=_gui_font(11, bold=True), anchor=tk.W)
        self.create_text(x1 + 14, y1 + 69, text=f"₹{int(rt['total_cost']):,}  ·  {format_duration(int(rt['total_min']))}", fill=col, font=_gui_font(12, bold=True), anchor=tk.W)  # type: ignore[arg-type]
        self.create_text(x1 + cw - 14, y1 + 69, text=f"{rt['dist_km']} km", fill=p["muted"], font=_gui_font(8, bold=True), anchor=tk.E)
        self.create_line(x1 + 14, y1 + 83, x1 + cw - 14, y1 + 83, fill=p["hud_border"])

        # Leg breakdown lines
        lf = _gui_font(8)
        svc_str = str(rt["service"])
        if len(svc_str) > 25:
            svc_str = svc_str[:24].rstrip() + "…"
        self.create_text(x1 + 14, y1 + 98, text=f"1) First-Mile (Bus+Auto): {rt['fm_km']} km · ₹{rt['fm_cost']}", fill=p["muted"], font=lf, anchor=tk.W)
        self.create_text(x1 + 14, y1 + 114, text=f"2) {svc_str} ({rt['timing']})", fill=p["fg"], font=_gui_font(8, bold=True), anchor=tk.W)
        self.create_text(x1 + 14, y1 + 130, text=f"3) Last-Mile (Bus+Auto): {rt['lm_km']} km · ₹{rt['lm_cost']}", fill=p["muted"], font=lf, anchor=tk.W)

        # Availability pill + View All button
        avtxt = f"{rt['cls']} · {rt['avail']}"
        avw = self._measure_px(avtxt, pf) + 16
        _draw_rounded_rect(self, x1 + 14, y1 + 144, x1 + 14 + avw, y1 + 166, 8, p["prio_bg"], "")
        self.create_text(x1 + 14 + avw / 2, y1 + 155, text=avtxt, fill=p["prio_fg"], font=pf)

        bx1, by1, bx2, by2 = x1 + cw - 122, y1 + 143, x1 + cw - 14, y1 + 167
        _draw_rounded_rect(self, bx1, by1, bx2, by2, 9, col, "")
        self.create_text((bx1 + bx2) / 2, (by1 + by2) / 2, text="View All Routes", fill="#ffffff", font=pf)
        self._ui_hitboxes.append((bx1, by1, bx2, by2, "rd_results"))



class ResultsTable(ttk.Frame):
    """Padded multi-line scrollable route table with inline corridor click breakdowns."""

    def __init__(
        self,
        parent: tk.Misc,
        palette: dict[str, str],
        on_select_route: Callable[[RouteOption], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._palette = palette
        self._on_select_route = on_select_route
        self._routes: list[RouteOption] = []
        self._expanded_ranks: set[int] = set()
        self._row_controls: dict[int, tuple[tk.Frame, tk.Label]] = {}
        self._empty_message = "No routes loaded yet.\nClick 'Find Trains' to view available routes."

        self._header_frame = tk.Frame(self, bg=palette["surface_alt"], padx=10, pady=8)
        self._header_frame.pack(fill=tk.X)
        self._header_labels: list[tk.Label] = []
        col_specs = [
            (0, "#", 36, 0, tk.W),
            (1, "Corridor · Price & Time", 170, 0, tk.W),
            (2, "Train / Service", 0, 1, tk.W),
            (3, "Class & Status", 136, 0, tk.E),
        ]
        for col_idx, title, min_w, weight, anchor in col_specs:
            self._header_frame.grid_columnconfigure(col_idx, minsize=min_w, weight=weight)
            lbl = tk.Label(
                self._header_frame,
                text=title,
                bg=palette["surface_alt"],
                fg=palette["fg"],
                font=_gui_font(10, bold=True),
                anchor=anchor,
                padx=4,
            )
            lbl.grid(row=0, column=col_idx, sticky=tk.EW)
            self._header_labels.append(lbl)

        body = tk.Frame(self, bg=palette["surface"])
        body.pack(fill=tk.BOTH, expand=True)

        self._canvas = tk.Canvas(
            body, bg=palette["surface"], highlightthickness=0, bd=0, yscrollincrement=14
        )
        self._scroll = ttk.Scrollbar(body, orient=tk.VERTICAL, command=self._canvas.yview)
        self._canvas.configure(yscrollcommand=self._scroll.set)
        self._canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self._scroll.pack(side=tk.RIGHT, fill=tk.Y)

        self._inner = tk.Frame(self._canvas, bg=palette["surface"])
        self._win_id = self._canvas.create_window((0, 0), window=self._inner, anchor=tk.NW)
        self._canvas.bind("<Configure>", self._on_canvas_resize)
        self._inner.bind("<Configure>", self._on_inner_resize)

        self._bind_scroll_recursive(self._canvas)
        self._bind_scroll_recursive(self._inner)

    def _bind_scroll_recursive(self, widget: tk.Misc) -> None:
        widget.bind("<MouseWheel>", self._on_mousewheel, add="+")
        widget.bind("<Button-4>", self._on_scroll_up, add="+")
        widget.bind("<Button-5>", self._on_scroll_down, add="+")
        for child in widget.winfo_children():
            self._bind_scroll_recursive(child)

    def _on_scroll_up(self, _e: tk.Event[tk.Misc]) -> str:
        top, _ = self._canvas.yview()
        if top > 0.0:
            self._canvas.yview_scroll(-2, "units")
        return "break"

    def _on_scroll_down(self, _e: tk.Event[tk.Misc]) -> str:
        _, bottom = self._canvas.yview()
        if bottom < 1.0:
            self._canvas.yview_scroll(2, "units")
        return "break"

    def apply_theme(self, palette: dict[str, str]) -> None:
        self._palette = palette
        self._header_frame.configure(bg=palette["surface_alt"])
        for lbl in self._header_labels:
            lbl.configure(bg=palette["surface_alt"], fg=palette["fg"])
        self._canvas.configure(bg=palette["surface"])
        self._inner.configure(bg=palette["surface"])
        self.render_routes(self._routes, preserve_expanded=True)

    def set_empty_message(self, message: str) -> None:
        self._empty_message = message
        if not self._routes:
            self.render_routes([])

    def clear(self) -> None:
        self._routes = []
        self._expanded_ranks.clear()
        self._row_controls.clear()
        for child in self._inner.winfo_children():
            child.destroy()

    def render_routes(self, routes: list[RouteOption], preserve_expanded: bool = False) -> None:
        self._routes = list(routes)
        if not preserve_expanded:
            self._expanded_ranks = {routes[0].rank} if routes else set()
        self._row_controls.clear()
        for child in self._inner.winfo_children():
            child.destroy()

        p = self._palette
        if not routes:
            lbl = tk.Label(
                self._inner,
                text=self._empty_message,
                bg=p["surface"],
                fg=p["muted"],
                font=_gui_font(11),
                justify=tk.CENTER,
                pady=44,
            )
            lbl.pack(fill=tk.X, expand=True)
            self._bind_scroll_recursive(lbl)
            return

        for route in routes:
            self._build_row(route)

    def _toggle_row(self, rank: int) -> None:
        if rank in self._expanded_ranks:
            self._expanded_ranks.remove(rank)
            is_open = False
        else:
            self._expanded_ranks.add(rank)
            is_open = True
        if self._on_select_route is not None:
            for rt in self._routes:
                if rt.rank == rank:
                    self._on_select_route(rt)
                    break
        ctrl = self._row_controls.get(rank)
        if ctrl is not None:
            drawer, hint_lbl = ctrl
            if is_open:
                drawer.grid(row=1, column=1, columnspan=3, sticky=tk.EW, padx=(8, 8), pady=(8, 2))
                hint_lbl.configure(text="Hide breakdown ▲")
            else:
                drawer.grid_forget()
                hint_lbl.configure(text="Click row for breakdown ▾")
            self._inner.update_idletasks()
            self._canvas.configure(scrollregion=self._canvas.bbox("all"))
        else:
            self.render_routes(self._routes, preserve_expanded=True)

    def _bind_row_interactions(self, widget: tk.Misc, rank: int) -> None:
        widget.configure(cursor="hand2")  # type: ignore[call-arg]
        widget.bind("<Button-1>", lambda _e, r=rank: self._toggle_row(r), add="+")
        widget.bind("<MouseWheel>", self._on_mousewheel, add="+")
        widget.bind("<Button-4>", self._on_scroll_up, add="+")
        widget.bind("<Button-5>", self._on_scroll_down, add="+")
        for child in widget.winfo_children():
            self._bind_row_interactions(child, rank)

    def _build_row(self, route: RouteOption) -> None:
        p = self._palette
        data = format_route_card_data(route)
        is_open = route.rank in self._expanded_ranks
        row_bg = p["surface"]

        row_wrap = tk.Frame(self._inner, bg=row_bg, padx=10, pady=10)
        row_wrap.pack(fill=tk.X)
        row_wrap.grid_columnconfigure(0, minsize=36, weight=0)
        row_wrap.grid_columnconfigure(1, minsize=170, weight=0)
        row_wrap.grid_columnconfigure(2, weight=1)
        row_wrap.grid_columnconfigure(3, minsize=136, weight=0)

        tk.Label(
            row_wrap,
            text=str(data["rank"]),
            bg=row_bg,
            fg=p["price_fg"] if route.rank == 1 else p["fg"],
            font=_gui_font(12, bold=True),
            anchor=tk.NW,
            padx=4,
            pady=2,
        ).grid(row=0, column=0, sticky=tk.NSEW)

        corr_box = tk.Frame(row_wrap, bg=row_bg, padx=4, pady=2)
        corr_box.grid(row=0, column=1, sticky=tk.NSEW)
        tk.Label(
            corr_box, text=str(data["corridor"]), bg=row_bg, fg=p["fg"],
            font=_gui_font(11, bold=True), anchor=tk.W
        ).pack(anchor=tk.W)
        tk.Label(
            corr_box, text=str(data["price_time"]), bg=row_bg, fg=p["price_fg"],
            font=_gui_font(11, bold=True), anchor=tk.W, pady=2
        ).pack(anchor=tk.W)
        corr_hint = tk.Label(
            corr_box,
            text="Hide breakdown ▲" if is_open else "Click row for breakdown ▾",
            bg=row_bg, fg=p["muted"], font=_gui_font(9), anchor=tk.W
        )
        corr_hint.pack(anchor=tk.W)

        svc_box = tk.Frame(row_wrap, bg=row_bg, padx=6, pady=2)
        svc_box.grid(row=0, column=2, sticky=tk.NSEW)
        for line_text, is_muted in data["train_lines"]:  # type: ignore[attr-defined]
            tk.Label(
                svc_box, text=str(line_text), bg=row_bg,
                fg=p["muted"] if is_muted else p["fg"],
                font=_gui_font(10 if is_muted else 11, bold=not is_muted),
                anchor=tk.W, justify=tk.LEFT, wraplength=260
            ).pack(anchor=tk.W, pady=1)

        avail_box = tk.Frame(row_wrap, bg=row_bg, padx=4, pady=2)
        avail_box.grid(row=0, column=3, sticky=tk.NE)
        tag_colors = {
            "avl": (p["avl_bg"], p["avl_fg"]),
            "warn": (p["warn_bg"], p["warn_fg"]),
            "danger": (p["danger_bg"], p["danger_fg"]),
            "regret": (p["regret_bg"], p["regret_fg"]),
        }
        for pill_text, tag in data["avail_pills"]:  # type: ignore[attr-defined]
            pill_bg, pill_fg = tag_colors.get(tag, (p["button_bg"], p["fg"]))
            tk.Label(
                avail_box, text=str(pill_text), bg=pill_bg, fg=pill_fg,
                font=_gui_font(10, bold=True), padx=8, pady=3
            ).pack(anchor=tk.E, pady=2)
        if data.get("is_nearby"):
            tk.Label(
                avail_box,
                text="Nearby station",
                bg=row_bg,
                fg=p["muted"],
                font=_gui_font(9),
                padx=2,
                pady=1,
            ).pack(anchor=tk.E, pady=(2, 0))

        drawer = tk.Frame(row_wrap, bg=p["surface_alt"], padx=14, pady=10)
        tk.Label(
            drawer, text="Price & Time Breakdown", bg=p["surface_alt"],
            fg=p["price_fg"], font=_gui_font(11, bold=True), anchor=tk.W
        ).pack(anchor=tk.W, pady=(0, 4))
        for bline in data["breakdown_lines"]:  # type: ignore[attr-defined]
            tk.Label(
                drawer, text=f"• {bline}", bg=p["surface_alt"],
                fg=p["fg"], font=_gui_font(11), anchor=tk.W, justify=tk.LEFT
            ).pack(anchor=tk.W, pady=1)

        self._row_controls[route.rank] = (drawer, corr_hint)
        if is_open:
            drawer.grid(row=1, column=1, columnspan=3, sticky=tk.EW, padx=(8, 8), pady=(8, 2))

        self._bind_row_interactions(row_wrap, route.rank)
        sep = tk.Frame(self._inner, bg=p["border"], height=1)
        sep.pack(fill=tk.X)
        self._bind_scroll_recursive(sep)

    def _on_canvas_resize(self, event: tk.Event[tk.Misc]) -> None:
        self._canvas.itemconfigure(self._win_id, width=event.width)

    def _on_inner_resize(self, _e: tk.Event[tk.Misc]) -> None:
        self._canvas.configure(scrollregion=self._canvas.bbox("all"))

    def _on_mousewheel(self, event: tk.Event[tk.Misc]) -> str:
        delta = event.delta
        if delta:
            steps = max(1, min(6, abs(delta) // 30 or 1))
            top, bottom = self._canvas.yview()
            if delta > 0 and top > 0.0:
                self._canvas.yview_scroll(-steps, "units")
            elif delta < 0 and bottom < 1.0:
                self._canvas.yview_scroll(steps, "units")
        return "break"


class CalendarDialog(tk.Toplevel):
    """Modal calendar date picker dialog using Python's stdlib calendar."""

    def __init__(
        self,
        parent: tk.Misc,
        initial_date: date,
        palette: dict[str, str],
        on_select: Callable[[date], None],
    ) -> None:
        super().__init__(parent)
        self.title("Select Travel Date")
        self.transient(parent)  # type: ignore[arg-type]
        self.grab_set()
        self.resizable(False, False)
        self.configure(bg=palette["bg"])

        self._palette = palette
        self._on_select = on_select
        self._selected = initial_date
        self._year = initial_date.year
        self._month = initial_date.month

        container = ttk.Frame(self, padding=12)
        container.pack(fill=tk.BOTH, expand=True)

        nav = ttk.Frame(container)
        nav.pack(fill=tk.X, pady=(0, 8))
        RoundedButton(
            nav, text="◀", padx=10, pady=4, radius=8, command=self._prev_month, palette=palette, surface_key="bg"
        ).pack(side=tk.LEFT)
        self._month_label = ttk.Label(nav, text="", style="Banner.TLabel", anchor=tk.CENTER)
        self._month_label.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=8)
        RoundedButton(
            nav, text="▶", padx=10, pady=4, radius=8, command=self._next_month, palette=palette, surface_key="bg"
        ).pack(side=tk.RIGHT)

        self._grid = ttk.Frame(container)
        self._grid.pack()

        footer = ttk.Frame(container)
        footer.pack(fill=tk.X, pady=(10, 0))
        RoundedButton(
            footer, text="Today", padx=12, pady=5, radius=8, command=self._pick_today, palette=palette, surface_key="bg"
        ).pack(side=tk.LEFT)
        RoundedButton(
            footer, text="Cancel", padx=12, pady=5, radius=8, command=self.destroy, palette=palette, surface_key="bg"
        ).pack(side=tk.RIGHT)

        self.bind("<Escape>", lambda _e: self.destroy())
        self._render_month()

    def _prev_month(self) -> None:
        if self._month == 1:
            self._month = 12
            self._year -= 1
        else:
            self._month -= 1
        self._render_month()

    def _next_month(self) -> None:
        if self._month == 12:
            self._month = 1
            self._year += 1
        else:
            self._month += 1
        self._render_month()

    def _pick_today(self) -> None:
        self._on_select(date.today())
        self.destroy()

    def _pick_day(self, day: int) -> None:
        self._on_select(date(self._year, self._month, day))
        self.destroy()

    def _render_month(self) -> None:
        for child in self._grid.winfo_children():
            child.destroy()

        self._month_label.configure(text=f"{calendar.month_name[self._month]} {self._year}")
        p = self._palette
        today = date.today()

        for col, name in enumerate(("Mo", "Tu", "We", "Th", "Fr", "Sa", "Su")):
            ttk.Label(self._grid, text=name, width=4, anchor=tk.CENTER, style="Muted.TLabel").grid(
                row=0, column=col, padx=2, pady=(0, 4)
            )

        for row_idx, week in enumerate(calendar.monthcalendar(self._year, self._month), start=1):
            for col_idx, day in enumerate(week):
                if day == 0:
                    ttk.Label(self._grid, text="", width=4).grid(row=row_idx, column=col_idx, padx=2, pady=2)
                    continue
                current = date(self._year, self._month, day)
                bg = p["button_bg"]
                fg = p["fg"]
                if current == self._selected:
                    bg = p["accent"]
                    fg = p["accent_fg"]
                elif current == today:
                    bg = p["today_bg"]
                elif current < today:
                    fg = p["muted"]

                tk.Button(
                    self._grid,
                    text=str(day),
                    width=3,
                    relief=tk.FLAT,
                    bd=0,
                    bg=bg,
                    fg=fg,
                    activebackground=p["accent_active"],
                    activeforeground=p["accent_fg"],
                    cursor="hand2",
                    command=lambda d=day: self._pick_day(d),
                ).grid(row=row_idx, column=col_idx, padx=2, pady=2)


class JourneyOptimizerApp:
    """Interactive 3D Tkinter/ttk desktop interface for multi-modal route planning."""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("Sukhad Yatra — Pan-India Journey Optimizer")
        self.root.geometry("1360x820")
        self.root.minsize(980, 620)

        self._theme_name = "light"
        self._show_map_panel = True
        self._show_results_panel = True
        self._has_searched = False
        self.theme_btn_var = tk.StringVar(value="🌙 Night")
        self.map_toggle_var = tk.StringVar(value="Hide Map")
        self.results_toggle_var = tk.StringVar(value="Hide Routes")
        self.options_btn_var = tk.StringVar(value="Options ▾")
        self.cta_btn_var = tk.StringVar(value="Find Trains")
        self._show_advanced = False
        self._rounded_buttons: list[RoundedButton] = []
        self._rounded_inputs: list[RoundedInputBox | RoundedDropdown] = []
        self._themed_labels: list[tuple[tk.Label, str, str]] = []
        self._themed_frames: list[tuple[tk.Frame, str]] = []

        self._configure_theme()
        hub_provider = get_hub_provider()
        loaded_cities = hub_provider.load_cities()
        curated_names = sorted(c.name for c in loaded_cities)
        self._city_coords = self._build_city_coord_map(loaded_cities)
        # Augment autocomplete & map coordinates with active Indian Railways stations from railways.db
        extra_station_names: list[str] = []
        seen_lower = {n.lower() for n in curated_names}
        if hasattr(hub_provider, "_catalog") and hub_provider._catalog.is_available():
            for st in hub_provider._catalog.load_station_directory(min_trains=5):
                low = st.name.lower()
                if low not in seen_lower:
                    seen_lower.add(low)
                    extra_station_names.append(st.name)
                if low not in self._city_coords:
                    self._city_coords[low] = (
                        st.latitude,
                        st.longitude,
                        st.code or st.name[:3].upper(),
                        3,
                    )
        self.cities = curated_names + extra_station_names

        self.origin_var = tk.StringVar(value=DEFAULT_ORIGIN_CITY)
        self.dest_var = tk.StringVar(value=DEFAULT_DESTINATION_CITY)
        self.date_var = tk.StringVar(value=(date.today() + timedelta(days=10)).isoformat())
        self.origin_radius_var = tk.StringVar(value=f"{DEFAULT_ORIGIN_RADIUS_KM:g}")
        self.dest_radius_var = tk.StringVar(value=f"{DEFAULT_DEST_RADIUS_KM:g}")
        self.preference_var = tk.StringVar(value="balanced")
        self.mode_var = tk.StringVar(value="rail")
        self.class_var = tk.StringVar(value="SL+3AC")
        self.budget_var = tk.StringVar(value="")
        self.use_mock_var = tk.BooleanVar(value=use_mock_providers())
        self._search_gen = 0

        self.banner_var = tk.StringVar(
            value="Ready — click 'Find Trains' to search (no API calls until you search)."
        )
        self.hubs_var = tk.StringVar(value="")
        self.detail_var = tk.StringVar(value="")

        self._build_layout()

        # Live-sync 3D map preview whenever inputs change
        self.mode_var.trace_add("write", lambda *_: self._on_inputs_changed(sync_cta=True))
        self.origin_var.trace_add("write", lambda *_: self._on_inputs_changed())
        self.dest_var.trace_add("write", lambda *_: self._on_inputs_changed())
        self.origin_radius_var.trace_add("write", lambda *_: self._on_inputs_changed())
        self.dest_radius_var.trace_add("write", lambda *_: self._on_inputs_changed())
        self.preference_var.trace_add("write", lambda *_: self._on_inputs_changed())
        self.banner_var.trace_add("write", lambda *_: self._sync_status_to_3d())
        self._on_inputs_changed(sync_cta=True)

        if BACKEND_URL and not self.use_mock_var.get():
            wake_date = date.today() + timedelta(days=10)
            threading.Thread(
                target=wake_backend_if_needed,
                kwargs={
                    "backend_url": BACKEND_URL,
                    "origin_city": DEFAULT_ORIGIN_CITY,
                    "destination_city": DEFAULT_DESTINATION_CITY,
                    "travel_date": wake_date,
                    "app_token": APP_CLIENT_TOKEN,
                },
                daemon=True,
            ).start()

    def _build_city_coord_map(self, loaded_cities: list[object]) -> dict[str, tuple[float, float, str, int]]:
        mapping = dict(CITY_COORDS)
        for city in loaded_cities:
            name = str(getattr(city, "name", "")).strip()
            if not name:
                continue
            lat = getattr(city, "lat", getattr(city, "latitude", None))
            lon = getattr(city, "lon", getattr(city, "lng", getattr(city, "longitude", None)))
            code = str(getattr(city, "code", "") or name[:3].upper())
            if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
                mapping[name.lower()] = (float(lat), float(lon), code, 2)
        return mapping

    def _safe_float(self, raw: str, fallback: float) -> float:
        try:
            return float(raw.strip())
        except Exception:
            return fallback

    def _on_inputs_changed(self, sync_cta: bool = False) -> None:
        if sync_cta:
            self._sync_cta_label()
        if hasattr(self, "map_3d"):
            self.map_3d.sync_trip(
                origin=self.origin_var.get(),
                dest=self.dest_var.get(),
                mode=self.mode_var.get(),
                origin_radius_km=self._safe_float(self.origin_radius_var.get(), float(DEFAULT_ORIGIN_RADIUS_KM)),
                dest_radius_km=self._safe_float(self.dest_radius_var.get(), float(DEFAULT_DEST_RADIUS_KM)),
                priority=self.preference_var.get(),
            )

    def _sync_status_to_3d(self) -> None:
        if hasattr(self, "map_3d"):
            self.map_3d.set_status_line(self.banner_var.get())

    def _sync_cta_label(self) -> None:
        m = self.mode_var.get()
        cta = "Find Trains" if m == "rail" else ("Find Flights" if m == "flight" else "Find Routes")
        self.cta_btn_var.set(cta)
        if not self._has_searched and hasattr(self, "results_table"):
            self.banner_var.set(f"Ready — click '{cta}' to search (no API calls until you search).")
            self.results_table.set_empty_message(
                f"No routes loaded yet.\nClick '{cta}' to view available routes."
            )

    def _on_map_pick_city(self, target: str, city_name: str) -> None:
        if target == "origin":
            self.origin_var.set(city_name)
        else:
            self.dest_var.set(city_name)

    def _on_map_mode_change(self, new_mode: str) -> None:
        if new_mode in {"rail", "all", "flight"}:
            self.mode_var.set(new_mode)

    def _on_select_route(self, route: RouteOption) -> None:
        self.detail_var.set(format_route_breakdown(route))
        if hasattr(self, "map_3d"):
            summary = f"#{route.rank} · ₹{route.total_cost_inr:,.0f} · {format_duration(route.total_duration_minutes)}"
            self.map_3d.set_result_route(route, summary=summary)

    def _apply_panel_layout(self) -> None:
        self.explore_container.grid_forget()
        self.results_container.grid_forget()
        self.empty_stage_frame.grid_forget()

        self.stage_frame.grid_columnconfigure(0, weight=0, uniform="")
        self.stage_frame.grid_columnconfigure(1, weight=0, uniform="")

        if self._show_map_panel and self._show_results_panel:
            self.stage_frame.grid_columnconfigure(0, weight=48, uniform="split")
            self.stage_frame.grid_columnconfigure(1, weight=52, uniform="split")
            self.explore_container.grid(row=0, column=0, sticky=tk.NSEW, padx=(0, 5))
            self.results_container.grid(row=0, column=1, sticky=tk.NSEW, padx=(5, 0))
            self.map_3d.set_active(True)
        elif self._show_map_panel:
            self.stage_frame.grid_columnconfigure(0, weight=1)
            self.explore_container.grid(row=0, column=0, sticky=tk.NSEW)
            self.map_3d.set_active(True)
        elif self._show_results_panel:
            self.stage_frame.grid_columnconfigure(0, weight=1)
            self.results_container.grid(row=0, column=0, sticky=tk.NSEW)
            self.map_3d.set_active(False)
        else:
            self.stage_frame.grid_columnconfigure(0, weight=1)
            self.empty_stage_frame.grid(row=0, column=0, sticky=tk.NSEW)
            self.map_3d.set_active(False)

        self.map_toggle_var.set("Hide Map" if self._show_map_panel else "Show Map")
        self.results_toggle_var.set("Hide Routes" if self._show_results_panel else "Show Routes")

    def _set_panel_visibility(
        self, show_map: bool | None = None, show_results: bool | None = None
    ) -> None:
        if show_map is not None:
            self._show_map_panel = show_map
        if show_results is not None:
            self._show_results_panel = show_results
        self._apply_panel_layout()

    def _toggle_map_panel(self) -> None:
        self._set_panel_visibility(show_map=not self._show_map_panel)

    def _toggle_results_panel(self) -> None:
        self._set_panel_visibility(show_results=not self._show_results_panel)

    def _configure_theme(self) -> None:
        style = ttk.Style(self.root)
        available = style.theme_names()
        if "clam" in available:
            style.theme_use("clam")
        elif sys.platform == "win32" and "vista" in available:
            style.theme_use("vista")

        p = THEMES[self._theme_name]
        base_font = _gui_font(11)
        bold_font = _gui_font(11, bold=True)
        sub_font = _gui_font(10)
        title_font = _gui_font(15, bold=True)

        self.root.configure(bg=p["bg"])
        style.configure(".", font=base_font, background=p["bg"], foreground=p["fg"])
        style.configure("TFrame", background=p["bg"])
        style.configure("Card.TFrame", background=p["surface"])
        style.configure("TLabel", background=p["bg"], foreground=p["fg"], font=base_font)
        style.configure("Muted.TLabel", background=p["bg"], foreground=p["muted"], font=sub_font)
        style.configure("Title.TLabel", font=title_font, background=p["bg"], foreground=p["fg"])
        style.configure("Banner.TLabel", font=bold_font, background=p["surface"], foreground=p["fg"])
        style.configure(
            "TLabelframe",
            background=p["surface"],
            foreground=p["fg"],
            bordercolor=p["border"],
            lightcolor=p["border"],
            darkcolor=p["border"],
        )
        style.configure("TLabelframe.Label", font=bold_font, background=p["surface"], foreground=p["fg"])
        style.configure("Card.TLabel", background=p["surface"], foreground=p["fg"], font=base_font)
        style.configure("CardSub.TLabel", background=p["surface"], foreground=p["muted"], font=sub_font)
        style.configure(
            "TSpinbox",
            font=base_font,
            fieldbackground=p["input_bg"],
            background=p["button_bg"],
            foreground=p["input_fg"],
            arrowcolor=p["fg"],
            bordercolor=p["border"],
        )
        style.configure("TCheckbutton", background=p["surface"], foreground=p["fg"], font=base_font)
        style.map("TCheckbutton", background=[("active", p["surface"])])
        style.configure(
            "Vertical.TScrollbar",
            background=p["button_bg"],
            troughcolor=p["bg"],
            arrowcolor=p["fg"],
            bordercolor=p["border"],
        )

    def _draw_brand_badge(self) -> None:
        if not hasattr(self, "brand_canvas"):
            return
        p = THEMES[self._theme_name]
        c = self.brand_canvas
        c.delete("all")
        c.configure(bg=p["bg"])
        _draw_rounded_rect(c, 1, 1, 35, 35, 10, p["surface"], p["accent"], border_width=1)
        c.create_polygon(18, 29, 11, 17, 18, 7, 25, 17, fill=p["accent"], outline="")
        c.create_oval(10, 7, 26, 22, fill=p["accent"], outline="")
        c.create_oval(14.5, 11, 21.5, 18, fill="#ffffff", outline="")

    def _draw_dock_chrome(self, _e: tk.Event[tk.Misc] | None = None) -> None:
        if not hasattr(self, "dock_canvas"):
            return
        p = THEMES[self._theme_name]
        c = self.dock_canvas
        c.configure(bg=p["bg"])
        self.dock_inner.update_idletasks()
        req_h = max(72, self.dock_inner.winfo_reqheight() + 24)
        if int(c["height"]) != req_h:
            c.configure(height=req_h)
        w = max(c.winfo_width(), 920)
        h = req_h
        c.delete("chrome")
        _draw_3d_card(
            c, 2, 2, w - 3, h - 6, 18,
            p["surface"], p["border"], p["card_shadow"], p["specular"],
            elevation=4, tags="chrome"
        )
        c.tag_lower("chrome")
        c.coords(self._dock_win_id, 16, 11)
        c.itemconfigure(self._dock_win_id, width=max(200, w - 32), height=max(40, h - 22))

    def _toggle_theme(self) -> None:
        self._theme_name = "light" if self._theme_name == "dark" else "dark"
        self.theme_btn_var.set("☀ Day" if self._theme_name == "dark" else "🌙 Night")
        self._configure_theme()
        p = THEMES[self._theme_name]
        for frame, key in self._themed_frames:
            frame.configure(bg=p[key])
        for lbl, bg_key, fg_key in self._themed_labels:
            lbl.configure(bg=p[bg_key], fg=p[fg_key])
        for btn in self._rounded_buttons:
            btn.apply_theme(p)
        for inp in self._rounded_inputs:
            inp.apply_theme(p)
        for entry in (self.date_entry, self.budget_entry):
            entry.configure(bg=p["input_bg"], fg=p["input_fg"], insertbackground=p["fg"])
        self.map_3d.apply_theme(p)
        self.results_table.apply_theme(p)
        self._draw_brand_badge()
        self._draw_dock_chrome()

    def _toggle_options(self) -> None:
        self._show_advanced = not self._show_advanced
        self.options_btn_var.set("Options ▲" if self._show_advanced else "Options ▾")
        if self._show_advanced:
            self.advanced_frame.pack(fill=tk.X, pady=(10, 0))
        else:
            self.advanced_frame.pack_forget()
        self.root.after_idle(self._draw_dock_chrome)

    def _build_layout(self) -> None:
        p = THEMES[self._theme_name]
        outer = tk.Frame(self.root, bg=p["bg"], padx=14, pady=10)
        outer.pack(fill=tk.BOTH, expand=True)
        self._themed_frames.append((outer, "bg"))

        # ── 1. Sleek Top Header Bar ──────────────────────────────────────────
        header = tk.Frame(outer, bg=p["bg"])
        header.pack(fill=tk.X, pady=(0, 8))
        self._themed_frames.append((header, "bg"))

        self.brand_canvas = tk.Canvas(header, width=36, height=36, bg=p["bg"], highlightthickness=0, bd=0)
        self.brand_canvas.pack(side=tk.LEFT, padx=(0, 10))
        self._draw_brand_badge()

        title_stack = tk.Frame(header, bg=p["bg"])
        title_stack.pack(side=tk.LEFT)
        self._themed_frames.append((title_stack, "bg"))
        title_lbl = tk.Label(
            title_stack, text="Sukhad Yatra · Pan-India Journey Optimizer",
            bg=p["bg"], fg=p["fg"], font=_gui_font(14, bold=True), anchor=tk.W
        )
        title_lbl.pack(anchor=tk.W)
        self._themed_labels.append((title_lbl, "bg", "fg"))

        sub_lbl = tk.Label(
            title_stack,
            text=(
                f"Train 0–{TRAIN_BOOKING_WINDOW_DAYS}d  ·  "
                f"Airways 0–{FLIGHT_BOOKING_WINDOW_DAYS}d  ·  "
                f"Bus + Auto ₹{LOCAL_TRANSFER_RATE_PER_KM:g}/km"
            ),
            bg=p["bg"], fg=p["muted"], font=_gui_font(9), anchor=tk.W
        )
        sub_lbl.pack(anchor=tk.W)
        self._themed_labels.append((sub_lbl, "bg", "muted"))

        theme_btn = RoundedButton(
            header,
            textvariable=self.theme_btn_var,
            command=self._toggle_theme,
            radius=12,
            padx=14,
            pady=6,
            palette=p,
            surface_key="bg",
        )
        theme_btn.pack(side=tk.RIGHT, padx=(8, 0))
        self._rounded_buttons.append(theme_btn)

        results_toggle_btn = RoundedButton(
            header,
            textvariable=self.results_toggle_var,
            command=self._toggle_results_panel,
            radius=12,
            padx=12,
            pady=6,
            palette=p,
            surface_key="bg",
        )
        results_toggle_btn.pack(side=tk.RIGHT, padx=(8, 0))
        self._rounded_buttons.append(results_toggle_btn)

        map_toggle_btn = RoundedButton(
            header,
            textvariable=self.map_toggle_var,
            command=self._toggle_map_panel,
            radius=12,
            padx=12,
            pady=6,
            palette=p,
            surface_key="bg",
        )
        map_toggle_btn.pack(side=tk.RIGHT, padx=(8, 0))
        self._rounded_buttons.append(map_toggle_btn)

        # ── 2. Main Stage (Side-by-side: Left Map | Right Routes) ────────────
        self.stage_frame = tk.Frame(outer, bg=p["bg"])
        self.stage_frame.pack(fill=tk.BOTH, expand=True, pady=(0, 8))
        self.stage_frame.grid_rowconfigure(0, weight=1)
        self._themed_frames.append((self.stage_frame, "bg"))

        # Left Panel: Interactive 3D Corridor Map (with close button)
        self.explore_container = tk.Frame(
            self.stage_frame, bg=p["border"], padx=1, pady=1
        )
        self._themed_frames.append((self.explore_container, "border"))

        map_bar = tk.Frame(self.explore_container, bg=p["surface_alt"], padx=10, pady=5)
        map_bar.pack(fill=tk.X)
        self._themed_frames.append((map_bar, "surface_alt"))
        map_bar_lbl = tk.Label(
            map_bar, text="🗺 Corridor Map",
            bg=p["surface_alt"], fg=p["fg"], font=_gui_font(10, bold=True), anchor=tk.W
        )
        map_bar_lbl.pack(side=tk.LEFT)
        self._themed_labels.append((map_bar_lbl, "surface_alt", "fg"))
        close_map_btn = RoundedButton(
            map_bar,
            text="× Close",
            command=lambda: self._set_panel_visibility(show_map=False),
            radius=8,
            padx=8,
            pady=2,
            font=_gui_font(9, bold=True),
            palette=p,
            surface_key="surface_alt",
        )
        close_map_btn.pack(side=tk.RIGHT)
        self._rounded_buttons.append(close_map_btn)

        self.map_3d = IndiaMap3DCanvas(
            self.explore_container,
            palette=p,
            city_coords=self._city_coords,
            on_pick_city=self._on_map_pick_city,
            on_mode_change=self._on_map_mode_change,
            on_open_results=lambda: self._set_panel_visibility(show_results=True),
        )
        self.map_3d.pack(fill=tk.BOTH, expand=True)

        # Right Panel: Routes & Breakdowns (empty initially, with close button)
        self.results_container = tk.Frame(
            self.stage_frame, bg=p["border"], padx=1, pady=1
        )
        self._themed_frames.append((self.results_container, "border"))

        results_inner = tk.Frame(self.results_container, bg=p["surface"])
        results_inner.pack(fill=tk.BOTH, expand=True)
        self._themed_frames.append((results_inner, "surface"))

        res_bar = tk.Frame(results_inner, bg=p["surface_alt"], padx=10, pady=5)
        res_bar.pack(fill=tk.X)
        self._themed_frames.append((res_bar, "surface_alt"))
        res_bar_lbl = tk.Label(
            res_bar, text="📋 Available Routes",
            bg=p["surface_alt"], fg=p["fg"], font=_gui_font(10, bold=True), anchor=tk.W
        )
        res_bar_lbl.pack(side=tk.LEFT)
        self._themed_labels.append((res_bar_lbl, "surface_alt", "fg"))
        close_res_btn = RoundedButton(
            res_bar,
            text="× Close",
            command=lambda: self._set_panel_visibility(show_results=False),
            radius=8,
            padx=8,
            pady=2,
            font=_gui_font(9, bold=True),
            palette=p,
            surface_key="surface_alt",
        )
        close_res_btn.pack(side=tk.RIGHT)
        self._rounded_buttons.append(close_res_btn)

        summary = tk.Frame(results_inner, bg=p["surface"], padx=10, pady=8)
        summary.pack(fill=tk.X)
        self._themed_frames.append((summary, "surface"))
        banner_lbl = tk.Label(
            summary,
            textvariable=self.banner_var,
            bg=p["surface"],
            fg=p["fg"],
            font=_gui_font(10, bold=True),
            anchor=tk.W,
            justify=tk.LEFT,
            wraplength=560,
        )
        banner_lbl.pack(fill=tk.X, anchor=tk.W)
        self._themed_labels.append((banner_lbl, "surface", "fg"))
        hubs_lbl = tk.Label(
            summary,
            textvariable=self.hubs_var,
            bg=p["surface"],
            fg=p["muted"],
            font=_gui_font(9),
            anchor=tk.W,
            justify=tk.LEFT,
            wraplength=560,
        )
        hubs_lbl.pack(fill=tk.X, anchor=tk.W, pady=(2, 0))
        self._themed_labels.append((hubs_lbl, "surface", "muted"))

        sep_res = tk.Frame(results_inner, bg=p["border"], height=1)
        sep_res.pack(fill=tk.X)
        self._themed_frames.append((sep_res, "border"))

        self.results_table = ResultsTable(
            results_inner, palette=p, on_select_route=self._on_select_route
        )
        self.results_table.pack(fill=tk.BOTH, expand=True)
        self.results_table.render_routes([])

        # Empty-state panel when both map & routes are closed
        self.empty_stage_frame = tk.Frame(self.stage_frame, bg=p["surface"], padx=24, pady=24)
        self._themed_frames.append((self.empty_stage_frame, "surface"))
        empty_box = tk.Frame(self.empty_stage_frame, bg=p["surface"])
        empty_box.place(relx=0.5, rely=0.5, anchor=tk.CENTER)
        self._themed_frames.append((empty_box, "surface"))
        empty_lbl = tk.Label(
            empty_box,
            text="Both panels are hidden.",
            bg=p["surface"],
            fg=p["muted"],
            font=_gui_font(12, bold=True),
        )
        empty_lbl.pack(pady=(0, 12))
        self._themed_labels.append((empty_lbl, "surface", "muted"))
        empty_btns = tk.Frame(empty_box, bg=p["surface"])
        empty_btns.pack()
        self._themed_frames.append((empty_btns, "surface"))
        reopen_map_btn = RoundedButton(
            empty_btns,
            text="Show Map",
            command=lambda: self._set_panel_visibility(show_map=True),
            radius=10,
            padx=14,
            pady=6,
            palette=p,
            surface_key="surface",
        )
        reopen_map_btn.pack(side=tk.LEFT, padx=6)
        self._rounded_buttons.append(reopen_map_btn)
        reopen_res_btn = RoundedButton(
            empty_btns,
            text="Show Routes",
            command=lambda: self._set_panel_visibility(show_results=True),
            radius=10,
            padx=14,
            pady=6,
            accent=True,
            palette=p,
            surface_key="surface",
        )
        reopen_res_btn.pack(side=tk.LEFT, padx=6)
        self._rounded_buttons.append(reopen_res_btn)

        self._apply_panel_layout()

        # ── 3. Floating 3D Elevated Command Dock ─────────────────────────────
        self.dock_canvas = tk.Canvas(outer, bg=p["bg"], highlightthickness=0, bd=0, height=82)
        self.dock_canvas.pack(fill=tk.X)

        self.dock_inner = tk.Frame(self.dock_canvas, bg=p["surface"])
        self._themed_frames.append((self.dock_inner, "surface"))
        self._dock_win_id = self.dock_canvas.create_window(16, 11, anchor=tk.NW, window=self.dock_inner)
        self.dock_canvas.bind("<Configure>", self._draw_dock_chrome)

        main_row = tk.Frame(self.dock_inner, bg=p["surface"])
        main_row.pack(fill=tk.X)
        self._themed_frames.append((main_row, "surface"))

        def _dock_lbl(parent: tk.Misc, text: str, pad_left: int = 0) -> None:
            l = tk.Label(parent, text=text, bg=p["surface"], fg=p["muted"], font=_gui_font(9, bold=True))
            l.pack(side=tk.LEFT, padx=(pad_left, 4))
            self._themed_labels.append((l, "surface", "muted"))

        # Pack right-side action buttons FIRST so they are never clipped on narrower windows
        search_btn = RoundedButton(
            main_row,
            textvariable=self.cta_btn_var,
            command=self.run_search,
            radius=14,
            padx=18,
            pady=7,
            font=_gui_font(11, bold=True),
            accent=True,
            palette=p,
            surface_key="surface",
        )
        search_btn.pack(side=tk.RIGHT, padx=(6, 0))
        self._rounded_buttons.append(search_btn)

        opt_btn = RoundedButton(
            main_row,
            textvariable=self.options_btn_var,
            command=self._toggle_options,
            radius=12,
            padx=10,
            pady=6,
            palette=p,
            surface_key="surface",
        )
        opt_btn.pack(side=tk.RIGHT, padx=(6, 0))
        self._rounded_buttons.append(opt_btn)

        _dock_lbl(main_row, "FROM")
        self.origin_input = CityAutocompleteEntry(
            main_row, textvariable=self.origin_var, cities=self.cities, palette=p, width=11
        )
        self.origin_input.pack(side=tk.LEFT)
        self._rounded_inputs.append(self.origin_input)

        swap_btn = RoundedButton(
            main_row,
            text="⇄",
            command=self._swap_cities,
            radius=12,
            padx=8,
            pady=6,
            palette=p,
            surface_key="surface",
        )
        swap_btn.pack(side=tk.LEFT, padx=5)
        self._rounded_buttons.append(swap_btn)

        _dock_lbl(main_row, "TO")
        self.dest_input = CityAutocompleteEntry(
            main_row, textvariable=self.dest_var, cities=self.cities, palette=p, width=11
        )
        self.dest_input.pack(side=tk.LEFT)
        self._rounded_inputs.append(self.dest_input)

        _dock_lbl(main_row, "DATE", pad_left=8)
        self.date_box_frame = RoundedInputBox(main_row, palette=p, radius=12, padx=8, pady=7)
        self.date_box_frame.pack(side=tk.LEFT)
        self.date_entry = tk.Entry(
            self.date_box_frame.inner,
            textvariable=self.date_var,
            width=10,
            relief=tk.FLAT,
            bd=0,
            highlightthickness=0,
            bg=p["input_bg"],
            fg=p["input_fg"],
            insertbackground=p["fg"],
            font=_gui_font(11),
        )
        self.date_entry.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.date_box_frame._sync_size()
        self.date_entry.bind("<FocusIn>", lambda _e: self.date_box_frame.set_focused(True))
        self.date_entry.bind("<FocusOut>", lambda _e: self.date_box_frame.set_focused(False))
        self._rounded_inputs.append(self.date_box_frame)

        cal_btn = RoundedButton(
            main_row,
            text="📅",
            command=self._open_calendar,
            radius=12,
            padx=7,
            pady=6,
            palette=p,
            surface_key="surface",
        )
        cal_btn.pack(side=tk.LEFT, padx=(4, 0))
        self._rounded_buttons.append(cal_btn)

        _dock_lbl(main_row, "MODE", pad_left=8)
        mode_dd = RoundedDropdown(
            main_row,
            textvariable=self.mode_var,
            values=["rail", "all", "flight"],
            palette=p,
            width_chars=5,
            padx=8,
            pady=7,
        )
        mode_dd.pack(side=tk.LEFT)
        self._rounded_inputs.append(mode_dd)

        _dock_lbl(main_row, "CLASS", pad_left=8)
        class_dd = RoundedDropdown(
            main_row,
            textvariable=self.class_var,
            values=[
                "SL+3AC",
                "SL+3AC+2AC",
                "Auto (Best 1)",
                "3A",
                "SL",
                "3E",
                "2A",
                "1A",
                "CC",
                "EC",
                "2S",
            ],
            palette=p,
            width_chars=8,
            padx=8,
            pady=7,
        )
        class_dd.pack(side=tk.LEFT)
        self._rounded_inputs.append(class_dd)

        # Collapsible Advanced Options Row (hidden on initial view)
        self.advanced_frame = tk.Frame(self.dock_inner, bg=p["surface"])
        self._themed_frames.append((self.advanced_frame, "surface"))
        for label, offset in (("+1d", 1), ("+15d", 15), ("+45d", 45), ("+90d (Air)", 90)):
            qbtn = RoundedButton(
                self.advanced_frame,
                text=label,
                command=lambda d=offset: self._set_days_ahead(d),
                radius=10,
                padx=10,
                pady=5,
                palette=p,
                surface_key="surface",
            )
            qbtn.pack(side=tk.LEFT, padx=(0, 6))
            self._rounded_buttons.append(qbtn)

        _dock_lbl(self.advanced_frame, "Orig km:", pad_left=10)
        ttk.Spinbox(
            self.advanced_frame,
            from_=10,
            to=300,
            increment=10,
            textvariable=self.origin_radius_var,
            width=6,
        ).pack(side=tk.LEFT)

        _dock_lbl(self.advanced_frame, "Dest km:", pad_left=10)
        ttk.Spinbox(
            self.advanced_frame,
            from_=10,
            to=300,
            increment=10,
            textvariable=self.dest_radius_var,
            width=6,
        ).pack(side=tk.LEFT)

        _dock_lbl(self.advanced_frame, "Priority:", pad_left=12)
        pref_dd = RoundedDropdown(
            self.advanced_frame,
            textvariable=self.preference_var,
            values=["balanced", "cheapest", "fastest", "reliable"],
            palette=p,
            width_chars=9,
            pady=5,
        )
        pref_dd.pack(side=tk.LEFT)
        self._rounded_inputs.append(pref_dd)

        _dock_lbl(self.advanced_frame, "Max ₹:", pad_left=12)
        budget_box = RoundedInputBox(self.advanced_frame, palette=p, radius=10, padx=9, pady=5)
        budget_box.pack(side=tk.LEFT)
        self.budget_entry = tk.Entry(
            budget_box.inner,
            textvariable=self.budget_var,
            width=8,
            relief=tk.FLAT,
            bd=0,
            highlightthickness=0,
            bg=p["input_bg"],
            fg=p["input_fg"],
            insertbackground=p["fg"],
            font=_gui_font(11),
        )
        self.budget_entry.pack(side=tk.LEFT)
        budget_box._sync_size()
        self.budget_entry.bind("<FocusIn>", lambda _e: budget_box.set_focused(True))
        self.budget_entry.bind("<FocusOut>", lambda _e: budget_box.set_focused(False))
        self._rounded_inputs.append(budget_box)

        ttk.Checkbutton(
            self.advanced_frame, text="Mock", variable=self.use_mock_var
        ).pack(side=tk.RIGHT)

        self.root.after_idle(self._draw_dock_chrome)

    def _open_calendar(self) -> None:
        try:
            current = date.fromisoformat(self.date_var.get().strip())
        except ValueError:
            current = date.today() + timedelta(days=10)
        CalendarDialog(
            parent=self.root,
            initial_date=current,
            palette=THEMES[self._theme_name],
            on_select=lambda d: self.date_var.set(d.isoformat()),
        )

    def _swap_cities(self) -> None:
        orig, dest = self.origin_var.get(), self.dest_var.get()
        self.origin_var.set(dest)
        self.dest_var.set(orig)
        if hasattr(self, "map_3d"):
            self.map_3d.trigger_swap_pulse()

    def _set_days_ahead(self, days: int) -> None:
        self.date_var.set((date.today() + timedelta(days=days)).isoformat())

    def run_search(self, show_error_dialog: bool = True) -> None:
        """Validate inputs and run search in a background thread (10 nearest first, up to 20)."""
        try:
            travel_date = date.fromisoformat(self.date_var.get().strip())
            origin_radius = float(self.origin_radius_var.get().strip())
            dest_radius = float(self.dest_radius_var.get().strip())
            raw_budget = self.budget_var.get().strip()
            max_budget = float(raw_budget) if raw_budget else None
        except ValueError as exc:
            if show_error_dialog:
                messagebox.showerror("Invalid Input", f"Please check your date or numbers:\n{exc}")
            return

        mode_val = self.mode_var.get()
        mode_filter: TransportMode | None = None if mode_val == "all" else mode_val  # type: ignore[assignment]
        days_ahead = (travel_date - date.today()).days
        if mode_val in {"rail", "all"} and days_ahead > TRAIN_BOOKING_WINDOW_DAYS:
            if show_error_dialog:
                if mode_val == "rail":
                    msg = (
                        f"The selected date ({travel_date.isoformat()}) is {days_ahead} days away, "
                        f"which exceeds the {TRAIN_BOOKING_WINDOW_DAYS}-day IRCTC advance booking window.\n\n"
                        "Please choose a date within 60 days or switch Mode to 'flight' / 'all'."
                    )
                else:
                    msg = (
                        f"The selected date ({travel_date.isoformat()}) is {days_ahead} days away, "
                        f"which exceeds the {TRAIN_BOOKING_WINDOW_DAYS}-day IRCTC advance booking window.\n\n"
                        "Trains will be skipped for this search; checking flights only (180-day window)."
                    )
                messagebox.showwarning("Booking Window Exceeded", msg)
            if mode_val == "rail":
                self.banner_var.set(
                    f"Date exceeds {TRAIN_BOOKING_WINDOW_DAYS}-day IRCTC booking window ({days_ahead}d ahead)."
                )
                return
        pref: PreferenceMode = self.preference_var.get()  # type: ignore[assignment]
        use_mock = self.use_mock_var.get()
        origin_city = self.origin_var.get().strip()
        dest_city = self.dest_var.get().strip()
        pref_classes, max_classes, strict_classes = parse_class_choice(self.class_var.get())

        self._search_gen += 1
        gen = self._search_gen
        self._has_searched = True
        if not self._show_results_panel:
            self._set_panel_visibility(show_results=True)
        self.banner_var.set("Searching nearest stations and schedules...")

        def _worker() -> None:
            try:
                if BACKEND_URL and not use_mock:
                    result = fetch_routes_from_backend(
                        backend_url=BACKEND_URL,
                        origin_city=origin_city,
                        destination_city=dest_city,
                        travel_date=travel_date,
                        origin_radius_km=origin_radius,
                        dest_radius_km=dest_radius,
                        preference=pref,
                        mode_filter=mode_filter,
                        max_budget_inr=max_budget,
                        preferred_classes=pref_classes,
                        max_classes_per_train=max_classes,
                        strict_classes=strict_classes,
                        max_rail_pairs=MAX_RAIL_PAIRS,
                        max_trains_total=MAX_TRAINS_TOTAL,
                        use_mock=use_mock,
                        app_token=APP_CLIENT_TOKEN,
                        on_retry=lambda nxt, total: self.root.after(
                            0,
                            lambda n=nxt, t=total: (
                                self.banner_var.set(
                                    f"Backend waking up / connection hiccup — retrying ({n}/{t})..."
                                )
                                if gen == self._search_gen
                                else None
                            ),
                        ),
                    )
                else:
                    result = optimize_routes(
                        origin_city=origin_city,
                        destination_city=dest_city,
                        travel_date=travel_date,
                        origin_radius_km=origin_radius,
                        dest_radius_km=dest_radius,
                        preference=pref,
                        mode_filter=mode_filter,
                        max_budget_inr=max_budget,
                        max_rail_pairs=MAX_RAIL_PAIRS,
                        max_trains_total=MAX_TRAINS_TOTAL,
                        preferred_classes=pref_classes,
                        max_classes_per_train=max_classes,
                        strict_classes=strict_classes,
                        train_provider=get_train_provider(force_mock=use_mock),
                        flight_provider=get_flight_provider(force_mock=use_mock),
                    )
            except (ValueError, RuntimeError) as exc:
                self.root.after(0, self._handle_error, gen, exc, show_error_dialog)
                return

            self.root.after(
                0, self._render_result, result, travel_date, origin_radius, dest_radius, gen
            )

        threading.Thread(target=_worker, daemon=True).start()

    def _handle_error(self, gen: int, exc: Exception, show_error_dialog: bool) -> None:
        if gen != self._search_gen:
            return
        self.banner_var.set(f"Search unavailable: {exc}")
        self.detail_var.set(str(exc))
        if show_error_dialog:
            messagebox.showerror("Search Error", str(exc))

    def _render_result(
        self,
        result: OptimizationResult,
        travel_date: date,
        origin_radius: float,
        dest_radius: float,
        gen: int | None = None,
    ) -> None:
        if gen is not None and gen != self._search_gen:
            return
        self.results_table.clear()

        orig_codes = ", ".join(
            f"{h.code} ({h.distance_from_origin_km:.0f}km)"
            for h in result.included_origin_hubs[:7]
        )
        dest_codes = ", ".join(
            f"{h.code} ({h.distance_from_destination_km:.0f}km)"
            for h in result.included_dest_hubs[:7]
        )
        outside = ", ".join(
            f"{h.code} ({h.distance_from_destination_km:.0f}km)"
            for h in result.excluded_dest_hubs[:3]
        )
        hub_text = (
            f"Origin hubs (≤{origin_radius:g}km): {orig_codes or 'None'}   |   "
            f"Dest hubs (≤{dest_radius:g}km): {dest_codes or 'None'}"
        )
        if outside:
            hub_text += f"   |   Nearest outside dest radius: {outside}"
        if result.warnings:
            hub_text += f"\nNotice: {' '.join(result.warnings)}"
        self.hubs_var.set(hub_text)

        if not result.routes:
            self.banner_var.set(
                f"{result.origin_city.name} → {result.destination_city.name} on {travel_date.isoformat()} "
                f"(+{result.days_ahead}d): No matching routes found."
            )
            self.map_3d.set_result_routes([], selected=None, summary="No matching routes found")
            self.results_table.set_empty_message("No matching routes found.")
            self.results_table.render_routes([])
            self._set_panel_visibility(show_results=True)
            return

        best = result.routes[0]
        if best.transfer_hub is not None and best.connecting_leg is not None:
            via_str = f"→{best.transfer_hub.code}→{best.dest_hub.code} via {best.transit_leg.service_id}+{best.connecting_leg.service_id}"
            avail_str = f"{best.transit_leg.availability.raw_label} / {best.connecting_leg.availability.raw_label}"
        else:
            via_str = f"→ {best.dest_hub.code} via {best.transit_leg.service_id}"
            avail_str = f"{best.transit_leg.cabin_or_class}, {best.transit_leg.availability.raw_label}"
        self.banner_var.set(
            f"Best Match (#1): {best.origin_hub.code} {via_str} ({avail_str}) · "
            f"₹{best.total_cost_inr:,.0f} · {format_duration(best.total_duration_minutes)} total   "
            f"[{len(result.routes)} routes found for +{result.days_ahead}d]"
        )

        self.results_table.render_routes(result.routes)
        self.detail_var.set(format_route_breakdown(best))
        self.map_3d.set_result_routes(
            result.routes,
            selected=best,
            summary=f"Best #{best.rank}: ₹{best.total_cost_inr:,.0f} · {format_duration(best.total_duration_minutes)} ({len(result.routes)} routes)",
        )
        self._set_panel_visibility(show_results=True)


def main() -> int:
    """Launch the interactive 3D desktop GUI."""
    _enable_windows_hidpi()
    root = tk.Tk()
    JourneyOptimizerApp(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
