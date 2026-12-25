# Sukhad Yatra — Pan-India Journey Optimizer

A redesigned **Web**, **Desktop**, and **Android** journey optimizer that finds practical train and flight routes across India—including nearby station alternatives, 2-leg connecting journeys, and door-to-door cost/time comparison.

## Features

- **Redesigned Transit Atlas Web App (`web/`):** Split-pane HiDPI India map + ranked route cards, proportional door-to-door timeline bars, expandable cost waterfalls, side-by-side comparison table, nearby hub inspector, dark/light themes, keyboard shortcuts, shareable search links, saved journeys, and installable PWA shell.
- **Pan-India City Fetching (3-Tier Directory):**
  1. **Curated cities & aliases** (`data/india_cities.csv` — 140+ cities, state capitals, UTs, and tourist destinations including Ropar/Rupnagar, Bengaluru/Bangalore, Varanasi/Banaras, Leh, Gangtok, Shillong, Imphal, Port Blair).
  2. **All 8,142 coordinate-verified Indian Railways stations** automatically indexed from `data/railways.db` (searchable by city name, station name, or station code like `DBG`, `UJN`, `NDLS`).
  3. **Live OpenStreetMap Geocoding fallback** (`providers/geocoder.py` — Photon + Nominatim, restricted to India and cached 30 days in SQLite) for towns, hill stations, and districts not in the railway index.
- **Dynamic Nearby Station Discovery:** Automatically pulls active passenger stations from `data/railways.db` within your chosen radius whenever a searched town has no curated hub nearby.
- **Smart Route Ranking & 2-Leg Transfers:** Compares door-to-door travel time, total cost (including estimated ₹4/km first-mile/last-mile travel), and quota-aware waitlist odds (`AVL`, `CNF`, `RAC`, `GNWL`, `RLWL`, `PQWL`, `TQWL`, `REGRET`).
- **Performance Optimizations:** L1 RAM LRU + L2 WAL SQLite response cache, thread-local pooled `railways.db` connections with `mmap`, cached station coordinates & pair counts, HTTP keep-alive connection pooling, parallel rail + flight fetching, GZip compression, and short-TTL `/api/optimize` response caching.
- **Booking Window Guards:** Enforces Indian Railways' 60-day ARP and 180-day flight window automatically with clear notices.
- **Demo / Mock Mode:** Explore realistic pan-India schedules immediately without API keys (auto-enabled on the web app when no live keys are configured).

## Quick Start (Web + API)

```bash
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env        # Add IRCTC_DEV_API_KEY / IGNAV_API_KEY (optional)
uvicorn server:app --reload
```

Open **http://127.0.0.1:8000** in your browser.

### Desktop GUI & CLI

- **Desktop (Tkinter):** `python gui.py` (or `run_gui.bat` on Windows)
- **CLI:** `python main.py --origin Ropar --dest Lucknow --days-ahead 10 --mock`
- **Android APK:** Available under [Releases](https://github.com/i-am-programmer-9/Sukhad-Yatra/releases) (source under `android/`).

## API Endpoints

| Endpoint | Description |
| --- | --- |
| `GET /health` | Health check |
| `GET /api/meta` | Defaults, booking windows, city/station coverage stats, live key flags |
| `GET /api/cities` | Sorted curated city names (backward-compatible) |
| `GET /api/cities/search?q=&limit=12&remote=auto` | Fuzzy search across curated cities, 8,100+ stations, and live OSM geocoding |
| `GET /api/hubs/nearby?origin=&dest=&origin_radius_km=80&dest_radius_km=80` | Preview included/excluded hubs & corridor distance live on the map |
| `POST /api/optimize` | Ranked door-to-door train/flight routes (supports `X-Cache: HIT/MISS`) |

## Deploy

Includes ready-to-use `Dockerfile` and `render.yaml` Blueprint for deploying the combined FastAPI backend + Web App in one service.

## Tech Stack

- **Web:** Vanilla ES Modules, HiDPI Canvas Atlas Map, CSS Design System, PWA Service Worker
- **Backend:** Python, FastAPI, Pydantic, httpx, SQLite (WAL + mmap)
- **Desktop:** Python, Tkinter
- **Android:** Kotlin, Jetpack Compose

## Disclaimer

This project is **not affiliated with, endorsed by, or officially connected to IRCTC, Indian Railways, DGCA or any airline**. It is built solely for informational and planning purposes. Always verify final details and book tickets directly through official booking portals before travelling.
