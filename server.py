"""FastAPI backend serving the Sukhad Yatra web app, pan-India city search, and route optimizer."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import threading
import time
from collections import OrderedDict, defaultdict, deque
from datetime import date
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from captcha import get_captcha_manager, is_captcha_enabled
from config import (
    CORS_ORIGINS,
    DEFAULT_DEST_RADIUS_KM,
    DEFAULT_DESTINATION_CITY,
    DEFAULT_ORIGIN_CITY,
    DEFAULT_ORIGIN_RADIUS_KM,
    FLIGHT_BOOKING_WINDOW_DAYS,
    LOCAL_TRANSFER_RATE_PER_KM,
    MAX_RAIL_PAIRS,
    MAX_TRAINS_TOTAL,
    OPTIMIZE_RESPONSE_CACHE_TTL_SECONDS,
    TRAIN_BOOKING_WINDOW_DAYS,
    WEB_DIR,
    haversine_km,
    use_mock_providers,
)
from models import PreferenceMode, TransportMode
from optimizer import filter_hubs_within_radius, optimize_routes
from providers import get_flight_provider, get_hub_provider, get_train_provider

load_dotenv()

logger = logging.getLogger(__name__)


_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
_STATION_CODE_RE = re.compile(r"^[A-Za-z0-9]{1,10}$")
_HHMM_RE = re.compile(r"^\d{2}:\d{2}$")
_VALID_CLASS_CODES = {"SL", "2S", "3E", "3A", "2A", "1A", "CC", "EC", "FC", "1E"}
_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]+", re.IGNORECASE)
_KV_SECRET_RE = re.compile(r"((?:api[_-]?key|x-api-key|token|secret)\s*[=:]\s*)[^\s,;'\"]+", re.IGNORECASE)
_ABS_PATH_RE = re.compile(r"(?:[A-Za-z]:\\|/(?:app|home|Users|var|etc|tmp)/)[^\s'\"]+")
_MAX_API_BODY_BYTES = 65_536


def _redact_secrets(message: str) -> str:
    """Strip configured secrets, auth tokens, and local paths from error details."""
    redacted = str(message)
    for env_key in ("IRCTC_DEV_API_KEY", "IGNAV_API_KEY", "APP_CLIENT_TOKEN", "CAPTCHA_SECRET"):
        secret = os.getenv(env_key, "").strip()
        if secret and len(secret) >= 4:
            redacted = redacted.replace(secret, "[REDACTED]")
    redacted = _BEARER_RE.sub(r"\1[REDACTED]", redacted)
    redacted = _KV_SECRET_RE.sub(r"\1[REDACTED]", redacted)
    redacted = _ABS_PATH_RE.sub("[PATH]", redacted)
    return redacted[:300]


# Disable interactive Swagger docs in production
app = FastAPI(
    title="Sukhad Yatra API",
    version="2.0.0",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

app.add_middleware(GZipMiddleware, minimum_size=512)
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials="*" not in CORS_ORIGINS,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "X-App-Token", "X-Captcha-Token", "Accept"],
    expose_headers=["X-Cache", "X-Captcha-Required", "X-Captcha-Uses-Remaining"],
)


@app.middleware("http")
async def _security_and_cache_headers(request: Request, call_next):  # type: ignore[no-untyped-def]
    path = request.url.path
    if path.startswith("/api/") and request.method in {"POST", "PUT", "PATCH"}:
        content_len = request.headers.get("content-length")
        if content_len:
            try:
                if int(content_len) > _MAX_API_BODY_BYTES:
                    return JSONResponse(
                        {"detail": "Request payload too large."},
                        status_code=413,
                    )
            except ValueError:
                return JSONResponse(
                    {"detail": "Invalid Content-Length header."},
                    status_code=400,
                )

    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    response.headers.setdefault(
        "Permissions-Policy",
        "camera=(), microphone=(), geolocation=(), payment=(), interest-cohort=()",
    )
    response.headers.setdefault(
        "Content-Security-Policy",
        (
            "default-src 'self'; "
            "script-src 'self'; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "font-src 'self' https://fonts.gstatic.com; "
            "img-src 'self' data:; "
            "connect-src 'self'; "
            "object-src 'none'; "
            "base-uri 'self'; "
            "form-action 'self'; "
            "frame-ancestors 'self'"
        ),
    )
    proto = request.headers.get("x-forwarded-proto", request.url.scheme).split(",")[0].strip().lower()
    if proto == "https":
        response.headers.setdefault(
            "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
        )
    if path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-store")
    elif path.endswith((".js", ".css")):
        response.headers.setdefault("Cache-Control", "no-cache")
    elif path.endswith((".svg", ".png", ".woff2")):
        response.headers.setdefault("Cache-Control", "public, max-age=3600")
    return response


RATE_LIMIT_PER_MIN = max(1, int(os.getenv("BACKEND_RATE_LIMIT_PER_MIN", "20")))
CITY_SEARCH_RATE_LIMIT_PER_MIN = max(
    30, int(os.getenv("CITY_SEARCH_RATE_LIMIT_PER_MIN", "90"))
)
CAPTCHA_RATE_LIMIT_PER_MIN = max(
    10, int(os.getenv("CAPTCHA_RATE_LIMIT_PER_MIN", "30"))
)

_rate_lock = threading.Lock()
_request_times: dict[str, deque[float]] = defaultdict(deque)
_city_search_times: dict[str, deque[float]] = defaultdict(deque)
_captcha_times: dict[str, deque[float]] = defaultdict(deque)

_OPTIMIZE_CACHE_MAX = 128
_optimize_cache_lock = threading.Lock()
_optimize_cache: OrderedDict[str, tuple[float, dict[str, object]]] = OrderedDict()


def _reset_rate_limiter() -> None:
    """Clear in-memory rate limit buckets, captcha store, and optimize cache (used by tests)."""
    with _rate_lock:
        _request_times.clear()
        _city_search_times.clear()
        _captcha_times.clear()
    with _optimize_cache_lock:
        _optimize_cache.clear()
    get_captcha_manager().clear()


def _prune_rate_buckets(store: dict[str, deque[float]], cutoff: float) -> None:
    if len(store) <= 256:
        return
    stale_keys = [
        ip for ip, q in store.items() if not q or q[-1] < cutoff
    ]
    for ip in stale_keys:
        store.pop(ip, None)


def _check_token(x_app_token: str | None) -> None:
    expected_token = os.getenv("APP_CLIENT_TOKEN", "").strip()
    if expected_token:
        provided = (x_app_token or "").strip()
        if not provided or not secrets.compare_digest(provided, expected_token):
            raise HTTPException(status_code=401, detail="Unauthorized: invalid X-App-Token")


def _enforce_bucket(
    store: dict[str, deque[float]],
    client_ip: str,
    limit: int,
) -> None:
    now = time.monotonic()
    cutoff = now - 60.0
    with _rate_lock:
        _prune_rate_buckets(store, cutoff)
        bucket = store[client_ip]
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if len(bucket) >= limit:
            raise HTTPException(
                status_code=429,
                detail=f"Rate limit exceeded ({limit} requests/minute). Please retry shortly.",
            )
        bucket.append(now)


def _verify_client_and_rate_limit(
    request: Request,
    x_app_token: str | None = Header(default=None, alias="X-App-Token"),
) -> None:
    _check_token(x_app_token)
    client_ip = request.client.host if request.client else "unknown"
    _enforce_bucket(_request_times, client_ip, RATE_LIMIT_PER_MIN)


def _verify_client_and_search_rate_limit(
    request: Request,
    x_app_token: str | None = Header(default=None, alias="X-App-Token"),
) -> None:
    _check_token(x_app_token)
    client_ip = request.client.host if request.client else "unknown"
    _enforce_bucket(_city_search_times, client_ip, CITY_SEARCH_RATE_LIMIT_PER_MIN)


def _verify_client_and_captcha_rate_limit(
    request: Request,
    x_app_token: str | None = Header(default=None, alias="X-App-Token"),
) -> None:
    _check_token(x_app_token)
    client_ip = request.client.host if request.client else "unknown"
    _enforce_bucket(_captcha_times, client_ip, CAPTCHA_RATE_LIMIT_PER_MIN)


def _optimize_cache_key(req: "OptimizeRequest") -> str:
    payload = req.model_dump(
        mode="json", exclude={"captcha_id", "captcha_answer"}
    )
    payload["origin_city"] = req.origin_city.strip().lower()
    payload["destination_city"] = req.destination_city.strip().lower()
    payload["origin_station_code"] = (req.origin_station_code or "").strip().upper() or None
    payload["destination_station_code"] = (req.destination_station_code or "").strip().upper() or None
    if req.preferred_classes:
        payload["preferred_classes"] = [
            c.strip().upper() for c in req.preferred_classes if c.strip()
        ]
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _cache_get(key: str) -> dict[str, object] | None:
    if OPTIMIZE_RESPONSE_CACHE_TTL_SECONDS <= 0:
        return None
    now = time.monotonic()
    with _optimize_cache_lock:
        entry = _optimize_cache.get(key)
        if entry is None:
            return None
        expires_at, data = entry
        if expires_at <= now:
            _optimize_cache.pop(key, None)
            return None
        _optimize_cache.move_to_end(key)
        return data


def _cache_set(key: str, data: dict[str, object]) -> None:
    if OPTIMIZE_RESPONSE_CACHE_TTL_SECONDS <= 0:
        return
    expires_at = time.monotonic() + OPTIMIZE_RESPONSE_CACHE_TTL_SECONDS
    with _optimize_cache_lock:
        _optimize_cache[key] = (expires_at, data)
        _optimize_cache.move_to_end(key)
        while len(_optimize_cache) > _OPTIMIZE_CACHE_MAX:
            _optimize_cache.popitem(last=False)


class CaptchaVerifyRequest(BaseModel):
    captcha_id: str = Field(..., min_length=8, max_length=128)
    captcha_answer: str = Field(..., min_length=1, max_length=16)


class OptimizeRequest(BaseModel):
    origin_city: str = Field(..., min_length=1, max_length=100)
    destination_city: str = Field(..., min_length=1, max_length=100)
    origin_station_code: str | None = Field(default=None, max_length=10)
    destination_station_code: str | None = Field(default=None, max_length=10)
    travel_date: date
    origin_radius_km: float = Field(default=DEFAULT_ORIGIN_RADIUS_KM, ge=1.0, le=500.0, allow_inf_nan=False)
    dest_radius_km: float = Field(default=DEFAULT_DEST_RADIUS_KM, ge=1.0, le=500.0, allow_inf_nan=False)
    preference: PreferenceMode = "balanced"
    mode_filter: TransportMode | None = "rail"
    max_budget_inr: float | None = Field(default=None, ge=0.0, le=1_000_000.0, allow_inf_nan=False)
    preferred_classes: list[str] | None = Field(default=None, max_length=12)
    max_classes_per_train: int | None = Field(default=None, ge=1, le=6)
    strict_classes: bool = False
    depart_after: str | None = Field(default=None, max_length=5)
    depart_before: str | None = Field(default=None, max_length=5)
    arrive_after: str | None = Field(default=None, max_length=5)
    arrive_before: str | None = Field(default=None, max_length=5)
    time_filter_strict: bool = False
    prefer_overnight: bool = False
    max_rail_pairs: int = Field(default=MAX_RAIL_PAIRS, ge=1, le=20)
    max_trains_total: int = Field(default=MAX_TRAINS_TOTAL, ge=1, le=40)
    use_mock: bool = False
    captcha_id: str | None = Field(default=None, max_length=128)
    captcha_answer: str | None = Field(default=None, max_length=16)

    @field_validator("origin_city", "destination_city")
    @classmethod
    def _clean_place_name(cls, v: str) -> str:
        cleaned = _CONTROL_CHAR_RE.sub("", v).strip()
        if not cleaned:
            raise ValueError("Location cannot be blank.")
        return cleaned

    @field_validator("origin_station_code", "destination_station_code")
    @classmethod
    def _validate_station_code(cls, v: str | None) -> str | None:
        if v is None:
            return None
        cleaned = v.strip().upper()
        if not cleaned:
            return None
        if not _STATION_CODE_RE.fullmatch(cleaned):
            raise ValueError("Invalid station code format.")
        return cleaned

    @field_validator("preferred_classes")
    @classmethod
    def _validate_classes(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        cleaned: list[str] = []
        seen: set[str] = set()
        for item in v:
            code = item.strip().upper()
            if not code:
                continue
            if code not in _VALID_CLASS_CODES:
                raise ValueError(f"Unsupported travel class {code!r}.")
            if code not in seen:
                seen.add(code)
                cleaned.append(code)
        return cleaned or None

    @field_validator("depart_after", "depart_before", "arrive_after", "arrive_before")
    @classmethod
    def _validate_time_str(cls, v: str | None) -> str | None:
        if v is None:
            return None
        cleaned = v.strip()
        if not cleaned:
            return None
        if not _HHMM_RE.fullmatch(cleaned):
            raise ValueError("Time fields must be formatted as HH:MM.")
        hour, minute = int(cleaned[:2]), int(cleaned[3:])
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError("Time fields must be between 00:00 and 23:59.")
        return cleaned


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/captcha/new", dependencies=[Depends(_verify_client_and_captcha_rate_limit)])
def new_captcha() -> dict[str, object]:
    """Generate a new self-hosted raster PNG CAPTCHA challenge."""
    return get_captcha_manager().create_challenge()


@app.post("/api/captcha/verify", dependencies=[Depends(_verify_client_and_captcha_rate_limit)])
def verify_captcha_endpoint(req: CaptchaVerifyRequest) -> JSONResponse:
    """Verify a CAPTCHA challenge and issue a short-lived limited-use pass token."""
    manager = get_captcha_manager()
    ok, msg = manager.verify_challenge(req.captcha_id, req.captcha_answer)
    if not ok:
        return JSONResponse(
            {"verified": False, "detail": msg, "captcha_required": True},
            status_code=403,
            headers={"X-Captcha-Required": "true"},
        )
    return JSONResponse(manager.issue_pass(), status_code=200)


@app.get("/api/meta")
def meta() -> dict[str, object]:
    """Return non-secret defaults, capability flags, and dataset coverage statistics."""
    hubs = get_hub_provider()
    rail_provider = get_train_provider(force_mock=False)
    flight_provider = get_flight_provider(force_mock=False)
    captcha_mgr = get_captcha_manager()
    return {
        "name": "Sukhad Yatra",
        "version": app.version,
        "defaults": {
            "origin_city": DEFAULT_ORIGIN_CITY,
            "destination_city": DEFAULT_DESTINATION_CITY,
            "origin_radius_km": DEFAULT_ORIGIN_RADIUS_KM,
            "dest_radius_km": DEFAULT_DEST_RADIUS_KM,
            "transfer_rate_per_km": LOCAL_TRANSFER_RATE_PER_KM,
            "train_booking_window_days": TRAIN_BOOKING_WINDOW_DAYS,
            "flight_booking_window_days": FLIGHT_BOOKING_WINDOW_DAYS,
        },
        "capabilities": {
            "curated_cities": len(hubs.load_cities()),
            "curated_hubs": len(hubs.load_hubs()),
            "railway_stations": hubs.station_count(),
            "station_search_direct": True,
            "remote_geocoding": hubs.remote_geocoding_enabled(),
            "auth_required": bool(os.getenv("APP_CLIENT_TOKEN", "").strip()),
            "captcha_required": is_captcha_enabled(),
            "captcha_ttl_seconds": captcha_mgr.ttl_seconds,
            "captcha_pass_uses": captcha_mgr.pass_uses,
            "mock_default": use_mock_providers(),
            "live_rail_ready": bool(
                not hasattr(rail_provider, "api_ready") or rail_provider.api_ready()
            ),
            "live_flight_ready": bool(
                not hasattr(flight_provider, "api_ready") or flight_provider.api_ready()
            ),
        },
    }


@app.get("/api/cities", dependencies=[Depends(_verify_client_and_rate_limit)])
def list_cities() -> dict[str, list[str]]:
    cities = sorted(c.name for c in get_hub_provider().load_cities())
    return {"cities": cities}


@app.get("/api/stations/search", dependencies=[Depends(_verify_client_and_search_rate_limit)])
def search_stations_endpoint(
    q: str = Query(default="", max_length=100),
    limit: int = Query(default=15, ge=1, le=30),
    include_places: bool = Query(default=True),
    remote: Literal["auto", "always", "never"] = Query(default="auto"),
) -> dict[str, object]:
    """Search Indian Railways stations directly from railways.db (with optional city/OSM fallback)."""
    hubs = get_hub_provider()
    mode = "all" if include_places else "stations"
    results = hubs.search_cities(q, limit=limit, include_remote=remote, mode=mode)
    return {
        "query": q,
        "source": "railways.db",
        "mode": mode,
        "count": len(results),
        "results": [r.model_dump() for r in results],
    }


@app.get("/api/cities/search", dependencies=[Depends(_verify_client_and_search_rate_limit)])
def search_cities(
    q: str = Query(default="", max_length=100),
    limit: int = Query(default=12, ge=1, le=30),
    remote: Literal["auto", "always", "never"] = Query(default="auto"),
    mode: Literal["all", "stations"] = Query(default="all"),
) -> dict[str, object]:
    """Autocomplete station-first across 8,143 railways.db stations, cities, and live OSM geocoding."""
    results = get_hub_provider().search_cities(q, limit=limit, include_remote=remote, mode=mode)
    return {
        "query": q,
        "count": len(results),
        "results": [r.model_dump() for r in results],
    }


@app.get("/api/hubs/nearby", dependencies=[Depends(_verify_client_and_search_rate_limit)])
def nearby_hubs(
    origin: str = Query(default="", max_length=100),
    dest: str = Query(default="", max_length=100),
    origin_code: str = Query(default="", max_length=10),
    dest_code: str = Query(default="", max_length=10),
    origin_radius_km: float = Query(default=DEFAULT_ORIGIN_RADIUS_KM, ge=1.0, le=500.0),
    dest_radius_km: float = Query(default=DEFAULT_DEST_RADIUS_KM, ge=1.0, le=500.0),
) -> dict[str, object]:
    """Resolve origin/destination stations or cities and preview included/excluded transit hubs."""
    hubs_dir = get_hub_provider()
    all_hubs = hubs_dir.load_hubs()
    out: dict[str, object] = {
        "origin": None,
        "dest": None,
        "corridor_km": None,
        "included_origin_hubs": [],
        "excluded_origin_hubs": [],
        "included_dest_hubs": [],
        "excluded_dest_hubs": [],
    }

    origin_loc = None
    dest_loc = None
    o_code_clean = origin_code.strip().upper() if origin_code.strip() and _STATION_CODE_RE.fullmatch(origin_code.strip()) else None
    d_code_clean = dest_code.strip().upper() if dest_code.strip() and _STATION_CODE_RE.fullmatch(dest_code.strip()) else None

    if origin.strip() or o_code_clean:
        try:
            origin_loc = hubs_dir.resolve_city(origin.strip() or o_code_clean or "", station_code=o_code_clean)
            o_coords = (origin_loc.latitude, origin_loc.longitude)
            inc_o, exc_o = filter_hubs_within_radius(
                o_coords, all_hubs, origin_radius_km, side="origin"
            )
            sel_o = o_code_clean or (
                origin_loc.aliases[0].upper()
                if len(origin_loc.aliases) == 1 and 1 <= len(origin_loc.aliases[0]) <= 6 and origin_loc.aliases[0].isupper()
                else None
            )
            if sel_o:
                exact_o = hubs_dir.get_station_hub(sel_o)
                if exact_o is not None and not any(h.code == exact_o.code for h in inc_o):
                    dist = round(haversine_km(o_coords, (exact_o.latitude, exact_o.longitude)), 1)
                    inc_o.insert(0, exact_o.model_copy(update={"distance_from_origin_km": dist}))
                    exc_o = [h for h in exc_o if h.code != exact_o.code]
            if not any(h.mode == "rail" and (h.distance_from_origin_km or 999.0) <= 20.0 for h in inc_o):
                existing = {h.code for h in inc_o} | {h.code for h in all_hubs}
                for h in hubs_dir.nearby_db_rail_hubs(o_coords, origin_radius_km, existing, min_trains=4, limit=4):
                    dist = round(haversine_km(o_coords, (h.latitude, h.longitude)), 1)
                    inc_o.append(h.model_copy(update={"distance_from_origin_km": dist}))
                inc_o.sort(key=lambda h: h.distance_from_origin_km or 0.0)
            out["origin"] = origin_loc.model_dump()
            out["included_origin_hubs"] = [h.model_dump() for h in inc_o]
            out["excluded_origin_hubs"] = [h.model_dump() for h in exc_o[:10]]
        except ValueError as exc:
            out["origin_error"] = _redact_secrets(str(exc))

    if dest.strip() or d_code_clean:
        try:
            dest_loc = hubs_dir.resolve_city(dest.strip() or d_code_clean or "", station_code=d_code_clean)
            d_coords = (dest_loc.latitude, dest_loc.longitude)
            inc_d, exc_d = filter_hubs_within_radius(
                d_coords, all_hubs, dest_radius_km, side="destination"
            )
            sel_d = d_code_clean or (
                dest_loc.aliases[0].upper()
                if len(dest_loc.aliases) == 1 and 1 <= len(dest_loc.aliases[0]) <= 6 and dest_loc.aliases[0].isupper()
                else None
            )
            if sel_d:
                exact_d = hubs_dir.get_station_hub(sel_d)
                if exact_d is not None and not any(h.code == exact_d.code for h in inc_d):
                    dist = round(haversine_km(d_coords, (exact_d.latitude, exact_d.longitude)), 1)
                    inc_d.insert(0, exact_d.model_copy(update={"distance_from_destination_km": dist}))
                    exc_d = [h for h in exc_d if h.code != exact_d.code]
            if not any(h.mode == "rail" and (h.distance_from_destination_km or 999.0) <= 20.0 for h in inc_d):
                existing = {h.code for h in inc_d} | {h.code for h in all_hubs}
                for h in hubs_dir.nearby_db_rail_hubs(d_coords, dest_radius_km, existing, min_trains=4, limit=4):
                    dist = round(haversine_km(d_coords, (h.latitude, h.longitude)), 1)
                    inc_d.append(h.model_copy(update={"distance_from_destination_km": dist}))
                inc_d.sort(key=lambda h: h.distance_from_destination_km or 0.0)
            out["dest"] = dest_loc.model_dump()
            out["included_dest_hubs"] = [h.model_dump() for h in inc_d]
            out["excluded_dest_hubs"] = [h.model_dump() for h in exc_d[:10]]
        except ValueError as exc:
            out["dest_error"] = _redact_secrets(str(exc))

    if origin_loc is not None and dest_loc is not None:
        out["corridor_km"] = round(
            haversine_km(
                (origin_loc.latitude, origin_loc.longitude),
                (dest_loc.latitude, dest_loc.longitude),
            ),
            1,
        )
    return out


@app.post("/api/optimize", dependencies=[Depends(_verify_client_and_rate_limit)])
def optimize_endpoint(
    req: OptimizeRequest,
    response: Response,
    x_captcha_token: str | None = Header(default=None, alias="X-Captcha-Token"),
) -> dict[str, object]:
    if is_captcha_enabled():
        manager = get_captcha_manager()
        pass_ok, uses_left = manager.consume_pass(x_captcha_token)
        if pass_ok:
            response.headers["X-Captcha-Uses-Remaining"] = str(uses_left)
        else:
            ok, msg = manager.verify_challenge(req.captcha_id, req.captcha_answer)
            if not ok:
                raise HTTPException(
                    status_code=403,
                    detail=msg,
                    headers={"X-Captcha-Required": "true"},
                )

    cache_key = _optimize_cache_key(req)
    cached_payload = _cache_get(cache_key)
    if cached_payload is not None:
        response.headers["X-Cache"] = "HIT"
        return cached_payload

    pref_classes = (
        tuple(c.strip().upper() for c in req.preferred_classes if c.strip())
        if req.preferred_classes
        else None
    )
    try:
        result = optimize_routes(
            origin_city=req.origin_city.strip(),
            destination_city=req.destination_city.strip(),
            origin_station_code=req.origin_station_code,
            dest_station_code=req.destination_station_code,
            travel_date=req.travel_date,
            origin_radius_km=req.origin_radius_km,
            dest_radius_km=req.dest_radius_km,
            preference=req.preference,
            mode_filter=req.mode_filter,
            max_budget_inr=req.max_budget_inr,
            max_rail_pairs=req.max_rail_pairs,
            max_trains_total=req.max_trains_total,
            preferred_classes=pref_classes,
            max_classes_per_train=req.max_classes_per_train,
            strict_classes=req.strict_classes,
            depart_after=req.depart_after,
            depart_before=req.depart_before,
            arrive_after=req.arrive_after,
            arrive_before=req.arrive_before,
            time_filter_strict=req.time_filter_strict,
            prefer_overnight=req.prefer_overnight,
            train_provider=get_train_provider(force_mock=req.use_mock),
            flight_provider=get_flight_provider(force_mock=req.use_mock),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=_redact_secrets(str(exc))) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=_redact_secrets(str(exc))) from exc
    except Exception as exc:
        logger.exception("Unhandled error in /api/optimize")
        safe_msg = _redact_secrets(f"{type(exc).__name__}: {exc}")
        raise HTTPException(status_code=500, detail=safe_msg) from exc

    payload = result.model_dump(mode="json")
    _cache_set(cache_key, payload)
    response.headers["X-Cache"] = "MISS"
    return payload


# Serve the redesigned Sukhad Yatra web app from web/ when present
_WEB_ROOT = Path(WEB_DIR)
if _WEB_ROOT.is_dir():
    @app.get("/", include_in_schema=False)
    def serve_index() -> FileResponse:
        return FileResponse(_WEB_ROOT / "index.html")

    @app.get("/manifest.json", include_in_schema=False)
    def serve_manifest() -> FileResponse:
        return FileResponse(_WEB_ROOT / "manifest.json", media_type="application/manifest+json")

    @app.get("/sw.js", include_in_schema=False)
    def serve_sw() -> FileResponse:
        return FileResponse(
            _WEB_ROOT / "sw.js",
            media_type="application/javascript",
            headers={"Cache-Control": "no-cache"},
        )

    @app.get("/icon.svg", include_in_schema=False)
    def serve_icon() -> FileResponse:
        return FileResponse(_WEB_ROOT / "icon.svg", media_type="image/svg+xml")

    app.mount("/static", StaticFiles(directory=str(_WEB_ROOT)), name="static")

    @app.get("/{asset_name}", include_in_schema=False)
    def serve_spa_or_root_asset(asset_name: str) -> Response:
        if ".." in asset_name or "\\" in asset_name or "\x00" in asset_name or asset_name.startswith("."):
            return JSONResponse({"detail": "Not found"}, status_code=404)
        candidate = (_WEB_ROOT / asset_name).resolve()
        if (
            candidate.is_file()
            and candidate.parent == _WEB_ROOT.resolve()
        ):
            return FileResponse(candidate)
        if asset_name.startswith("api/"):
            return JSONResponse({"detail": "Not found"}, status_code=404)
        return FileResponse(_WEB_ROOT / "index.html")
