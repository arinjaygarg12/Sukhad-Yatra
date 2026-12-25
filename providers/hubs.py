"""Pan-India hub & city directory provider (CSV + 8,100+ railways.db stations + live OSM geocoder)."""

from __future__ import annotations

import csv
import re
import threading
from pathlib import Path
from typing import Protocol

from config import CITIES_CSV_PATH, HUBS_CSV_PATH, RAILWAYS_DB_PATH
from models import CityLocation, CitySearchResult, Hub
from providers.geocoder import IndiaGeocoder
from providers.railway_db import LocalRailwayCatalog, normalize_search_text

_STATION_SUFFIX_CODE_RE = re.compile(r"^(.*?)\s*\(([A-Za-z0-9]{1,10})\)\s*$")


class HubProvider(Protocol):
    """Interface for resolving Indian cities and loading rail/airport hubs."""

    def load_cities(self) -> list[CityLocation]:
        """Return curated Indian cities."""
        ...

    def load_hubs(self) -> list[Hub]:
        """Return curated railway stations and airports."""
        ...

    def resolve_city(self, query: str) -> CityLocation:
        """Resolve a city name, alias, station name/code, or live geocoded Indian place."""
        ...


class CSVHubProvider:
    """3-tier pan-India city resolver backed by CSV, railways.db stations, and OSM geocoding."""

    def __init__(
        self,
        cities_path: Path = CITIES_CSV_PATH,
        hubs_path: Path = HUBS_CSV_PATH,
        railways_db_path: Path = RAILWAYS_DB_PATH,
        geocoder: IndiaGeocoder | None = None,
        enable_remote_geocoding: bool | None = None,
    ) -> None:
        self.cities_path = cities_path
        self.hubs_path = hubs_path
        self._catalog = LocalRailwayCatalog(db_path=railways_db_path)
        self._geocoder = (
            geocoder
            if geocoder is not None
            else IndiaGeocoder(enabled=enable_remote_geocoding)
        )
        self._lock = threading.Lock()
        self._cities_cache: list[CityLocation] | None = None
        self._city_lookup_exact: dict[str, CityLocation] | None = None
        self._hubs_cache: list[Hub] | None = None
        self._resolved_remote_cache: dict[str, CityLocation] = {}

    def load_cities(self) -> list[CityLocation]:
        """Load and cache curated Indian cities from CSV."""
        if self._cities_cache is not None:
            return list(self._cities_cache)

        with self._lock:
            if self._cities_cache is not None:
                return list(self._cities_cache)
            cities: list[CityLocation] = []
            exact: dict[str, CityLocation] = {}
            with self.cities_path.open("r", encoding="utf-8", newline="") as handle:
                for row in csv.DictReader(handle):
                    raw_aliases = row.get("aliases", "")
                    aliases = [a.strip() for a in raw_aliases.split("|") if a.strip()]
                    city = CityLocation(
                        name=row["city"].strip(),
                        state=row.get("state", "").strip(),
                        latitude=float(row["latitude"]),
                        longitude=float(row["longitude"]),
                        aliases=aliases,
                    )
                    cities.append(city)
                    exact[city.name.lower()] = city
                    for alias in aliases:
                        exact.setdefault(alias.lower(), city)
            self._cities_cache = cities
            self._city_lookup_exact = exact
            return list(cities)

    def load_hubs(self) -> list[Hub]:
        """Load and cache curated Indian railway junctions and airports from CSV."""
        if self._hubs_cache is not None:
            return list(self._hubs_cache)

        with self._lock:
            if self._hubs_cache is not None:
                return list(self._hubs_cache)
            hubs: list[Hub] = []
            with self.hubs_path.open("r", encoding="utf-8", newline="") as handle:
                for row in csv.DictReader(handle):
                    hubs.append(
                        Hub(
                            code=row["code"].strip().upper(),
                            name=row["name"].strip(),
                            city=row["city"].strip(),
                            state=row.get("state", "").strip(),
                            mode=row["mode"].strip().lower(),  # type: ignore[arg-type]
                            tier=row.get("tier", "major").strip().lower(),
                            latitude=float(row["latitude"]),
                            longitude=float(row["longitude"]),
                        )
                    )
            self._hubs_cache = hubs
            return list(hubs)

    def station_count(self) -> int:
        """Return count of indexed coordinate-verified railway stations in railways.db."""
        if not self._catalog.is_available():
            return 0
        return len(self._catalog.load_station_directory(min_trains=1))

    def remote_geocoding_enabled(self) -> bool:
        """Return True when live OSM Photon/Nominatim geocoding fallback is active."""
        return self._geocoder.enabled

    def nearby_db_rail_hubs(
        self,
        point_coords: tuple[float, float],
        max_radius_km: float,
        existing_codes: set[str] | None = None,
        min_trains: int = 4,
        limit: int = 6,
    ) -> list[Hub]:
        """Return active railways.db stations near point_coords not already in existing_codes."""
        skip = {c.upper() for c in (existing_codes or set())}
        found = self._catalog.find_nearby_stations(
            point_coords=point_coords,
            max_radius_km=max_radius_km,
            min_trains=min_trains,
            limit=limit + len(skip),
        )
        out: list[Hub] = []
        for hub in found:
            if hub.code in skip:
                continue
            out.append(hub)
            if len(out) >= limit:
                break
        return out

    def _score_text_match(
        self,
        needle: str,
        name: str,
        aliases: list[str] | None = None,
        code: str | None = None,
        train_count: int = 0,
        is_curated: bool = False,
    ) -> tuple[int, int, int, str] | None:
        """Return sortable rank tuple if candidate matches needle, else None."""
        n_low = name.lower()
        code_low = (code or "").lower()
        alias_lows = [a.lower() for a in (aliases or ())]

        if not needle:
            tier = 0 if is_curated else 1
            return (tier, -train_count, len(name), n_low)

        if needle == n_low or needle == code_low or needle in alias_lows:
            rank = 0
        elif n_low.startswith(needle) or any(a.startswith(needle) for a in alias_lows):
            rank = 1
        elif code_low.startswith(needle):
            rank = 2
        elif f" {needle}" in n_low or any(f" {needle}" in a for a in alias_lows):
            rank = 3
        elif needle in n_low or any(needle in a for a in alias_lows):
            rank = 4
        else:
            return None

        curated_bonus = 0 if is_curated else 1
        # Strong exact/prefix matches beat traffic count; within same bucket prefer busy cities
        return (rank, curated_bonus, -train_count, n_low)

    def get_station_hub(self, code: str) -> Hub | None:
        """Return a Hub for any exact station code present in railways.db."""
        return self._catalog.find_station_hub(code)

    def search_stations(
        self,
        query: str,
        limit: int = 12,
    ) -> list[CitySearchResult]:
        """Search stations directly from railways.db."""
        return self._catalog.search_stations(query, limit=limit)

    def search_cities(
        self,
        query: str,
        limit: int = 12,
        include_remote: str = "auto",
        mode: str = "all",
    ) -> list[CitySearchResult]:
        """Search railways.db stations first, optionally supplemented by cities & OSM geocoding.

        mode:
          - "stations": railways.db stations only (no curated-city-only or OSM entries)
          - "all": railways.db stations first, then unmatched curated cities & live OSM fallback
        include_remote:
          - "auto": call live OSM geocoder only when local strong matches < 5 and len(query) >= 3
          - "always": always supplement with live OSM geocoder when len(query) >= 2
          - "never": local railways.db + CSV only
        """
        cap = max(1, min(40, int(limit)))
        if mode == "stations":
            return self.search_stations(query, limit=cap)

        needle = " ".join(query.strip().lower().split())
        needle_norm = normalize_search_text(query)
        local_results: list[CitySearchResult] = []
        seen_names: set[str] = set()
        seen_codes: set[str] = set()

        # 1. Primary source: search directly across all 8,143 stations in railways.db
        if self._catalog.is_available():
            db_matches = self._catalog.search_stations(query, limit=cap)
            for st in db_matches:
                key = f"{normalize_search_text(st.name)}|{normalize_search_text(st.state)}"
                if key in seen_names or (st.code and st.code in seen_codes):
                    continue
                local_results.append(st)
                seen_names.add(key)
                if st.code:
                    seen_codes.add(st.code)

        # 2. Supplement with curated cities/aliases not already covered by station matches
        # (ensures airport-only / hill-station cities like Leh, Gangtok, Shillong, Port Blair appear)
        if needle and len(local_results) < cap:
            city_scored: list[tuple[tuple[int, int, str], CitySearchResult]] = []
            for city in self.load_cities():
                score = self._score_text_match(
                    needle_norm or needle,
                    city.name,
                    aliases=city.aliases,
                    train_count=250,
                    is_curated=True,
                )
                if score is None:
                    continue
                c_norm = normalize_search_text(city.name)
                if any(
                    normalize_search_text(ex.name) == c_norm
                    or c_norm in [normalize_search_text(a) for a in ex.aliases]
                    for ex in local_results
                ):
                    continue
                dedupe_key = f"{c_norm}|{normalize_search_text(city.state)}"
                if dedupe_key in seen_names:
                    continue
                city_scored.append(
                    (
                        (score[0], score[2], score[3]),
                        CitySearchResult(
                            name=city.name,
                            state=city.state,
                            latitude=round(city.latitude, 5),
                            longitude=round(city.longitude, 5),
                            source="city",
                            aliases=city.aliases,
                        ),
                    )
                )
                seen_names.add(dedupe_key)
            city_scored.sort(key=lambda pair: pair[0])
            for _, item in city_scored:
                local_results.append(item)
                if len(local_results) >= cap:
                    break
        elif not needle and len(local_results) < cap:
            # Fallback if railways.db is absent in a stripped test environment
            for city in self.load_cities():
                local_results.append(
                    CitySearchResult(
                        name=city.name,
                        state=city.state,
                        latitude=round(city.latitude, 5),
                        longitude=round(city.longitude, 5),
                        source="city",
                        aliases=city.aliases,
                    )
                )
                if len(local_results) >= cap:
                    break

        should_call_remote = False
        if self._geocoder.enabled and needle:
            if include_remote == "always" and len(needle) >= 2:
                should_call_remote = True
            elif include_remote == "auto" and len(needle) >= 3:
                strong_local = sum(
                    1
                    for r in local_results
                    if normalize_search_text(r.name).startswith(needle_norm)
                    or (r.code or "").lower() == needle_norm
                    or any(normalize_search_text(a).startswith(needle_norm) for a in r.aliases)
                )
                should_call_remote = strong_local < 5

        if should_call_remote:
            remote_matches = self._geocoder.search_places(query, limit=min(8, cap))
            for r in remote_matches:
                key = f"{normalize_search_text(r.name)}|{normalize_search_text(r.state)}"
                if key in seen_names:
                    continue
                if any(
                    normalize_search_text(ex.name) == normalize_search_text(r.name)
                    and abs(ex.latitude - r.latitude) < 0.08
                    and abs(ex.longitude - r.longitude) < 0.08
                    for ex in local_results
                ):
                    continue
                local_results.append(r)
                seen_names.add(key)
                if len(local_results) >= cap:
                    break

        return local_results[:cap]

    def resolve_city(self, query: str, station_code: str | None = None) -> CityLocation:
        """Resolve station code, 'Name (CODE)', station name, city/alias, or OSM place."""
        cleaned = " ".join(query.strip().split())
        explicit_code = (station_code or "").strip().upper()

        # Extract optional trailing station code e.g. "Kanpur Central (CNB)"
        paren_match = _STATION_SUFFIX_CODE_RE.match(cleaned)
        if paren_match:
            if not explicit_code:
                explicit_code = paren_match.group(2).upper()
            cleaned = paren_match.group(1).strip()

        # 0. Explicit station code selected from autocomplete always wins
        if explicit_code and self._catalog.is_available():
            st_exact = self._catalog.get_station_by_code(explicit_code)
            if st_exact is not None:
                return CityLocation(
                    name=st_exact.name,
                    state=st_exact.state,
                    latitude=st_exact.latitude,
                    longitude=st_exact.longitude,
                    aliases=[st_exact.code] if st_exact.code else [],
                )

        needle = cleaned.lower()
        needle_norm = normalize_search_text(cleaned)
        if not needle:
            raise ValueError("City or station name cannot be empty.")

        self.load_cities()
        exact_map = self._city_lookup_exact or {}

        # 1. Exact curated city or alias match (preserves established city centroids)
        if needle in exact_map:
            return exact_map[needle]

        # 2. Exact match in 8,143 railways.db stations (by station code or exact name/alias)
        # Takes priority over partial curated-city prefix matches (e.g. 'Panipat' vs 'Panaji')
        if self._catalog.is_available():
            st_by_code = self._catalog.get_station_by_code(cleaned.upper())
            if st_by_code is not None:
                return CityLocation(
                    name=st_by_code.name,
                    state=st_by_code.state,
                    latitude=st_by_code.latitude,
                    longitude=st_by_code.longitude,
                    aliases=[st_by_code.code] if st_by_code.code else [],
                )
            exact_station_hits = [
                st
                for st in self._catalog.load_station_directory(min_trains=1)
                if normalize_search_text(st.name) == needle_norm
                or normalize_search_text(st.name) == f"{needle_norm} jn"
                or normalize_search_text(st.name) == f"{needle_norm} railway station"
                or needle_norm in [normalize_search_text(a) for a in st.aliases]
            ]
            if exact_station_hits:
                exact_station_hits.sort(
                    key=lambda s: (0 if normalize_search_text(s.name) == needle_norm else 1, -s.train_count)
                )
                top = exact_station_hits[0]
                return CityLocation(
                    name=top.name,
                    state=top.state,
                    latitude=top.latitude,
                    longitude=top.longitude,
                    aliases=[top.code] if top.code else [],
                )

        # 3. Previously geocoded remote match in session memory
        with self._lock:
            cached_remote = self._resolved_remote_cache.get(needle)
        if cached_remote is not None:
            return cached_remote

        # 4. Single curated prefix match (preserves existing UX e.g. 'beng' -> 'Bengaluru')
        cities = self._cities_cache or []
        curated_prefix = [
            city
            for city in cities
            if any(
                c.startswith(needle)
                for c in [city.name.lower(), *(a.lower() for a in city.aliases)]
            )
        ]
        if len(curated_prefix) == 1:
            return curated_prefix[0]

        # 5. Best prefix/multi-token match in railways.db stations
        if self._catalog.is_available() and len(curated_prefix) == 0:
            db_hits = [
                st
                for st in self._catalog.search_stations(cleaned, limit=5)
                if normalize_search_text(st.name).startswith(f"{needle_norm} ")
                or normalize_search_text(st.name).startswith(needle_norm)
            ]
            if db_hits:
                top = db_hits[0]
                return CityLocation(
                    name=top.name,
                    state=top.state,
                    latitude=top.latitude,
                    longitude=top.longitude,
                    aliases=[top.code] if top.code else [],
                )

        # 6. Live external geocoding (Photon + Nominatim, restricted to India & cached 30d)
        if len(curated_prefix) == 0 and self._geocoder.enabled and len(needle) >= 2:
            remote = self._geocoder.geocode_city(cleaned)
            if remote is not None:
                with self._lock:
                    self._resolved_remote_cache[needle] = remote
                return remote

        if len(curated_prefix) > 1:
            names = ", ".join(m.name for m in curated_prefix[:5])
            raise ValueError(f"Ambiguous city {query!r}; did you mean one of: {names}?")

        raise ValueError(
            f"Unknown station or city {query!r}. Pick a station from autocomplete across India's 8,100+ railway stations."
        )
