"""Tests for 3-tier city search, live geocoding, dynamic hubs, caches, optimizer fixes, and web API."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import httpx
import pytest

from config import haversine_km
from optimizer import filter_hubs_within_radius, optimize_routes
from providers import (
    CSVHubProvider,
    DiskResponseCache,
    IndiaGeocoder,
    LocalRailwayCatalog,
    MockFlightProvider,
    MockTrainProvider,
    get_hub_provider,
)
from providers.geocoder import is_within_india_bounds


def test_station_directory_covers_thousands_of_indian_stations_cleanly() -> None:
    catalog = LocalRailwayCatalog()
    if not catalog.is_available():
        pytest.skip("data/railways.db not present")

    stations = catalog.load_station_directory(min_trains=1)
    assert len(stations) >= 7000
    assert all(is_within_india_bounds(s.latitude, s.longitude) for s in stations)
    assert all(s.state != "Bangladesh" for s in stations)
    assert all(s.state != "Orissa" for s in stations)

    dbg = catalog.get_station_by_code("DBG")
    assert dbg is not None
    assert "Darbhanga" in dbg.name
    assert dbg.train_count > 0

    cnb = catalog.get_station_by_code("CNB")
    assert cnb is not None
    assert cnb.name == "Kanpur Central"


def test_multi_tier_city_search_and_station_code_resolution() -> None:
    provider = CSVHubProvider(enable_remote_geocoding=False)
    # Curated cities + newly added state capitals / UTs
    assert provider.resolve_city("Rupnagar").name == "Ropar"
    assert provider.resolve_city("Gangtok").state == "Sikkim"
    assert provider.resolve_city("Leh").state == "Ladakh"
    assert provider.resolve_city("Shillong").state == "Meghalaya"
    assert provider.resolve_city("Port Blair").name == "Port Blair"

    # Search by station code & non-CSV railway town
    if LocalRailwayCatalog().is_available():
        by_code = provider.search_cities("DBG", limit=5, include_remote="never")
        assert any(r.code == "DBG" for r in by_code)

        by_name = provider.search_cities("Darbhanga", limit=8, include_remote="never")
        assert any("Darbhanga" in r.name for r in by_name)

        resolved_code = provider.resolve_city("UJN")
        assert "Ujjain" in resolved_code.name

        # Non-curated town resolves cleanly & optimizes end-to-end with dynamic hub discovery
        today = date.today()
        res = optimize_routes(
            origin_city="Darbhanga",
            destination_city="Ujjain",
            travel_date=today + timedelta(days=10),
            origin_radius_km=80.0,
            dest_radius_km=80.0,
            mode_filter="rail",
            hub_provider=provider,
            train_provider=MockTrainProvider(),
            flight_provider=MockFlightProvider(),
            reference_date=today,
        )
        assert res.routes
        assert res.included_origin_hubs
        assert res.included_dest_hubs


def test_geocoder_photon_nominatim_bbox_filter_and_cache(tmp_path: Path) -> None:
    calls: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if "photon.test" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "features": [
                        # Foreign point must be discarded
                        {
                            "properties": {"name": "Almora Foreign", "countrycode": "US", "osm_value": "town"},
                            "geometry": {"coordinates": [-120.0, 40.0]},
                        },
                        # Valid Indian town
                        {
                            "properties": {"name": "Almora", "state": "Uttarakhand", "countrycode": "IN", "osm_value": "town"},
                            "geometry": {"coordinates": [79.6591, 29.5892]},
                        },
                    ]
                },
            )
        return httpx.Response(200, json=[])

    cache = DiskResponseCache(db_path=tmp_path / "geo.sqlite")
    client = httpx.Client(transport=httpx.MockTransport(_handler))
    geo = IndiaGeocoder(
        enabled=True,
        photon_base_url="https://photon.test",
        nominatim_base_url="https://nominatim.test",
        min_request_interval_seconds=0.0,
        cache=cache,
        client=client,
    )

    first = geo.search_places("Almora", limit=5)
    assert len(first) == 1
    assert first[0].name == "Almora"
    assert first[0].state == "Uttarakhand"
    assert first[0].source == "osm"
    assert len(calls) == 1

    # Cached hit makes zero extra HTTP requests
    second = geo.search_places("Almora", limit=5)
    assert second == first
    assert len(calls) == 1

    # Nominatim fallback when Photon fails
    def _nom_handler(request: httpx.Request) -> httpx.Response:
        if "photon.test" in str(request.url):
            return httpx.Response(503, text="down")
        return httpx.Response(
            200,
            json=[
                {
                    "name": "Chikmagalur",
                    "lat": "13.3161",
                    "lon": "75.7720",
                    "address": {"state": "Karnataka"},
                }
            ],
        )

    geo_fb = IndiaGeocoder(
        enabled=True,
        photon_base_url="https://photon.test",
        nominatim_base_url="https://nominatim.test",
        min_request_interval_seconds=0.0,
        cache=cache,
        client=httpx.Client(transport=httpx.MockTransport(_nom_handler)),
    )
    loc = geo_fb.geocode_city("Chikmagalur")
    assert loc is not None
    assert loc.name == "Chikmagalur"
    assert loc.state == "Karnataka"
    cache.close()


def test_disk_cache_l1_l2_roundtrip_and_hub_singleton(tmp_path: Path) -> None:
    db = tmp_path / "cache.sqlite"
    c1 = DiskResponseCache(db_path=db)
    c1.set("hello", {"a": 1}, ttl_seconds=60)
    assert c1.get("hello") == {"a": 1}
    c1.close()

    # Fresh instance reads from L2 SQLite and warms L1
    c2 = DiskResponseCache(db_path=db)
    assert c2.get("hello") == {"a": 1}
    assert c2.get("hello") == {"a": 1}
    c2.clear()
    assert c2.get("hello") is None
    c2.close()

    assert get_hub_provider() is get_hub_provider()


def test_optimizer_same_city_validation_and_two_leg_generic_fallback() -> None:
    today = date.today()
    with pytest.raises(ValueError, match="different"):
        optimize_routes(
            origin_city="Ropar",
            destination_city="Rupnagar",
            travel_date=today + timedelta(days=10),
            hub_provider=CSVHubProvider(enable_remote_geocoding=False),
            train_provider=MockTrainProvider(),
            flight_provider=MockFlightProvider(),
            reference_date=today,
        )

    # Trigger 2-leg fallback with generic MockTrainProvider (regression test for flights= keyword bug)
    sparse_result = optimize_routes(
        origin_city="Leh",
        destination_city="Kanyakumari",
        travel_date=today + timedelta(days=10),
        origin_radius_km=200.0,
        dest_radius_km=120.0,
        mode_filter="rail",
        hub_provider=CSVHubProvider(enable_remote_geocoding=False),
        train_provider=MockTrainProvider(),
        flight_provider=MockFlightProvider(),
        reference_date=today,
    )
    assert sparse_result.origin_city.name == "Leh"


def test_dynamic_dual_radius_preserves_existing_ropar_and_kota_contracts() -> None:
    provider = CSVHubProvider(enable_remote_geocoding=False)
    ropar = provider.resolve_city("Ropar")
    hubs = provider.load_hubs()
    orig_in_80, _ = filter_hubs_within_radius(
        (ropar.latitude, ropar.longitude), hubs, 80.0, side="origin"
    )
    assert {h.code for h in orig_in_80 if h.mode == "rail"} == {
        "RPAR",
        "SIR",
        "CDG",
        "KLK",
        "RPJ",
        "LDH",
        "PTA",
        "UMB",
    }

    kota = provider.resolve_city("Kota")
    kota_in_80, _ = filter_hubs_within_radius(
        (kota.latitude, kota.longitude), hubs, 80.0, side="destination"
    )
    assert {h.code for h in kota_in_80} == {"KOTA", "DKNT", "BUDI", "RMA"}
    assert haversine_km((ropar.latitude, ropar.longitude), (kota.latitude, kota.longitude)) > 500


def test_server_new_endpoints_and_static_web_serving(monkeypatch: pytest.MonkeyPatch) -> None:
    fastapi = pytest.importorskip("fastapi")
    _ = fastapi
    from fastapi.testclient import TestClient
    import server

    monkeypatch.delenv("APP_CLIENT_TOKEN", raising=False)
    monkeypatch.setenv("CAPTCHA_ENABLED", "false")
    server._reset_rate_limiter()
    client = TestClient(server.app)

    meta = client.get("/api/meta")
    assert meta.status_code == 200
    m = meta.json()
    assert m["name"] == "Sukhad Yatra"
    assert m["capabilities"]["curated_cities"] >= 130
    assert m["capabilities"]["railway_stations"] >= 7000

    search = client.get("/api/cities/search?q=DBG&remote=never")
    assert search.status_code == 200
    assert any(r["code"] == "DBG" for r in search.json()["results"])

    nearby = client.get("/api/hubs/nearby?origin=Ropar&dest=Lucknow&origin_radius_km=80&dest_radius_km=80")
    assert nearby.status_code == 200
    nb = nearby.json()
    assert nb["corridor_km"] > 500
    assert len(nb["included_origin_hubs"]) >= 8

    # Optimize cache HIT check
    payload = {
        "origin_city": "Ropar",
        "destination_city": "Lucknow",
        "travel_date": (date.today() + timedelta(days=10)).isoformat(),
        "mode_filter": "rail",
        "use_mock": True,
    }
    r1 = client.post("/api/optimize", json=payload)
    assert r1.status_code == 200
    assert r1.headers.get("X-Cache") == "MISS"

    r2 = client.post("/api/optimize", json=payload)
    assert r2.status_code == 200
    assert r2.headers.get("X-Cache") == "HIT"

    # Web app HTML & static assets served cleanly
    index = client.get("/")
    assert index.status_code == 200
    assert "Sukhad Yatra" in index.text
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/styles.css").status_code == 200
    assert client.get("/static/india_geo.js").status_code == 200
    assert client.get("/manifest.json").status_code == 200
    assert client.get("/sw.js").status_code == 200
    assert client.get("/icon.svg").status_code == 200


def test_time_window_scoring_and_overnight_wrap() -> None:
    from optimizer import (
        _minutes_outside_window,
        _parse_optional_hhmm,
        compute_booking_reminders,
        optimize_routes,
    )

    assert _minutes_outside_window(_parse_optional_hhmm("22:30"), _parse_optional_hhmm("20:00"), _parse_optional_hhmm("06:00")) == 0
    assert _minutes_outside_window(_parse_optional_hhmm("04:15"), _parse_optional_hhmm("20:00"), _parse_optional_hhmm("06:00")) == 0
    assert _minutes_outside_window(_parse_optional_hhmm("14:00"), _parse_optional_hhmm("20:00"), _parse_optional_hhmm("06:00")) > 0

    with pytest.raises(ValueError, match="Invalid time"):
        _parse_optional_hhmm("25:99")

    # Soft time window biases matching evening/overnight departures ahead
    ref = date(2026, 12, 25)  # winter fog season
    res_soft = optimize_routes(
        origin_city="Ropar",
        destination_city="Lucknow",
        travel_date=ref + timedelta(days=10),
        mode_filter="rail",
        depart_after="20:00",
        depart_before="06:00",
        prefer_overnight=True,
        time_filter_strict=False,
        hub_provider=CSVHubProvider(enable_remote_geocoding=False),
        train_provider=MockTrainProvider(),
        flight_provider=MockFlightProvider(),
        reference_date=ref,
    )
    assert res_soft.routes
    assert res_soft.routes[0].time_window_match is True
    assert res_soft.routes[0].leave_home_time
    assert res_soft.routes[0].reach_hub_by_time
    assert res_soft.routes[0].final_arrival_time
    assert res_soft.routes[0].recommended_buffer_minutes >= 35  # winter fog buffer
    assert any("fog" in w.lower() for w in res_soft.routes[0].delay_warnings)

    # Strict filter hides routes outside window
    res_strict = optimize_routes(
        origin_city="Ropar",
        destination_city="Lucknow",
        travel_date=ref + timedelta(days=10),
        mode_filter="rail",
        depart_after="20:00",
        depart_before="06:00",
        time_filter_strict=True,
        hub_provider=CSVHubProvider(enable_remote_geocoding=False),
        train_provider=MockTrainProvider(),
        flight_provider=MockFlightProvider(),
        reference_date=ref,
    )
    assert res_strict.routes
    assert all(r.time_window_match for r in res_strict.routes)

    # Tatkal & 60-day ARP reminders
    info_open = compute_booking_reminders(ref + timedelta(days=10), reference_date=ref)
    assert info_open.arp_is_open is True
    assert info_open.tatkal_ac_open_ist.endswith("10:00 IST")
    assert info_open.tatkal_non_ac_open_ist.endswith("11:00 IST")

    info_future = compute_booking_reminders(ref + timedelta(days=75), reference_date=ref)
    assert info_future.arp_is_open is False
    assert info_future.arp_days_until_open == 15
    assert info_future.arp_open_ist.endswith("08:00 IST")


def test_api_optimize_accepts_time_window_and_returns_reminders(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    import server

    monkeypatch.delenv("APP_CLIENT_TOKEN", raising=False)
    monkeypatch.setenv("CAPTCHA_ENABLED", "false")
    server._reset_rate_limiter()
    client = TestClient(server.app)

    resp = client.post(
        "/api/optimize",
        json={
            "origin_city": "Ropar",
            "destination_city": "Lucknow",
            "travel_date": (date.today() + timedelta(days=10)).isoformat(),
            "mode_filter": "rail",
            "depart_after": "20:00",
            "depart_before": "06:00",
            "prefer_overnight": True,
            "use_mock": True,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["booking_info"]["tatkal_ac_open_ist"].endswith("10:00 IST")
    assert body["routes"][0]["time_window_match"] is True
    assert body["routes"][0]["reach_hub_by_time"]
