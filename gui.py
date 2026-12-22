"""Native desktop GUI for the Pan-India Multi-Modal Journey Optimizer (Windows-ready)."""

from __future__ import annotations

import calendar
import ctypes
import json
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


def wake_backend_if_needed(
    backend_url: str,
    cooldown_seconds: int = BACKEND_WAKE_COOLDOWN_SECONDS,
    state_path: Path = BACKEND_STATE_PATH,
    now_ts: float | None = None,
    client: httpx.Client | None = None,
) -> bool:
    """Silently ping GET {backend_url}/health if last call was >= 15 mins ago."""
    base = backend_url.strip().rstrip("/")
    if not base:
        return False
    now = time.time() if now_ts is None else now_ts
    if not should_wake_backend(now_ts=now, cooldown_seconds=cooldown_seconds, state_path=state_path):
        return False

    url = f"{base}/health"
    try:
        if client is not None:
            resp = client.get(url, timeout=60.0)
        else:
            resp = httpx.get(url, timeout=60.0)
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
    client: httpx.Client | None = None,
) -> OptimizationResult:
    """Call POST {backend_url}/api/optimize and deserialize the OptimizationResult."""
    url = f"{backend_url.rstrip('/')}/api/optimize"
    headers: dict[str, str] = {"Content-Type": "application/json"}
    if app_token.strip():
        headers["X-App-Token"] = app_token.strip()
    payload: dict[str, object] = {
        "origin_city": origin_city,
        "destination_city": destination_city,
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
    }
    try:
        if client is not None:
            resp = client.post(url, json=payload, headers=headers, timeout=45.0)
        else:
            resp = httpx.post(url, json=payload, headers=headers, timeout=45.0)
    except httpx.HTTPError as exc:
        raise RuntimeError(f"Could not reach backend server: {exc}") from exc

    if resp.status_code >= 400:
        record_backend_call_ts()
        detail = ""
        try:
            detail = str(resp.json().get("detail") or "")
        except Exception:
            detail = resp.text[:200]
        raise RuntimeError(f"Backend error (HTTP {resp.status_code}): {detail or resp.reason_phrase}")

    record_backend_call_ts()
    return OptimizationResult.model_validate(resp.json())


def format_duration(minutes: int) -> str:
    """Format duration in minutes as 'Xh Ym'."""
    hours, rem = divmod(minutes, 60)
    if hours == 0:
        return f"{rem}m"
    return f"{hours}h {rem:02d}m"


def status_tag_for(status: AvailabilityStatus) -> str:
    """Map availability status to a Treeview row color tag."""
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


THEMES: dict[str, dict[str, str]] = {
    "dark": {
        "bg": "#0f172a",
        "surface": "#1e293b",
        "surface_alt": "#263348",
        "border": "#334155",
        "fg": "#f1f5f9",
        "muted": "#94a3b8",
        "price_fg": "#38bdf8",
        "hover_bg": "#243146",
        "input_bg": "#0f172a",
        "input_fg": "#f8fafc",
        "button_bg": "#334155",
        "button_active": "#475569",
        "accent": "#2563eb",
        "accent_active": "#1d4ed8",
        "accent_fg": "#ffffff",
        "select_bg": "#1d4ed8",
        "select_fg": "#ffffff",
        "avl_bg": "#064e3b",
        "avl_fg": "#6ee7b7",
        "warn_bg": "#451a03",
        "warn_fg": "#fcd34d",
        "danger_bg": "#450a0a",
        "danger_fg": "#fca5a5",
        "regret_bg": "#7f1d1d",
        "regret_fg": "#ffffff",
        "today_bg": "#1e3a8a",
    },
    "light": {
        "bg": "#f1f5f9",
        "surface": "#ffffff",
        "surface_alt": "#e2e8f0",
        "border": "#cbd5e1",
        "fg": "#0f172a",
        "muted": "#475569",
        "price_fg": "#1d4ed8",
        "hover_bg": "#f8fafc",
        "input_bg": "#ffffff",
        "input_fg": "#0f172a",
        "button_bg": "#e2e8f0",
        "button_active": "#cbd5e1",
        "accent": "#2563eb",
        "accent_active": "#1d4ed8",
        "accent_fg": "#ffffff",
        "select_bg": "#2563eb",
        "select_fg": "#ffffff",
        "avl_bg": "#dcfce7",
        "avl_fg": "#166534",
        "warn_bg": "#fef3c7",
        "warn_fg": "#92400e",
        "danger_bg": "#fee2e2",
        "danger_fg": "#991b1b",
        "regret_bg": "#b91c1c",
        "regret_fg": "#ffffff",
        "today_bg": "#dbeafe",
    },
}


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
) -> None:
    """Draw a crisp rounded rectangle with true 90-degree corner arcs on a Tkinter Canvas."""
    r = min(radius, max(2, (min(x2 - x1, y2 - y1)) // 2))
    kw: dict[str, str] = {"tags": tags} if tags else {}
    # Fill interior cleanly (no circle outlines)
    canvas.create_oval(x1, y1, x1 + 2 * r, y1 + 2 * r, fill=fill, outline="", **kw)
    canvas.create_oval(x2 - 2 * r, y1, x2, y1 + 2 * r, fill=fill, outline="", **kw)
    canvas.create_oval(x1, y2 - 2 * r, x1 + 2 * r, y2, fill=fill, outline="", **kw)
    canvas.create_oval(x2 - 2 * r, y2 - 2 * r, x2, y2, fill=fill, outline="", **kw)
    canvas.create_rectangle(x1 + r, y1, x2 - r, y2, fill=fill, outline="", **kw)
    canvas.create_rectangle(x1, y1 + r, x2, y2 - r, fill=fill, outline="", **kw)
    # Outer border arcs + straight edges only
    canvas.create_arc(x1, y1, x1 + 2 * r, y1 + 2 * r, start=90, extent=90, style=tk.ARC, outline=border, **kw)
    canvas.create_arc(x2 - 2 * r, y1, x2, y1 + 2 * r, start=0, extent=90, style=tk.ARC, outline=border, **kw)
    canvas.create_arc(x1, y2 - 2 * r, x1 + 2 * r, y2, start=180, extent=90, style=tk.ARC, outline=border, **kw)
    canvas.create_arc(x2 - 2 * r, y2 - 2 * r, x2, y2, start=270, extent=90, style=tk.ARC, outline=border, **kw)
    canvas.create_line(x1 + r, y1, x2 - r, y1, fill=border, **kw)
    canvas.create_line(x1 + r, y2, x2 - r, y2, fill=border, **kw)
    canvas.create_line(x1, y1 + r, x1, y2 - r, fill=border, **kw)
    canvas.create_line(x2, y1 + r, x2, y2 - r, fill=border, **kw)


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

    return {
        "rank": f"#{route.rank}",
        "corridor": corridor,
        "price_time": price_time,
        "train_lines": train_lines,
        "avail_pills": avail_pills,
        "breakdown_lines": breakdown_lines,
    }


class RoundedButton(tk.Canvas):
    """Canvas-drawn rounded pill/card button with generous padding and theme support."""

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
        self._font = font or _gui_font(12, bold=accent)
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
        w = max(36, f.measure(txt) + self._padx * 2)
        h = max(34, f.metrics("linespace") + self._pady * 2)
        self.configure(width=w, height=h, bg=self._palette[self._surface_key])
        self._redraw()

    def _redraw(self) -> None:
        self.delete("all")
        p = self._palette
        self.configure(bg=p[self._surface_key])
        w = max(self.winfo_width(), int(self["width"]))
        h = max(self.winfo_height(), int(self["height"]))

        if self._accent:
            fill = p["accent_active"] if (self._hovered or self._pressed) else p["accent"]
            fg = p["accent_fg"]
            border = p["accent"]
        else:
            fill = p["button_active"] if (self._hovered or self._pressed) else p["button_bg"]
            fg = p["fg"]
            border = p["border"]

        y1, y2 = (2, h - 1) if self._pressed else (1, h - 2)
        _draw_rounded_rect(self, 1, y1, w - 2, y2, self._radius, fill, border)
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
    """Canvas-drawn rounded container for borderless text entries."""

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
        w = max(80, self.inner.winfo_reqwidth() + self._padx * 2)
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
        border = p["accent"] if self._focused else p["border"]
        _draw_rounded_rect(self, 1, 1, w - 2, h - 2, self._radius, p["input_bg"], border, tags="bg_shape")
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
        self._font = _gui_font(12)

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
        border = p["accent"] if self._hovered else p["border"]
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
        self._popup.configure(bg=p["border"], padx=1, pady=1)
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
        super().__init__(parent, palette=palette, radius=12, padx=12, pady=7)
        self._var = textvariable
        self._cities = cities
        self._popup: tk.Toplevel | None = None
        self._listbox: tk.Listbox | None = None
        self._close_job: str | None = None

        font = _gui_font(12)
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
            padx=4,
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
            self._popup.configure(bg=p["border"], padx=1, pady=1)
            font = _gui_font(12)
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
        y = self.winfo_rooty() + self.winfo_height() + 3
        w = max(self.winfo_width(), 220)
        h = self._listbox.winfo_reqheight() + 4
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
        if self._popup is None or self._popup.winfo_exists() is False:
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


class ResultsTable(ttk.Frame):
    """Padded multi-line scrollable route table with inline corridor click breakdowns."""

    def __init__(self, parent: tk.Misc, palette: dict[str, str]) -> None:
        super().__init__(parent)
        self._palette = palette
        self._routes: list[RouteOption] = []
        self._expanded_ranks: set[int] = set()
        self._row_controls: dict[int, tuple[tk.Frame, tk.Label]] = {}

        self._header_frame = tk.Frame(self, bg=palette["surface_alt"], padx=12, pady=10)
        self._header_frame.pack(fill=tk.X)
        self._header_labels: list[tk.Label] = []
        col_specs = [
            (0, "S.No.", 58, 0, tk.W),
            (1, "Corridor · Price & Time", 250, 0, tk.W),
            (2, "Train / Service", 0, 1, tk.W),
            (3, "Class & Availability", 220, 0, tk.E),
        ]
        for col_idx, title, min_w, weight, anchor in col_specs:
            self._header_frame.grid_columnconfigure(col_idx, minsize=min_w, weight=weight)
            lbl = tk.Label(
                self._header_frame,
                text=title,
                bg=palette["surface_alt"],
                fg=palette["fg"],
                font=_gui_font(11, bold=True),
                anchor=anchor,
                padx=8,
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
                text="No matching routes to display.",
                bg=p["surface"],
                fg=p["muted"],
                font=_gui_font(12),
                pady=28,
            )
            lbl.pack(fill=tk.X)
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

        row_wrap = tk.Frame(self._inner, bg=row_bg, padx=12, pady=12)
        row_wrap.pack(fill=tk.X)
        row_wrap.grid_columnconfigure(0, minsize=58, weight=0)
        row_wrap.grid_columnconfigure(1, minsize=250, weight=0)
        row_wrap.grid_columnconfigure(2, weight=1)
        row_wrap.grid_columnconfigure(3, minsize=220, weight=0)

        # Col 0: S.No.
        sno_lbl = tk.Label(
            row_wrap,
            text=str(data["rank"]),
            bg=row_bg,
            fg=p["fg"],
            font=_gui_font(13, bold=True),
            anchor=tk.NW,
            padx=8,
            pady=2,
        )
        sno_lbl.grid(row=0, column=0, sticky=tk.NSEW)

        # Col 1: Corridor + prominent Total Price & Time
        corr_box = tk.Frame(row_wrap, bg=row_bg, padx=8, pady=2)
        corr_box.grid(row=0, column=1, sticky=tk.NSEW)
        tk.Label(
            corr_box,
            text=str(data["corridor"]),
            bg=row_bg,
            fg=p["fg"],
            font=_gui_font(12, bold=True),
            anchor=tk.W,
        ).pack(anchor=tk.W)
        tk.Label(
            corr_box,
            text=str(data["price_time"]),
            bg=row_bg,
            fg=p["price_fg"],
            font=_gui_font(13, bold=True),
            anchor=tk.W,
            pady=2,
        ).pack(anchor=tk.W)
        corr_hint = tk.Label(
            corr_box,
            text="Hide breakdown ▲" if is_open else "Click row for breakdown ▾",
            bg=row_bg,
            fg=p["muted"],
            font=_gui_font(10),
            anchor=tk.W,
        )
        corr_hint.pack(anchor=tk.W)

        # Col 2: Train(s) / Service (2-step journeys show both trains on separate lines under 1 S.No.)
        svc_box = tk.Frame(row_wrap, bg=row_bg, padx=10, pady=2)
        svc_box.grid(row=0, column=2, sticky=tk.NSEW)
        for line_text, is_muted in data["train_lines"]:  # type: ignore[attr-defined]
            tk.Label(
                svc_box,
                text=str(line_text),
                bg=row_bg,
                fg=p["muted"] if is_muted else p["fg"],
                font=_gui_font(11 if is_muted else 12, bold=not is_muted),
                anchor=tk.W,
                justify=tk.LEFT,
                wraplength=560,
            ).pack(anchor=tk.W, pady=1)

        # Col 3: Class & Availability pills
        avail_box = tk.Frame(row_wrap, bg=row_bg, padx=8, pady=2)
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
                avail_box,
                text=str(pill_text),
                bg=pill_bg,
                fg=pill_fg,
                font=_gui_font(11, bold=True),
                padx=10,
                pady=4,
            ).pack(anchor=tk.E, pady=2)

        # Inline Price & Time Breakdown drawer (toggled in-place without rebuilding rows)
        drawer = tk.Frame(row_wrap, bg=p["surface_alt"], padx=14, pady=10)
        tk.Label(
            drawer,
            text="Price & Time Breakdown",
            bg=p["surface_alt"],
            fg=p["price_fg"],
            font=_gui_font(11, bold=True),
            anchor=tk.W,
        ).pack(anchor=tk.W, pady=(0, 4))
        for bline in data["breakdown_lines"]:  # type: ignore[attr-defined]
            tk.Label(
                drawer,
                text=f"• {bline}",
                bg=p["surface_alt"],
                fg=p["fg"],
                font=_gui_font(11),
                anchor=tk.W,
                justify=tk.LEFT,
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

                btn = tk.Button(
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
                )
                btn.grid(row=row_idx, column=col_idx, padx=2, pady=2)


class JourneyOptimizerApp:
    """Tkinter/ttk native desktop interface for multi-modal route planning."""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("Pan-India Multi-Modal Journey Optimizer")
        self.root.geometry("1240x820")
        self.root.minsize(980, 640)

        self._theme_name = "dark"
        self.theme_btn_var = tk.StringVar(value="☀ Light")
        self.options_btn_var = tk.StringVar(value="Options ▾")
        self.cta_btn_var = tk.StringVar(value="Find Trains")
        self._show_advanced = False
        self._rounded_buttons: list[RoundedButton] = []
        self._rounded_inputs: list[RoundedInputBox | RoundedDropdown] = []
        self._configure_theme()
        self.cities = sorted(c.name for c in get_hub_provider().load_cities())

        self.origin_var = tk.StringVar(value=DEFAULT_ORIGIN_CITY)
        self.dest_var = tk.StringVar(value=DEFAULT_DESTINATION_CITY)
        self.date_var = tk.StringVar(value=(date.today() + timedelta(days=10)).isoformat())
        self.origin_radius_var = tk.StringVar(value=f"{DEFAULT_ORIGIN_RADIUS_KM:g}")
        self.dest_radius_var = tk.StringVar(value=f"{DEFAULT_DEST_RADIUS_KM:g}")
        self.preference_var = tk.StringVar(value="balanced")
        self.mode_var = tk.StringVar(value=DEFAULT_TRANSPORT_MODE)
        self.mode_var.trace_add("write", lambda *_: self._sync_cta_label())
        self.class_var = tk.StringVar(value="SL+3AC")
        self.budget_var = tk.StringVar(value="")
        self.use_mock_var = tk.BooleanVar(value=use_mock_providers())
        self._search_gen = 0

        self.banner_var = tk.StringVar(
            value="Ready — click 'Find Trains' to search (no API credits used until you search)."
        )
        self.hubs_var = tk.StringVar(value="")
        self.detail_var = tk.StringVar(value="")

        self._build_layout()
        if BACKEND_URL and not self.use_mock_var.get():
            threading.Thread(
                target=wake_backend_if_needed,
                args=(BACKEND_URL,),
                daemon=True,
            ).start()

    def _sync_cta_label(self) -> None:
        m = self.mode_var.get()
        self.cta_btn_var.set("Find Trains" if m == "rail" else ("Find Flights" if m == "flight" else "Find Routes"))

    def _configure_theme(self) -> None:
        style = ttk.Style(self.root)
        available = style.theme_names()
        if "clam" in available:
            style.theme_use("clam")
        elif sys.platform == "win32" and "vista" in available:
            style.theme_use("vista")

        p = THEMES[self._theme_name]
        base_font = _gui_font(12)
        bold_font = _gui_font(12, bold=True)
        sub_font = _gui_font(11)
        title_font = _gui_font(17, bold=True)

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

    def _toggle_theme(self) -> None:
        self._theme_name = "light" if self._theme_name == "dark" else "dark"
        self.theme_btn_var.set("☀ Light" if self._theme_name == "dark" else "🌙 Dark")
        self._configure_theme()
        p = THEMES[self._theme_name]
        for btn in self._rounded_buttons:
            btn.apply_theme(p)
        for inp in self._rounded_inputs:
            inp.apply_theme(p)
        if hasattr(self, "date_entry"):
            self.date_entry.configure(
                bg=p["input_bg"],
                fg=p["input_fg"],
                insertbackground=p["fg"],
            )
        if hasattr(self, "budget_entry"):
            self.budget_entry.configure(
                bg=p["input_bg"],
                fg=p["input_fg"],
                insertbackground=p["fg"],
            )
        if hasattr(self, "results_table"):
            self.results_table.apply_theme(p)

    def _toggle_options(self) -> None:
        self._show_advanced = not self._show_advanced
        self.options_btn_var.set("Options ▲" if self._show_advanced else "Options ▾")
        if self._show_advanced:
            self.advanced_frame.pack(fill=tk.X, pady=(10, 0))
        else:
            self.advanced_frame.pack_forget()

    def _build_layout(self) -> None:
        p = THEMES[self._theme_name]
        outer = ttk.Frame(self.root, padding=16)
        outer.pack(fill=tk.BOTH, expand=True)

        header = ttk.Frame(outer)
        header.pack(fill=tk.X, pady=(0, 12))
        ttk.Label(
            header,
            text="Pan-India Multi-Modal Journey Optimizer",
            style="Title.TLabel",
        ).pack(side=tk.LEFT)

        theme_btn = RoundedButton(
            header,
            textvariable=self.theme_btn_var,
            command=self._toggle_theme,
            radius=14,
            padx=16,
            pady=7,
            palette=p,
            surface_key="bg",
        )
        theme_btn.pack(side=tk.RIGHT, padx=(12, 0))
        self._rounded_buttons.append(theme_btn)

        ttk.Label(
            header,
            text=(
                f"Trains: 0–{TRAIN_BOOKING_WINDOW_DAYS}d  ·  "
                f"Flights: 0–{FLIGHT_BOOKING_WINDOW_DAYS}d  ·  "
                f"Bus + Auto: ₹{LOCAL_TRANSFER_RATE_PER_KM:g}/km"
            ),
            style="Muted.TLabel",
        ).pack(side=tk.RIGHT)

        controls = ttk.LabelFrame(outer, text="Plan Trip", padding=14)
        controls.pack(fill=tk.X, pady=(0, 12))

        cities_row = ttk.Frame(controls, style="Card.TFrame")
        cities_row.pack(anchor=tk.CENTER)

        # From (rounded autocomplete)
        ttk.Label(cities_row, text="From", style="Card.TLabel").pack(side=tk.LEFT, padx=(0, 8))
        self.origin_input = CityAutocompleteEntry(
            cities_row, textvariable=self.origin_var, cities=self.cities, palette=p, width=18
        )
        self.origin_input.pack(side=tk.LEFT)
        self._rounded_inputs.append(self.origin_input)

        swap_btn = RoundedButton(
            cities_row,
            text="⇄",
            command=self._swap_cities,
            radius=14,
            padx=14,
            pady=7,
            palette=p,
            surface_key="surface",
        )
        swap_btn.pack(side=tk.LEFT, padx=12)
        self._rounded_buttons.append(swap_btn)

        # To (rounded autocomplete)
        ttk.Label(cities_row, text="To", style="Card.TLabel").pack(side=tk.LEFT, padx=(0, 8))
        self.dest_input = CityAutocompleteEntry(
            cities_row, textvariable=self.dest_var, cities=self.cities, palette=p, width=18
        )
        self.dest_input.pack(side=tk.LEFT)
        self._rounded_inputs.append(self.dest_input)

        # Row 2 (centered): Date + Calendar, Mode, Class
        params_row = ttk.Frame(controls, style="Card.TFrame")
        params_row.pack(anchor=tk.CENTER, pady=(10, 0))

        ttk.Label(params_row, text="Date", style="Card.TLabel").pack(side=tk.LEFT, padx=(0, 8))
        self.date_box_frame = RoundedInputBox(params_row, palette=p, radius=12, padx=12, pady=7)
        self.date_box_frame.pack(side=tk.LEFT)
        self.date_entry = tk.Entry(
            self.date_box_frame.inner,
            textvariable=self.date_var,
            width=11,
            relief=tk.FLAT,
            bd=0,
            highlightthickness=0,
            bg=p["input_bg"],
            fg=p["input_fg"],
            insertbackground=p["fg"],
            font=_gui_font(12),
        )
        self.date_entry.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.date_box_frame._sync_size()
        self.date_entry.bind("<FocusIn>", lambda _e: self.date_box_frame.set_focused(True))
        self.date_entry.bind("<FocusOut>", lambda _e: self.date_box_frame.set_focused(False))
        self._rounded_inputs.append(self.date_box_frame)

        cal_btn = RoundedButton(
            params_row,
            text="📅",
            command=self._open_calendar,
            radius=12,
            padx=12,
            pady=7,
            palette=p,
            surface_key="surface",
        )
        cal_btn.pack(side=tk.LEFT, padx=(6, 0))
        self._rounded_buttons.append(cal_btn)

        # Rounded Mode Dropdown
        ttk.Label(params_row, text="Mode", style="Card.TLabel").pack(side=tk.LEFT, padx=(18, 8))
        mode_dd = RoundedDropdown(
            params_row,
            textvariable=self.mode_var,
            values=["rail", "all", "flight"],
            palette=p,
            width_chars=6,
        )
        mode_dd.pack(side=tk.LEFT)
        self._rounded_inputs.append(mode_dd)

        # Rounded Class Dropdown
        ttk.Label(params_row, text="Class", style="Card.TLabel").pack(side=tk.LEFT, padx=(18, 8))
        class_dd = RoundedDropdown(
            params_row,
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
            width_chars=12,
        )
        class_dd.pack(side=tk.LEFT)
        self._rounded_inputs.append(class_dd)

        # Centered CTA row: Find Trains dead center in view, Options on the right
        cta_row = ttk.Frame(controls, style="Card.TFrame", height=54)
        cta_row.pack(fill=tk.X, pady=(12, 0))
        cta_row.pack_propagate(False)

        search_btn = RoundedButton(
            cta_row,
            textvariable=self.cta_btn_var,
            command=self.run_search,
            radius=16,
            padx=28,
            pady=9,
            font=_gui_font(12, bold=True),
            accent=True,
            palette=p,
            surface_key="surface",
        )
        search_btn.place(relx=0.5, rely=0.5, anchor=tk.CENTER)
        self._rounded_buttons.append(search_btn)

        opt_btn = RoundedButton(
            cta_row,
            textvariable=self.options_btn_var,
            command=self._toggle_options,
            radius=12,
            padx=14,
            pady=7,
            palette=p,
            surface_key="surface",
        )
        opt_btn.place(relx=1.0, rely=0.5, anchor=tk.E)
        self._rounded_buttons.append(opt_btn)

        # Collapsible Advanced Options (hidden by default)
        self.advanced_frame = ttk.Frame(controls, style="Card.TFrame")
        for label, offset in (("+1d", 1), ("+15d", 15), ("+45d", 45), ("+90d (Air)", 90)):
            qbtn = RoundedButton(
                self.advanced_frame,
                text=label,
                command=lambda d=offset: self._set_days_ahead(d),
                radius=10,
                padx=11,
                pady=6,
                palette=p,
                surface_key="surface",
            )
            qbtn.pack(side=tk.LEFT, padx=(0, 6))
            self._rounded_buttons.append(qbtn)

        ttk.Label(self.advanced_frame, text="Orig km:", style="Card.TLabel").pack(
            side=tk.LEFT, padx=(12, 4)
        )
        ttk.Spinbox(
            self.advanced_frame,
            from_=10,
            to=300,
            increment=10,
            textvariable=self.origin_radius_var,
            width=6,
        ).pack(side=tk.LEFT)

        ttk.Label(self.advanced_frame, text="Dest km:", style="Card.TLabel").pack(
            side=tk.LEFT, padx=(10, 4)
        )
        ttk.Spinbox(
            self.advanced_frame,
            from_=10,
            to=300,
            increment=10,
            textvariable=self.dest_radius_var,
            width=6,
        ).pack(side=tk.LEFT)

        ttk.Label(self.advanced_frame, text="Priority:", style="Card.TLabel").pack(
            side=tk.LEFT, padx=(12, 6)
        )
        pref_dd = RoundedDropdown(
            self.advanced_frame,
            textvariable=self.preference_var,
            values=["balanced", "cheapest", "fastest", "reliable"],
            palette=p,
            width_chars=9,
            pady=6,
        )
        pref_dd.pack(side=tk.LEFT)
        self._rounded_inputs.append(pref_dd)

        ttk.Label(self.advanced_frame, text="Max ₹:", style="Card.TLabel").pack(
            side=tk.LEFT, padx=(12, 6)
        )
        budget_box = RoundedInputBox(self.advanced_frame, palette=p, radius=10, padx=10, pady=5)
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
            font=_gui_font(12),
        )
        self.budget_entry.pack(side=tk.LEFT)
        budget_box._sync_size()
        self.budget_entry.bind("<FocusIn>", lambda _e: budget_box.set_focused(True))
        self.budget_entry.bind("<FocusOut>", lambda _e: budget_box.set_focused(False))
        self._rounded_inputs.append(budget_box)

        ttk.Checkbutton(
            self.advanced_frame, text="Mock", variable=self.use_mock_var
        ).pack(side=tk.RIGHT)

        # Summary Banner
        summary = ttk.LabelFrame(outer, text="Summary", padding=10)
        summary.pack(fill=tk.X, pady=(0, 10))
        ttk.Label(summary, textvariable=self.banner_var, style="Banner.TLabel").pack(anchor=tk.W)
        ttk.Label(summary, textvariable=self.hubs_var, style="CardSub.TLabel", wraplength=1160).pack(
            anchor=tk.W, pady=(4, 0)
        )

        # Padded multi-line ResultsTable with clickable corridor breakdown
        self.results_table = ResultsTable(outer, palette=p)
        self.results_table.pack(fill=tk.BOTH, expand=True)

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
        pref: PreferenceMode = self.preference_var.get()  # type: ignore[assignment]
        use_mock = self.use_mock_var.get()
        origin_city = self.origin_var.get().strip()
        dest_city = self.dest_var.get().strip()
        pref_classes, max_classes, strict_classes = parse_class_choice(self.class_var.get())

        self._search_gen += 1
        gen = self._search_gen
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
            self.results_table.render_routes([])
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


def main() -> int:
    """Launch the native desktop GUI."""
    _enable_windows_hidpi()
    root = tk.Tk()
    JourneyOptimizerApp(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
