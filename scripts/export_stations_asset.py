"""Export coordinate-verified Indian Railways stations from data/railways.db to CSV.

Generates data/india_stations.csv enriched with state names and city/legacy aliases
so Android (offline) and Python share one authoritative station directory sourced
directly from data/railways.db.
"""

from __future__ import annotations

import csv
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from config import DATA_DIR, RAILWAYS_DB_PATH
from providers.railway_db import LocalRailwayCatalog

OUTPUT_CSV = DATA_DIR / "india_stations.csv"


def export_stations(
    db_path: Path = RAILWAYS_DB_PATH,
    out_path: Path = OUTPUT_CSV,
) -> int:
    catalog = LocalRailwayCatalog(db_path=db_path)
    stations = catalog.load_station_directory(min_trains=1)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=["code", "name", "state", "latitude", "longitude", "train_count", "aliases"],
        )
        writer.writeheader()
        for st in stations:
            writer.writerow(
                {
                    "code": st.code or "",
                    "name": st.name,
                    "state": st.state,
                    "latitude": st.latitude,
                    "longitude": st.longitude,
                    "train_count": st.train_count,
                    "aliases": "|".join(st.aliases),
                }
            )
    return len(stations)


if __name__ == "__main__":
    count = export_stations()
    print(f"Exported {count} stations to {OUTPUT_CSV}")
