"""FastAPI backend wrapping optimize_routes() so upstream API keys stay server-side."""

from __future__ import annotations

import logging
import os
import secrets
import threading
import time
from collections import defaultdict, deque
from datetime import date

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from pydantic import BaseModel, Field

from config import (
    DEFAULT_DEST_RADIUS_KM,
    DEFAULT_ORIGIN_RADIUS_KM,
    MAX_RAIL_PAIRS,
    MAX_TRAINS_TOTAL,
)
from models import PreferenceMode, TransportMode
from optimizer import optimize_routes
from providers import get_flight_provider, get_hub_provider, get_train_provider

load_dotenv()

logger = logging.getLogger(__name__)


def _redact_secrets(message: str) -> str:
    """Strip any configured secret env values from error details returned to clients."""
    redacted = message
    for env_key in ("IRCTC_DEV_API_KEY", "IGNAV_API_KEY", "APP_CLIENT_TOKEN"):
        secret = os.getenv(env_key, "").strip()
        if secret and len(secret) >= 4:
            redacted = redacted.replace(secret, "[REDACTED]")
    return redacted[:300]

# Disable interactive Swagger docs in production
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

RATE_LIMIT_PER_MIN = max(1, int(os.getenv("BACKEND_RATE_LIMIT_PER_MIN", "20")))
_rate_lock = threading.Lock()
_request_times: dict[str, deque[float]] = defaultdict(deque)


def _reset_rate_limiter() -> None:
    """Clear in-memory rate limit buckets (used by tests)."""
    with _rate_lock:
        _request_times.clear()


def _verify_client_and_rate_limit(
    request: Request,
    x_app_token: str | None = Header(default=None, alias="X-App-Token"),
) -> None:
    expected_token = os.getenv("APP_CLIENT_TOKEN", "").strip()
    if expected_token:
        provided = (x_app_token or "").strip()
        if not provided or not secrets.compare_digest(provided, expected_token):
            raise HTTPException(status_code=401, detail="Unauthorized: invalid X-App-Token")

    client_ip = request.client.host if request.client else "unknown"
    now = time.monotonic()
    cutoff = now - 60.0
    with _rate_lock:
        bucket = _request_times[client_ip]
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if len(bucket) >= RATE_LIMIT_PER_MIN:
            raise HTTPException(
                status_code=429,
                detail=f"Rate limit exceeded ({RATE_LIMIT_PER_MIN} requests/minute). Please retry shortly.",
            )
        bucket.append(now)


class OptimizeRequest(BaseModel):
    origin_city: str = Field(..., min_length=1, max_length=80)
    destination_city: str = Field(..., min_length=1, max_length=80)
    travel_date: date
    origin_radius_km: float = Field(default=DEFAULT_ORIGIN_RADIUS_KM, ge=1.0, le=500.0)
    dest_radius_km: float = Field(default=DEFAULT_DEST_RADIUS_KM, ge=1.0, le=500.0)
    preference: PreferenceMode = "balanced"
    mode_filter: TransportMode | None = "rail"
    max_budget_inr: float | None = Field(default=None, ge=0.0)
    preferred_classes: list[str] | None = None
    max_classes_per_train: int | None = Field(default=None, ge=1, le=6)
    strict_classes: bool = False
    max_rail_pairs: int = Field(default=MAX_RAIL_PAIRS, ge=1, le=20)
    max_trains_total: int = Field(default=MAX_TRAINS_TOTAL, ge=1, le=40)
    use_mock: bool = False


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/cities", dependencies=[Depends(_verify_client_and_rate_limit)])
def list_cities() -> dict[str, list[str]]:
    cities = sorted(c.name for c in get_hub_provider().load_cities())
    return {"cities": cities}


@app.post("/api/optimize", dependencies=[Depends(_verify_client_and_rate_limit)])
def optimize_endpoint(req: OptimizeRequest) -> dict[str, object]:
    pref_classes = (
        tuple(c.strip().upper() for c in req.preferred_classes if c.strip())
        if req.preferred_classes
        else None
    )
    try:
        result = optimize_routes(
            origin_city=req.origin_city.strip(),
            destination_city=req.destination_city.strip(),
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

    return result.model_dump(mode="json")
