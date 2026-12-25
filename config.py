"""Configuration constants, CSV data paths, booking windows, and scoring defaults."""

from __future__ import annotations

import math
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

from models import PreferenceMode, TransportMode

load_dotenv()

PROJECT_ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
DATA_DIR = PROJECT_ROOT / "data"
WEB_DIR = PROJECT_ROOT / "web"
CACHE_DIR = Path(
    os.getenv(
        "CACHE_DIR",
        str(
            Path.home() / ".journey_optimizer_cache"
            if getattr(sys, "_MEIPASS", None)
            else Path(__file__).resolve().parent / ".cache"
        ),
    )
)
CITIES_CSV_PATH = Path(os.getenv("CITIES_CSV_PATH", str(DATA_DIR / "india_cities.csv")))
HUBS_CSV_PATH = Path(os.getenv("HUBS_CSV_PATH", str(DATA_DIR / "india_hubs.csv")))
RAILWAYS_DB_PATH = Path(os.getenv("RAILWAYS_DB_PATH", str(DATA_DIR / "railways.db")))

DEFAULT_ORIGIN_CITY = os.getenv("DEFAULT_ORIGIN_CITY", "Ropar")
DEFAULT_DESTINATION_CITY = os.getenv("DEFAULT_DESTINATION_CITY", "Lucknow")

DEFAULT_ORIGIN_RADIUS_KM = float(
    os.getenv("ORIGIN_RADIUS_KM", os.getenv("MAX_RADIUS_KM", "80.0"))
)
DEFAULT_DEST_RADIUS_KM = float(
    os.getenv("DEST_RADIUS_KM", os.getenv("MAX_RADIUS_KM", "80.0"))
)

# Query-driven hub & pair pruning safeguards
MAX_HUBS_PER_MODE = max(8, int(os.getenv("MAX_HUBS_PER_MODE", "8")))
MAX_RAIL_PAIRS = max(6, int(os.getenv("MAX_RAIL_PAIRS", "6")))
MIN_RAIL_RESULTS = max(6, int(os.getenv("MIN_RAIL_RESULTS", "6")))
# Conserve flight API credits by querying only the top 1 best airport corridor per search
MAX_FLIGHT_PAIRS = int(os.getenv("MAX_FLIGHT_PAIRS", "1"))
MAX_CORRIDOR_DETOUR_RATIO = 1.45

# Pro tier (1000 req/min): no client-side per-minute throttling; cap candidate trains at 20
IRCTC_DEV_REQUESTS_PER_MINUTE = 0
MAX_TRAINS_TOTAL = int(os.getenv("IRCTC_DEV_MAX_TRAINS_TOTAL", "20"))

# Class priority per user preference (saves availability credits by checking relevant classes first)
PREFERENCE_CLASS_ORDER: dict[PreferenceMode, tuple[str, ...]] = {
    "balanced": ("3A", "SL", "2A", "CC", "3E"),
    "cheapest": ("SL", "2S", "3E", "3A", "CC"),
    "fastest": ("CC", "EC", "3A", "2A", "1A"),
    "reliable": ("3A", "2A", "1A", "CC", "SL"),
}

# Standard advance booking windows (Indian Railways ARP = 60 days, Flights = 180 days)
TRAIN_BOOKING_WINDOW_DAYS = 60
FLIGHT_BOOKING_WINDOW_DAYS = 180

# Standard local transfer assumption: bus + auto at Rs 4/km (both first-mile and last-mile)
LOCAL_TRANSFER_RATE_PER_KM = float(os.getenv("FIRST_MILE_RATE_PER_KM", "4.0"))
FIRST_MILE_RATE_PER_KM = LOCAL_TRANSFER_RATE_PER_KM
LOCAL_TRANSFER_DETOUR_FACTOR = 1.25
LOCAL_TRANSFER_AVG_SPEED_KMH = 32.0

# Boarding / security check-in buffers per mode and minimum connecting hub buffer (1.5 hr)
HUB_BUFFER_MINUTES: dict[TransportMode, int] = {
    "rail": 20,
    "flight": 90,
}
MIN_CONNECTING_BUFFER_MINUTES = 90
MAX_CONNECTING_WAIT_MINUTES = 720

# Scoring weights (lower composite score = better route)
PREFERENCE_WEIGHTS: dict[PreferenceMode, dict[str, float]] = {
    "balanced": {"cost": 0.35, "time": 0.35, "waitlist": 0.30},
    "cheapest": {"cost": 0.60, "time": 0.15, "waitlist": 0.25},
    "fastest": {"cost": 0.15, "time": 0.65, "waitlist": 0.20},
    "reliable": {"cost": 0.25, "time": 0.20, "waitlist": 0.55},
}


def haversine_km(
    origin: tuple[float, float],
    destination: tuple[float, float],
) -> float:
    """Compute great-circle distance in kilometers between two (lat, lon) points."""
    earth_radius_km = 6371.0
    lat1, lon1 = map(math.radians, origin)
    lat2, lon2 = map(math.radians, destination)

    dlat = lat2 - lat1
    dlon = lon2 - lon1
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    )
    return 2 * earth_radius_km * math.asin(math.sqrt(a))


# Optional FastAPI backend URL (when set, GUI/APK call this server instead of upstream keys)
BACKEND_URL = os.getenv("BACKEND_URL", "").strip().rstrip("/")
APP_CLIENT_TOKEN = os.getenv("APP_CLIENT_TOKEN", "").strip()

# Live pan-India city geocoding (OpenStreetMap Photon + Nominatim fallback)
ENABLE_REMOTE_GEOCODING = os.getenv("DISABLE_REMOTE_GEOCODING", "false").strip().lower() not in {
    "1",
    "true",
    "yes",
    "on",
}
PHOTON_BASE_URL = os.getenv("PHOTON_BASE_URL", "https://photon.komoot.io").strip().rstrip("/")
NOMINATIM_BASE_URL = os.getenv(
    "NOMINATIM_BASE_URL", "https://nominatim.openstreetmap.org"
).strip().rstrip("/")
GEOCODE_CACHE_TTL_SECONDS = max(
    3600, int(float(os.getenv("GEOCODE_CACHE_DAYS", "30")) * 86400)
)

# API response caching, CAPTCHA & CORS
OPTIMIZE_RESPONSE_CACHE_TTL_SECONDS = max(
    0, int(os.getenv("OPTIMIZE_RESPONSE_CACHE_TTL_SECONDS", "120"))
)
CAPTCHA_ENABLED = os.getenv("CAPTCHA_ENABLED", "true").strip().lower() not in {
    "0",
    "false",
    "no",
    "off",
}
CORS_ORIGINS = [
    o.strip()
    for o in os.getenv(
        "CORS_ORIGINS",
        "http://localhost:8000,http://127.0.0.1:8000,http://localhost:5173,http://127.0.0.1:5173",
    ).split(",")
    if o.strip() and o.strip().lower() != "null"
]


def is_safe_http_url(url: str) -> bool:
    """Allow https:// anywhere and http:// only for local loopback dev/test endpoints."""
    from urllib.parse import urlparse

    parsed = urlparse((url or "").strip())
    if parsed.scheme == "https":
        return bool(parsed.netloc)
    if parsed.scheme == "http":
        host = (parsed.hostname or "").lower()
        return host in {"localhost", "127.0.0.1", "::1"}
    return False


def use_mock_providers() -> bool:
    """Return True only when mock providers are explicitly enabled via env."""
    return os.getenv("USE_MOCK_PROVIDERS", "false").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
