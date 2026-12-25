"""Local SQLite Indian Railways schedule, route, station directory, and fare estimator."""

from __future__ import annotations

import csv
import difflib
import math
import re
import sqlite3
import threading
from datetime import date
from pathlib import Path
from typing import Any

from config import CITIES_CSV_PATH, HUBS_CSV_PATH, RAILWAYS_DB_PATH, haversine_km
from models import CitySearchResult, Hub

_STATE_NORMALIZATION: dict[str, str] = {
    "Orissa": "Odisha",
    "Delhi NCT": "Delhi",
    "Pondicherry": "Puducherry",
    "Uttaranchal": "Uttarakhand",
}
_EXCLUDED_STATES = {"Bangladesh", "Pakistan", "Nepal", "Bhutan"}
_PRESERVE_UPPER = {
    "JN", "BG", "MG", "NG", "CSMT", "CSTM", "NDLS", "LTT", "MMCT", "BCT", "DD", "PT",
    "AC", "I", "II", "III", "NR", "NE", "SR", "WR", "CR", "ER", "KSR", "SMVB", "VT",
    "PH", "PF", "RD", "STN", "BDTS", "NZM", "ANVT", "DLI", "RKMP", "VGLJ", "SVDK",
}
_SMALL_WORDS = {"OF", "AND", "AT", "IN"}
_WORD_RE = re.compile(r"([A-Za-z]+)")
_PUNCT_RE = re.compile(r"[^a-z0-9]+")

# Legacy names & common search aliases for major Indian Railways stations
EXTRA_STATION_ALIASES: dict[str, tuple[str, ...]] = {
    "RPAR": ("Ropar",),
    "NDLS": ("Delhi", "New Delhi"),
    "DLI": ("Old Delhi", "Delhi Jn"),
    "NZM": ("Nizamuddin", "Delhi"),
    "ANVT": ("Anand Vihar", "Delhi"),
    "CSMT": ("Bombay", "Mumbai", "CSTM", "VT"),
    "MMCT": ("Bombay Central", "BCT", "Mumbai"),
    "LTT": ("Kurla", "Lokmanya Tilak", "Mumbai"),
    "DR": ("Dadar", "Mumbai"),
    "HWH": ("Calcutta", "Kolkata", "Howrah"),
    "SDAH": ("Calcutta", "Kolkata", "Sealdah"),
    "KOAA": ("Calcutta", "Chitpur"),
    "MAS": ("Madras", "Chennai Central", "Puratchi Thalaivar"),
    "MS": ("Madras", "Chennai Egmore"),
    "SBC": ("Bangalore", "KSR Bengaluru", "Bengaluru City"),
    "YPR": ("Bangalore", "Yeshwanthpur"),
    "SMVB": ("Bangalore", "Sir M Visvesvaraya"),
    "TVC": ("Trivandrum", "Thiruvananthapuram"),
    "PRYJ": ("Allahabad", "ALD"),
    "DDU": ("Mughalsarai", "MGS", "Deen Dayal Upadhyaya"),
    "BSB": ("Banaras", "Benaras", "Kashi"),
    "LKO": ("Charbagh", "Lucknow NR"),
    "LJN": ("Lucknow Junction", "Lucknow NE"),
    "CNB": ("Kanpur", "Cawnpore"),
    "GGN": ("Gurgaon",),
    "HYB": ("Hyderabad", "Deccan"),
    "SC": ("Hyderabad", "Secunderabad"),
    "VGLJ": ("Jhansi", "JHS", "Virangana Lakshmibai"),
    "RKMP": ("Habibganj", "HBJ", "Rani Kamalapati"),
    "ERS": ("Cochin", "Kochi", "Ernakulam"),
    "CAPE": ("Cape Comorin", "Kanyakumari"),
    "PUNE": ("Poona",),
    "VSKP": ("Vizag", "Waltair"),
    "MAQ": ("Mangalore",),
    "MYS": ("Mysore",),
    "CBE": ("Coimbatore",),
    "MDU": ("Madurai",),
    "BZA": ("Bezwada",),
    "ADI": ("Amdavad",),
    "ST": ("Surat",),
    "BRC": ("Baroda",),
    "PNBE": ("Patna",),
    "GKP": ("Gorakhpur",),
    "GHY": ("Gauhati",),
    "CDG": ("Mohali", "Panchkula"),
    "UMB": ("Ambala",),
    "SIR": ("Fatehgarh Sahib",),
    "PGT": ("Palghat",),
    "CLT": ("Calicut",),
    "TRV": ("Trivandrum",),
    "SVDK": ("Vaishno Devi", "Katra"),
}


def normalize_search_text(text: str) -> str:
    """Normalize punctuation/whitespace and lowercase for station search matching."""
    return " ".join(_PUNCT_RE.sub(" ", str(text or "").lower()).split())

# Module-level caches keyed by resolved DB path string for cross-request speed
_CACHE_LOCK = threading.Lock()
_STATION_DIR_CACHE: dict[str, list[CitySearchResult]] = {}
_STATION_COORDS_CACHE: dict[str, dict[str, tuple[float, float] | None]] = {}
_PAIR_COUNT_CACHE: dict[str, dict[tuple[str, str], int]] = {}
_GLOBAL_THREAD_LOCAL = threading.local()


def _format_station_name(raw_name: str) -> str:
    """Turn ALL-CAPS Indian Railways station names into clean readable title case."""
    cleaned = " ".join(str(raw_name or "").strip().split())
    if not cleaned:
        return ""
    if not cleaned.isupper():
        return cleaned

    def _convert(match: re.Match[str]) -> str:
        word = match.group(1)
        upper = word.upper()
        if upper == "JN":
            return "Jn"
        if upper in _PRESERVE_UPPER:
            return upper
        if upper in _SMALL_WORDS:
            return upper.lower()
        return word.capitalize()

    result = _WORD_RE.sub(_convert, cleaned)
    # Capitalize the very first character if it was a small word
    return result[0].upper() + result[1:] if result else cleaned


def _minutes_to_hhmm(minutes: int | None) -> str:
    """Format minutes since midnight to 'HH:MM'."""
    if minutes is None:
        return "00:00"
    mins = minutes % (24 * 60)
    return f"{mins // 60:02d}:{mins % 60:02d}"


def infer_classes_for_train_type(train_type: str) -> list[str]:
    """Infer supported reserved coach classes from the Indian Railways train type."""
    t = (train_type or "").strip().lower()
    if t in {"raj", "drnt"}:
        return ["3A", "2A", "1A"]
    if t in {"shtb", "vb"}:
        return ["CC", "EC"]
    if t == "jshtb":
        return ["CC", "2S"]
    if t == "gr":
        return ["3A", "CC"]
    return ["3A", "SL", "2A", "1A"]


def estimate_irctc_fare(
    class_code: str,
    distance_km: float,
    train_type: str = "Exp",
) -> float:
    """Estimate IRCTC reserved ticket fare (INR) from distance slabs and train type."""
    km = max(50.0, float(distance_km))
    cls = class_code.strip().upper()
    t = (train_type or "").strip().lower()

    is_sf = t in {"sf", "raj", "drnt", "shtb", "jshtb", "skr", "vb", "gr"}
    sf_low = 30.0 if is_sf else 0.0
    sf_ac = 45.0 if is_sf else 0.0

    if cls == "2S":
        fare = max(45.0, 28.0 + 0.34 * km + 15.0 + (15.0 if is_sf else 0.0))
    elif cls == "SL":
        fare = max(145.0, 95.0 + 0.50 * km + 20.0 + sf_low)
    elif cls == "3E":
        fare = max(380.0, (190.0 + 1.24 * km + 40.0 + sf_ac) * 1.05)
    elif cls == "3A":
        fare = max(440.0, (220.0 + 1.38 * km + 40.0 + sf_ac) * 1.05)
    elif cls == "2A":
        fare = max(650.0, (310.0 + 2.02 * km + 50.0 + sf_ac) * 1.05)
    elif cls == "1A":
        fare = max(1150.0, (520.0 + 3.45 * km + 60.0 + (75.0 if is_sf else 0.0)) * 1.05)
    elif cls == "CC":
        fare = max(260.0, (140.0 + 1.35 * km + 40.0 + sf_ac) * 1.05)
    elif cls == "EC":
        fare = max(580.0, (280.0 + 2.65 * km + 60.0 + (75.0 if is_sf else 0.0)) * 1.05)
    else:
        fare = max(250.0, 150.0 + 1.20 * km)

    if t == "gr" and cls == "3A":
        fare *= 0.72
    elif t in {"raj", "shtb", "drnt", "vb"}:
        fare *= 1.22

    return float(round(fare / 5.0) * 5)


class LocalRailwayCatalog:
    """Queries data/railways.db with thread-local pooled RO connections and RAM caches."""

    def __init__(self, db_path: Path = RAILWAYS_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self._db_key = str(self.db_path.resolve()) if self.db_path.exists() else str(self.db_path)

    def is_available(self) -> bool:
        """Return True if the local railways.db SQLite file exists."""
        return self.db_path.is_file()

    def _conn(self) -> sqlite3.Connection:
        conns: dict[str, sqlite3.Connection] | None = getattr(_GLOBAL_THREAD_LOCAL, "conns", None)
        if conns is None:
            conns = {}
            _GLOBAL_THREAD_LOCAL.conns = conns
        existing = conns.get(self._db_key)
        if existing is not None:
            return existing
        db_uri = f"{self.db_path.resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(db_uri, uri=True, timeout=15.0)
        try:
            conn.execute("PRAGMA mmap_size=67108864")
            conn.execute("PRAGMA cache_size=-16000")
            conn.execute("PRAGMA temp_store=MEMORY")
        except sqlite3.Error:
            pass
        conns[self._db_key] = conn
        return conn

    def station_coords(self, station_code: str) -> tuple[float, float] | None:
        """Look up (lat, lon) for a station code in railways.db (cached in memory)."""
        if not self.is_available():
            return None
        code = station_code.strip().upper()
        with _CACHE_LOCK:
            db_cache = _STATION_COORDS_CACHE.setdefault(self._db_key, {})
            if code in db_cache:
                return db_cache[code]
        row = self._conn().execute(
            "SELECT latitude, longitude FROM stations WHERE code = ?",
            (code,),
        ).fetchone()
        coords = (
            (float(row[0]), float(row[1]))
            if row and row[0] is not None and row[1] is not None
            else None
        )
        with _CACHE_LOCK:
            _STATION_COORDS_CACHE.setdefault(self._db_key, {})[code] = coords
        return coords

    def _load_enrichment_maps(
        self,
    ) -> tuple[dict[str, tuple[str, str]], list[tuple[str, str, float, float, list[str]]]]:
        """Load curated hub/city metadata to backfill missing station states & aliases."""
        hub_meta: dict[str, tuple[str, str]] = {}
        cities: list[tuple[str, str, float, float, list[str]]] = []
        if HUBS_CSV_PATH.is_file():
            with HUBS_CSV_PATH.open("r", encoding="utf-8", newline="") as handle:
                for row in csv.DictReader(handle):
                    if row.get("mode", "").strip().lower() != "rail":
                        continue
                    code = row.get("code", "").strip().upper()
                    if code:
                        hub_meta[code] = (
                            row.get("city", "").strip(),
                            row.get("state", "").strip(),
                        )
        if CITIES_CSV_PATH.is_file():
            with CITIES_CSV_PATH.open("r", encoding="utf-8", newline="") as handle:
                for row in csv.DictReader(handle):
                    name = row.get("city", "").strip()
                    state = row.get("state", "").strip()
                    try:
                        lat_c = float(row["latitude"])
                        lon_c = float(row["longitude"])
                    except (KeyError, ValueError):
                        continue
                    aliases = [a.strip() for a in row.get("aliases", "").split("|") if a.strip()]
                    if name:
                        cities.append((name, state, lat_c, lon_c, aliases))
        return hub_meta, cities

    def load_station_directory(self, min_trains: int = 1) -> list[CitySearchResult]:
        """Load and cache all coordinate-verified Indian passenger stations ordered by traffic."""
        if not self.is_available():
            return []
        with _CACHE_LOCK:
            cached = _STATION_DIR_CACHE.get(self._db_key)
        if cached is None:
            hub_meta, cities = self._load_enrichment_maps()
            city_aliases = {n.lower(): (st, al) for n, st, _la, _lo, al in cities}
            sql = """
                SELECT
                    s.code,
                    s.name,
                    s.state,
                    s.latitude,
                    s.longitude,
                    COUNT(DISTINCT st.train_number) AS train_count
                FROM stations s
                JOIN stops st ON st.station_code = s.code
                WHERE s.latitude BETWEEN 6.0 AND 37.6
                  AND s.longitude BETWEEN 68.0 AND 97.6
                GROUP BY s.code
                ORDER BY train_count DESC, s.name ASC
            """
            rows = self._conn().execute(sql).fetchall()
            directory: list[CitySearchResult] = []
            coord_cache: dict[str, tuple[float, float] | None] = {}
            for code, raw_name, raw_state, lat, lon, train_count in rows:
                state = str(raw_state or "").strip()
                if state in _EXCLUDED_STATES:
                    continue
                state = _STATE_NORMALIZATION.get(state, state)
                code_s = str(code).strip().upper()
                name_s = _format_station_name(str(raw_name or code_s))
                if not name_s or (name_s.upper() == code_s and int(train_count) < 5):
                    continue
                lat_f, lon_f = float(lat), float(lon)
                aliases: list[str] = []
                seen_al: set[str] = {name_s.lower(), code_s.lower()}

                def _add_al(val: str) -> None:
                    v = val.strip()
                    if v and v.lower() not in seen_al:
                        seen_al.add(v.lower())
                        aliases.append(v)

                if code_s in hub_meta:
                    h_city, h_state = hub_meta[code_s]
                    if not state and h_state:
                        state = _STATE_NORMALIZATION.get(h_state, h_state)
                    if h_city:
                        _add_al(h_city)
                        if h_city.lower() in city_aliases:
                            c_state, c_als = city_aliases[h_city.lower()]
                            if not state and c_state:
                                state = c_state
                            for al in c_als:
                                _add_al(al)

                for al in EXTRA_STATION_ALIASES.get(code_s, ()):
                    _add_al(al)

                if not state:
                    for _cn, c_st, c_la, c_lo, _cal in cities:
                        if abs(lat_f - c_la) <= 0.14 and abs(lon_f - c_lo) <= 0.14:
                            if haversine_km((lat_f, lon_f), (c_la, c_lo)) <= 15.0:
                                state = c_st
                                break

                coord_cache[code_s] = (lat_f, lon_f)
                directory.append(
                    CitySearchResult(
                        name=name_s,
                        state=state,
                        latitude=round(lat_f, 5),
                        longitude=round(lon_f, 5),
                        source="station",
                        code=code_s,
                        train_count=int(train_count),
                        aliases=aliases,
                    )
                )
            with _CACHE_LOCK:
                _STATION_DIR_CACHE[self._db_key] = directory
                _STATION_COORDS_CACHE.setdefault(self._db_key, {}).update(coord_cache)
            cached = directory

        if min_trains <= 1:
            return cached
        return [s for s in cached if s.train_count >= min_trains]

    def get_station_by_code(self, code: str) -> CitySearchResult | None:
        """Return CitySearchResult metadata for an exact station code if present."""
        needle = code.strip().upper()
        if not needle:
            return None
        for st in self.load_station_directory(min_trains=1):
            if st.code == needle:
                return st
        return None

    def find_station_hub(self, code: str) -> Hub | None:
        """Build a Hub object for any exact station code in railways.db."""
        st = self.get_station_by_code(code)
        if st is None:
            return None
        tier = "major" if st.train_count >= 60 else ("junction" if st.train_count >= 18 else "regional")
        clean_city = (
            re.sub(
                r"\s+(Jn|Junction|Cantt|Central|Terminus|Town|City|Road|Halt)$",
                "",
                st.name,
                flags=re.I,
            ).strip()
            or st.name
        )
        return Hub(
            code=st.code or "",
            name=st.name,
            city=clean_city,
            state=st.state,
            mode="rail",
            tier=tier,
            latitude=st.latitude,
            longitude=st.longitude,
        )

    def search_stations(self, query: str, limit: int = 12) -> list[CitySearchResult]:
        """Search stations directly from railways.db (exact code, prefix, multi-token, alias, fuzzy)."""
        if not self.is_available():
            return []
        cap = max(1, min(40, int(limit)))
        stations = self.load_station_directory(min_trains=1)
        needle = normalize_search_text(query)
        if not needle:
            return stations[:cap]

        tokens = needle.split()
        scored: list[tuple[tuple[int, int, int, str], CitySearchResult]] = []
        fuzzy_candidates: list[CitySearchResult] = []

        for st in stations:
            n_norm = normalize_search_text(st.name)
            c_norm = (st.code or "").lower()
            s_norm = normalize_search_text(st.state)
            al_norms = [normalize_search_text(a) for a in st.aliases]
            all_names = [n_norm, *al_norms]
            haystack_words = set(f"{n_norm} {' '.join(al_norms)} {c_norm} {s_norm}".split())

            rank: int | None = None
            if needle == c_norm:
                rank = 0
            elif needle == n_norm or needle in al_norms:
                rank = 0
            elif n_norm.startswith(needle) or any(a.startswith(needle) for a in al_norms):
                rank = 1
            elif c_norm.startswith(needle):
                rank = 2
            elif len(tokens) > 1 and all(
                any(w.startswith(tok) for w in haystack_words) for tok in tokens
            ):
                rank = 3
            elif any(f" {needle}" in nm for nm in all_names):
                rank = 3
            elif any(needle in nm for nm in all_names) or (
                len(needle) >= 3 and needle in s_norm
            ):
                rank = 4

            if rank is not None:
                # Within exact/prefix buckets prefer busier junctions first
                tie_len = 0 if rank == 0 and needle == c_norm else len(st.name)
                scored.append(((rank, -st.train_count, tie_len, n_norm), st))
            elif len(needle) >= 3 and st.train_count >= 3:
                fuzzy_candidates.append(st)

        scored.sort(key=lambda item: item[0])
        results = [item[1] for item in scored[:cap]]

        # Typo-tolerant fallback only when direct matches are sparse
        if len(results) < min(5, cap) and len(needle) >= 3 and fuzzy_candidates:
            seen_codes = {r.code for r in results if r.code}
            fuzzy_hits: list[tuple[tuple[float, int], CitySearchResult]] = []
            first_ch = needle[0]
            for st in fuzzy_candidates:
                if st.code in seen_codes:
                    continue
                n_norm = normalize_search_text(st.name)
                al_norms = [normalize_search_text(a) for a in st.aliases]
                check_pool = [n_norm, *al_norms]
                if not any(
                    abs(len(cand.split()[0]) - len(tokens[0])) <= 2
                    and (cand.startswith(first_ch) or needle[:2] in cand)
                    for cand in check_pool
                    if cand
                ):
                    continue
                best_ratio = 0.0
                for cand in check_pool:
                    if not cand:
                        continue
                    ratio = difflib.SequenceMatcher(None, needle, cand).ratio()
                    if ratio > best_ratio:
                        best_ratio = ratio
                    head = cand.split()[0]
                    if head and len(tokens) == 1:
                        hr = difflib.SequenceMatcher(None, needle, head).ratio()
                        if hr > best_ratio:
                            best_ratio = hr
                if best_ratio >= 0.72:
                    fuzzy_hits.append(((-round(best_ratio, 3), -st.train_count), st))
            fuzzy_hits.sort(key=lambda item: item[0])
            for _, st in fuzzy_hits:
                results.append(st)
                if len(results) >= cap:
                    break

        return results[:cap]

    def find_nearby_stations(
        self,
        point_coords: tuple[float, float],
        max_radius_km: float,
        min_trains: int = 4,
        limit: int = 8,
    ) -> list[Hub]:
        """Find active passenger stations from railways.db within max_radius_km using bbox prefilter."""
        if not self.is_available() or max_radius_km <= 0:
            return []
        lat0, lon0 = point_coords
        lat_delta = max_radius_km / 111.0
        cos_lat = max(0.15, math.cos(math.radians(lat0)))
        lon_delta = max_radius_km / (111.0 * cos_lat)
        lat_min, lat_max = lat0 - lat_delta, lat0 + lat_delta
        lon_min, lon_max = lon0 - lon_delta, lon0 + lon_delta

        matches: list[tuple[float, int, CitySearchResult]] = []
        for st in self.load_station_directory(min_trains=min_trains):
            if not (lat_min <= st.latitude <= lat_max and lon_min <= st.longitude <= lon_max):
                continue
            dist = haversine_km(point_coords, (st.latitude, st.longitude))
            if dist <= max_radius_km:
                matches.append((dist, -st.train_count, st))

        # Favor busy junctions nearby over tiny single-train halts
        matches.sort(
            key=lambda item: (
                item[0] - min(18.0, (-item[1]) * 0.25),
                item[0],
            )
        )
        hubs: list[Hub] = []
        for dist, neg_cnt, st in matches[:limit]:
            cnt = -neg_cnt
            tier = "major" if cnt >= 60 else ("junction" if cnt >= 18 else "regional")
            clean_city = re.sub(r"\s+(Jn|Junction|Cantt|Central|Terminus|Town|City)$", "", st.name, flags=re.I).strip() or st.name
            hubs.append(
                Hub(
                    code=st.code or "",
                    name=st.name,
                    city=clean_city,
                    state=st.state,
                    mode="rail",
                    tier=tier,
                    latitude=st.latitude,
                    longitude=st.longitude,
                )
            )
        return hubs

    def find_trains(
        self,
        origin_code: str,
        dest_code: str,
        travel_date: date,
        max_results: int = 6,
        reserved_only: bool = True,
    ) -> list[dict[str, Any]]:
        """Find direct trains operating between origin_code and dest_code on travel_date."""
        if not self.is_available():
            return []

        o_code = origin_code.strip().upper()
        d_code = dest_code.strip().upper()
        boarding_weekday = travel_date.weekday()

        sql = """
            SELECT
                t.train_number,
                t.train_name,
                t.train_type,
                t.distance_km AS train_total_km,
                t.running_mask,
                s1.departure_min,
                s1.arrival_min AS orig_arr_min,
                s1.journey_day AS orig_day,
                s1.distance_km AS orig_km,
                s2.arrival_min,
                s2.departure_min AS dest_dep_min,
                s2.journey_day AS dest_day,
                s2.distance_km AS dest_km
            FROM stops s1
            JOIN stops s2
                ON s1.train_number = s2.train_number
               AND s1.sequence < s2.sequence
            JOIN trains t
                ON t.train_number = s1.train_number
            WHERE s1.station_code = ?
              AND s2.station_code = ?
        """
        if reserved_only:
            sql += " AND t.is_reserved = 1"

        rows = self._conn().execute(sql, (o_code, d_code)).fetchall()
        if not rows:
            return []

        o_coords = self.station_coords(o_code)
        d_coords = self.station_coords(d_code)
        fallback_rail_km = (
            round(haversine_km(o_coords, d_coords) * 1.18)
            if o_coords and d_coords
            else 500
        )

        results: list[dict[str, Any]] = []
        for row in rows:
            (
                train_no,
                train_name,
                train_type,
                _train_total_km,
                running_mask,
                orig_dep,
                orig_arr,
                orig_day,
                orig_km,
                dest_arr,
                dest_dep,
                dest_day,
                dest_km,
            ) = row

            source_weekday = (boarding_weekday - (max(1, int(orig_day)) - 1)) % 7
            if not (int(running_mask) & (1 << source_weekday)):
                continue

            dep_min = orig_dep if orig_dep is not None else orig_arr
            arr_min = dest_arr if dest_arr is not None else dest_dep
            if dep_min is None or arr_min is None:
                continue

            day_diff = max(0, int(dest_day) - int(orig_day))
            duration_min = day_diff * 1440 + (int(arr_min) - int(dep_min))
            if duration_min <= 0:
                duration_min += 1440

            seg_km = int(dest_km) - int(orig_km)
            if seg_km <= 0:
                seg_km = fallback_rail_km

            results.append(
                {
                    "train_no": str(train_no),
                    "train_name": str(train_name),
                    "train_type": str(train_type),
                    "from_code": o_code,
                    "to_code": d_code,
                    "dep_time": _minutes_to_hhmm(dep_min),
                    "arr_time": _minutes_to_hhmm(arr_min),
                    "duration_minutes": duration_min,
                    "distance_km": seg_km,
                    "classes": infer_classes_for_train_type(str(train_type)),
                }
            )

        # Fastest trains first so API availability checks focus on best candidates
        results.sort(key=lambda item: (item["duration_minutes"], item["train_no"]))
        if max_results > 0:
            return results[:max_results]
        return results

    def pair_train_counts(
        self,
        origin_codes: list[str],
        dest_codes: list[str],
    ) -> dict[tuple[str, str], int]:
        """Count known direct trains between origin and destination stations (cached per pair)."""
        o_list = sorted({c.strip().upper() for c in origin_codes if c.strip()})
        d_list = sorted({c.strip().upper() for c in dest_codes if c.strip()})
        if not self.is_available() or not o_list or not d_list:
            return {}

        with _CACHE_LOCK:
            pair_cache = _PAIR_COUNT_CACHE.setdefault(self._db_key, {})
            missing_o: set[str] = set()
            missing_d: set[str] = set()
            out: dict[tuple[str, str], int] = {}
            for oc in o_list:
                for dc in d_list:
                    key = (oc, dc)
                    if key in pair_cache:
                        val = pair_cache[key]
                        if val > 0:
                            out[key] = val
                    else:
                        missing_o.add(oc)
                        missing_d.add(dc)

        if missing_o and missing_d:
            m_o = sorted(missing_o)
            m_d = sorted(missing_d)
            o_ph = ",".join("?" * len(m_o))
            d_ph = ",".join("?" * len(m_d))
            query = f"""
                SELECT a.station_code, b.station_code, COUNT(DISTINCT a.train_number)
                FROM stops a
                JOIN stops b
                  ON a.train_number = b.train_number
                 AND a.sequence < b.sequence
                WHERE a.station_code IN ({o_ph})
                  AND b.station_code IN ({d_ph})
                GROUP BY a.station_code, b.station_code
            """
            rows = self._conn().execute(query, (*m_o, *m_d)).fetchall()
            found: dict[tuple[str, str], int] = {
                (str(r[0]), str(r[1])): int(r[2]) for r in rows
            }
            with _CACHE_LOCK:
                pair_cache = _PAIR_COUNT_CACHE.setdefault(self._db_key, {})
                for oc in m_o:
                    for dc in m_d:
                        key = (oc, dc)
                        val = found.get(key, 0)
                        pair_cache[key] = val
                        if val > 0:
                            out[key] = val
        return out


def get_catalog_pair_counts(
    origin_codes: list[str],
    dest_codes: list[str],
    db_path: Path = RAILWAYS_DB_PATH,
) -> dict[tuple[str, str], int]:
    """Return known (origin, dest) direct train counts if railways.db is present."""
    catalog = LocalRailwayCatalog(db_path=db_path)
    if not catalog.is_available():
        return {}
    return catalog.pair_train_counts(origin_codes, dest_codes)
