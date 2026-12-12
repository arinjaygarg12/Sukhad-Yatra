"""Unit tests for CSV hub directory, dual-radius 3-leg routing, WL rules, and pan-India queries."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import httpx
import pytest

from config import haversine_km, use_mock_providers
from gui import (
    format_route_breakdown,
    format_route_row,
    parse_class_choice,
    status_tag_for,
)
from main import parse_travel_date_input
from models import AvailabilityStatus
from optimizer import (
    calculate_waitlist_penalty,
    filter_hubs_within_radius,
    is_viable_availability,
    optimize_routes,
    select_candidate_hub_pairs,
)
from providers import (
    CSVHubProvider,
    DiskResponseCache,
    IgnavFlightProvider,
    IrctcDevTrainProvider,
    LocalRailwayCatalog,
    MockFlightProvider,
    MockTrainProvider,
    StandardFirstMileProvider,
    get_flight_provider,
    get_train_provider,
)
from providers.railway_db import estimate_irctc_fare
from providers.trains import parse_irctc_availability


def test_csv_hub_provider_loads_cities_and_resolves_aliases() -> None:
    """CSV hub provider resolves city names and aliases across India."""
    provider = CSVHubProvider()
    cities = provider.load_cities()
    hubs = provider.load_hubs()

    assert len(cities) >= 40
    assert len(hubs) >= 100
    assert provider.resolve_city("Rupnagar").name == "Ropar"
    assert provider.resolve_city("Bangalore").name == "Bengaluru"
    assert provider.resolve_city("Banaras").name == "Varanasi"


def test_dual_radius_80km_around_ropar_and_lucknow() -> None:
    """At 80 km, Lucknow includes LKO/LJN/BBK/ON/CNB/KNU while excluding Ayodhya (AYC/AY/AYJ)."""
    provider = CSVHubProvider()
    ropar = provider.resolve_city("Ropar")
    lucknow = provider.resolve_city("Lucknow")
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
    assert "IXC" in {h.code for h in orig_in_80 if h.mode == "flight"}

    dest_in_80, dest_out_80 = filter_hubs_within_radius(
        (lucknow.latitude, lucknow.longitude), hubs, 80.0, side="destination"
    )
    dest_codes_80 = {h.code for h in dest_in_80}
    assert {"LKO", "LJN", "BBK", "ON", "CNB", "KNU"}.issubset(dest_codes_80)
    assert "AYC" not in dest_codes_80
    assert "AY" not in dest_codes_80

    dest_in_140, _ = filter_hubs_within_radius(
        (lucknow.latitude, lucknow.longitude), hubs, 140.0, side="destination"
    )
    assert {"AYC", "AY", "AYJ"}.issubset({h.code for h in dest_in_140})
    assert dest_out_80[0].distance_from_destination_km > 80.0


def test_three_leg_cost_and_duration_combines_first_and_last_mile() -> None:
    """3-leg route totals include first-mile + main leg + last-mile (at Rs 4/km) + buffer."""
    today = date.today()
    res = optimize_routes(
        origin_city="Ropar",
        destination_city="Lucknow",
        travel_date=today + timedelta(days=10),
        origin_radius_km=80.0,
        dest_radius_km=80.0,
        max_hubs_per_mode=8,
        max_rail_pairs=48,
        train_provider=MockTrainProvider(),
        flight_provider=MockFlightProvider(),
        reference_date=today,
    )
    assert res.routes
    kanpur_routes = [r for r in res.routes if r.dest_hub.code == "CNB"]
    assert kanpur_routes

    sample = kanpur_routes[0]
    assert sample.first_mile_leg.direction == "first_mile"
    assert sample.last_mile_leg.direction == "last_mile"
    assert sample.last_mile_leg.rate_per_km == 4.0
    assert sample.total_cost_inr == pytest.approx(
        sample.first_mile_leg.cost_inr
        + sample.transit_leg.cost_inr
        + sample.last_mile_leg.cost_inr
    )
    assert sample.total_duration_minutes == (
        sample.first_mile_leg.duration_minutes
        + sample.buffer_minutes
        + sample.transit_leg.duration_minutes
        + sample.last_mile_leg.duration_minutes
    )


def test_pan_india_city_pair_works_end_to_end() -> None:
    """Any major Indian city pair (e.g. Delhi->Varanasi, Mumbai->Pune) optimizes cleanly."""
    today = date.today()

    del_vns = optimize_routes(
        origin_city="Delhi",
        destination_city="Varanasi",
        travel_date=today + timedelta(days=30),
        origin_radius_km=80.0,
        dest_radius_km=80.0,
        train_provider=MockTrainProvider(),
        flight_provider=MockFlightProvider(),
        reference_date=today,
    )
    assert del_vns.routes
    assert any(r.transit_leg.mode == "rail" for r in del_vns.routes)
    assert any(r.transit_leg.mode == "flight" for r in del_vns.routes)

    bom_pnq = optimize_routes(
        origin_city="Mumbai",
        destination_city="Pune",
        travel_date=today + timedelta(days=15),
        origin_radius_km=80.0,
        dest_radius_km=80.0,
        train_provider=MockTrainProvider(),
        flight_provider=MockFlightProvider(),
        reference_date=today,
    )
    assert bom_pnq.routes
    assert all(r.transit_leg.mode == "rail" for r in bom_pnq.routes)


def test_anti_backtracking_prunes_excessive_detours() -> None:
    """Hub pair selection skips zero-distance and extreme backtracking pairs."""
    provider = CSVHubProvider()
    mumbai = provider.resolve_city("Mumbai")
    pune = provider.resolve_city("Pune")
    hubs = provider.load_hubs()

    orig_hubs, _ = filter_hubs_within_radius(
        (mumbai.latitude, mumbai.longitude), hubs, 80.0, side="origin"
    )
    dest_hubs, _ = filter_hubs_within_radius(
        (pune.latitude, pune.longitude), hubs, 80.0, side="destination"
    )
    pairs = select_candidate_hub_pairs(
        (mumbai.latitude, mumbai.longitude),
        (pune.latitude, pune.longitude),
        orig_hubs,
        dest_hubs,
    )
    assert pairs
    assert all(o.code != d.code for o, d in pairs)
    # Short Mumbai-Pune distance (<180 km) should not pair BOM->PNQ flights
    assert all(o.mode == "rail" for o, _ in pairs)


def test_modern_waitlist_penalty_by_quota_and_regret() -> None:
    """Penalties follow CNF < RAC < GNWL < RLWL < PQWL < TQWL < REGRET."""
    p_cnf = calculate_waitlist_penalty(AvailabilityStatus.confirmed())
    p_rac = calculate_waitlist_penalty(AvailabilityStatus.rac(4))
    p_gnwl = calculate_waitlist_penalty(AvailabilityStatus.waitlist(10, "GNWL"))
    p_rlwl = calculate_waitlist_penalty(AvailabilityStatus.waitlist(10, "RLWL"))
    p_pqwl = calculate_waitlist_penalty(AvailabilityStatus.waitlist(10, "PQWL"))
    p_tqwl = calculate_waitlist_penalty(AvailabilityStatus.waitlist(10, "TQWL"))
    p_regret = calculate_waitlist_penalty(AvailabilityStatus.regret())

    assert p_cnf == 0.0
    assert 0.0 < p_rac < p_gnwl < p_rlwl < p_pqwl < p_tqwl < p_regret


def test_booking_windows_60_days_trains_and_180_days_flights() -> None:
    """Trains open up to 60d ahead; 61-180d shows flights only; >180d or <0d raises."""
    today = date.today()
    mock_trains = MockTrainProvider()
    mock_flights = MockFlightProvider()

    res_45 = optimize_routes(
        origin_city="Ropar",
        destination_city="Lucknow",
        travel_date=today + timedelta(days=45),
        train_provider=mock_trains,
        flight_provider=mock_flights,
        reference_date=today,
    )
    assert res_45.days_ahead == 45
    assert res_45.warnings == []
    assert any(r.transit_leg.mode == "rail" for r in res_45.routes)
    assert any(r.transit_leg.mode == "flight" for r in res_45.routes)

    res_120 = optimize_routes(
        origin_city="Ropar",
        destination_city="Lucknow",
        travel_date=today + timedelta(days=120),
        train_provider=mock_trains,
        flight_provider=mock_flights,
        reference_date=today,
    )
    assert res_120.days_ahead == 120
    assert res_120.warnings
    assert "60 days" in res_120.warnings[0]
    assert res_120.routes
    assert all(r.transit_leg.mode == "flight" for r in res_120.routes)

    with pytest.raises(ValueError, match="past"):
        optimize_routes(
            travel_date=today - timedelta(days=1),
            train_provider=mock_trains,
            flight_provider=mock_flights,
            reference_date=today,
        )

    with pytest.raises(ValueError, match="180-day"):
        optimize_routes(
            travel_date=today + timedelta(days=181),
            train_provider=mock_trains,
            flight_provider=mock_flights,
            reference_date=today,
        )


def test_parse_travel_date_input_formats() -> None:
    """CLI date parser accepts ISO dates and +N day offsets within 0..180 days."""
    ref = date(2026, 12, 6)
    assert parse_travel_date_input("2026-12-20", today=ref) == date(2026, 12, 20)
    assert parse_travel_date_input("+60", today=ref) == ref + timedelta(days=60)
    assert parse_travel_date_input("180", today=ref) == ref + timedelta(days=180)

    with pytest.raises(ValueError):
        parse_travel_date_input("+181", today=ref)


def test_live_provider_stubs_require_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    """Live provider stubs surface clear errors when credentials are missing."""
    monkeypatch.delenv("IRCTC_DEV_API_KEY", raising=False)
    monkeypatch.delenv("IGNAV_API_KEY", raising=False)

    provider = CSVHubProvider()
    rail_hubs = {h.code: h for h in provider.load_hubs() if h.mode == "rail"}
    flight_hubs = {h.code: h for h in provider.load_hubs() if h.mode == "flight"}

    train_provider = get_train_provider(force_mock=False)
    flight_provider = get_flight_provider(force_mock=False)
    assert isinstance(train_provider, IrctcDevTrainProvider)
    assert isinstance(flight_provider, IgnavFlightProvider)

    future_date = date.today() + timedelta(days=5)
    with pytest.raises(RuntimeError, match="IRCTC_DEV_API_KEY"):
        train_provider.search_trains(rail_hubs["CDG"], rail_hubs["LKO"], future_date)
    with pytest.raises(RuntimeError, match="IGNAV_API_KEY"):
        flight_provider.search_flights(flight_hubs["IXC"], flight_hubs["LKO"], future_date)


def test_first_mile_and_last_mile_rates() -> None:
    """Local transfer provider applies Rs 4/km consistently to both ends."""
    csv_hubs = {h.code: h for h in CSVHubProvider().load_hubs()}
    transfer = StandardFirstMileProvider()
    ropar = CSVHubProvider().resolve_city("Ropar")
    lucknow = CSVHubProvider().resolve_city("Lucknow")

    first = transfer.get_transfer((ropar.latitude, ropar.longitude), csv_hubs["CDG"], "first_mile")
    last = transfer.get_transfer((lucknow.latitude, lucknow.longitude), csv_hubs["CNB"], "last_mile")

    assert first.cost_inr == round(first.road_distance_km * 4.0, 2)
    assert last.cost_inr == round(last.road_distance_km * 4.0, 2)
    assert haversine_km((lucknow.latitude, lucknow.longitude), (csv_hubs["CNB"].latitude, csv_hubs["CNB"].longitude)) < 80.0


def test_avl_seat_count_display_and_kota_support() -> None:
    """Confirmed routes display 'AVL - <seats>' and Kota routes resolve nearby stations."""
    today = date.today()
    res = optimize_routes(
        origin_city="Ropar",
        destination_city="Kota",
        travel_date=today + timedelta(days=10),
        origin_radius_km=80.0,
        dest_radius_km=80.0,
        train_provider=MockTrainProvider(),
        flight_provider=MockFlightProvider(),
        reference_date=today,
    )
    assert {h.code for h in res.included_dest_hubs} == {"KOTA", "DKNT", "BUDI", "RMA"}
    assert res.excluded_dest_hubs[0].code == "SWM"

    avl_routes = [r for r in res.routes if r.transit_leg.availability.status_type == "AVL"]
    assert avl_routes
    for route in avl_routes:
        avail = route.transit_leg.availability
        assert avail.available_seats > 0
        assert avail.raw_label == f"AVL - {avail.available_seats}"
        assert route.waitlist_penalty == 0.0

    row = format_route_row(avl_routes[0])
    assert row[8] == avl_routes[0].transit_leg.availability.raw_label
    assert status_tag_for(avl_routes[0].transit_leg.availability) == "avl"
    assert "First-Mile" in format_route_breakdown(avl_routes[0])


def test_live_providers_are_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """Live API providers are selected by default when USE_MOCK_PROVIDERS is unset."""
    monkeypatch.delenv("USE_MOCK_PROVIDERS", raising=False)
    assert use_mock_providers() is False
    assert isinstance(get_train_provider(), IrctcDevTrainProvider)
    assert isinstance(get_flight_provider(), IgnavFlightProvider)


def test_parse_irctc_availability_formats() -> None:
    """IRCTC availability parser handles AVL, RAC, compound WL quotas, CNF, and REGRET."""
    avl = parse_irctc_availability("AVAILABLE-0042")
    assert avl.status_type == "AVL"
    assert avl.available_seats == 42
    assert avl.raw_label == "AVL - 42"

    rac = parse_irctc_availability("GNWL12/RAC 5")
    assert rac.status_type == "RAC"
    assert rac.waitlist_number == 5

    gnwl = parse_irctc_availability("GNWL24/WL10")
    assert gnwl.status_type == "GNWL"
    assert gnwl.waitlist_number == 10

    rlwl = parse_irctc_availability("RLWL 6")
    assert rlwl.status_type == "RLWL"
    assert rlwl.waitlist_number == 6

    regret = parse_irctc_availability("REGRET/WL")
    assert regret.status_type == "REGRET"

    cnf = parse_irctc_availability("CNF")
    assert cnf.status_type == "AVL"


def test_query_driven_pair_selection_avoids_cartesian_bloat() -> None:
    """Default pair selection caps to diverse top rail corridors instead of cartesian 6x8."""
    provider = CSVHubProvider()
    ropar = provider.resolve_city("Ropar")
    lucknow = provider.resolve_city("Lucknow")
    hubs = provider.load_hubs()

    orig_hubs, _ = filter_hubs_within_radius(
        (ropar.latitude, ropar.longitude), hubs, 80.0, side="origin"
    )
    dest_hubs, _ = filter_hubs_within_radius(
        (lucknow.latitude, lucknow.longitude), hubs, 80.0, side="destination"
    )

    balanced_pairs = select_candidate_hub_pairs(
        (ropar.latitude, ropar.longitude),
        (lucknow.latitude, lucknow.longitude),
        orig_hubs,
        dest_hubs,
        preference="balanced",
        max_rail_pairs=3,
    )
    rail_pairs = [(o.code, d.code) for o, d in balanced_pairs if o.mode == "rail"]
    assert len(rail_pairs) == 3
    # Distinct origin cities prioritized over querying 8x6 pairs
    assert len({o for o, _ in rail_pairs}) == 3

    fastest_pairs = select_candidate_hub_pairs(
        (ropar.latitude, ropar.longitude),
        (lucknow.latitude, lucknow.longitude),
        orig_hubs,
        dest_hubs,
        preference="fastest",
    )
    assert len([1 for o, _ in fastest_pairs if o.mode == "rail"]) <= 2


def test_irctc_dev_provider_live_pipeline_and_14day_disk_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """IrctcDevTrainProvider uses trains/search, fare?class=all, 14-day availability & cache."""
    monkeypatch.delenv("IGNAV_API_KEY", raising=False)

    today = date(2026, 12, 6)
    travel_date = date(2026, 12, 16)
    next_day = date(2026, 12, 17)
    calls: list[str] = []

    def fake_http_get(url: str, headers: dict[str, str], _timeout: float) -> dict:
        assert headers["x-api-key"] == "irctc-dev-key"
        calls.append(url)
        if "/api/v1/trains/search" in url:
            if "from=CNB" in url and "to=KOTA" in url:
                return {
                    "status": True,
                    "data": [
                        {
                            "train_number": "12404",
                            "train_name": "PRYJ KOTA EXP",
                            "from_station": "CNB",
                            "to_station": "KOTA",
                            "departure_time": "01:15",
                            "arrival_time": "10:45",
                            "travel_duration": "09:30",
                            "classes": ["1A", "2A", "3A", "SL"],
                        }
                    ],
                }
            return {"status": True, "data": []}

        if "/api/v1/trains/12404/fare" in url:
            return {
                "success": True,
                "fares": [
                    {"class": "2A", "totalFare": 1410},
                    {"class": "3A", "totalFare": 985},
                    {"class": "SL", "totalFare": 365},
                ],
            }

        if "/api/v1/trains/12404/availability" in url:
            if "class=3A" in url:
                return {
                    "success": True,
                    "availability": [
                        {"date": "2026-12-16", "status": "AVAILABLE-0019"},
                        {"date": "2026-12-17", "status": "AVAILABLE-0014"},
                    ],
                }
            if "class=SL" in url:
                return {
                    "success": True,
                    "availability": [
                        {"date": "2026-12-16", "status": "GNWL18/WL7"},
                        {"date": "2026-12-17", "status": "GNWL15/WL4"},
                    ],
                }
        raise AssertionError(f"Unexpected URL: {url}")

    mem_cache = DiskResponseCache(":memory:")
    live_trains = IrctcDevTrainProvider(
        api_key="irctc-dev-key",
        preferred_classes=("3A", "SL", "2A"),
        max_classes_per_train=2,
        max_workers=1,
        fetch_live_fares=True,
        catalog=LocalRailwayCatalog(Path("/nonexistent_railways.db")),
        cache=mem_cache,
        request_fn=fake_http_get,
    )
    res = optimize_routes(
        origin_city="Kanpur",
        destination_city="Kota",
        travel_date=travel_date,
        origin_radius_km=80.0,
        dest_radius_km=80.0,
        train_provider=live_trains,
        flight_provider=IgnavFlightProvider(api_key=""),
        reference_date=today,
    )

    assert len(res.routes) == 2
    by_class = {r.transit_leg.cabin_or_class: r for r in res.routes}
    assert by_class["3A"].transit_leg.service_id == "12404"
    assert by_class["3A"].transit_leg.cost_inr == 985.0
    assert by_class["3A"].transit_leg.availability.raw_label == "AVL - 19"
    assert by_class["SL"].transit_leg.cost_inr == 365.0
    assert by_class["SL"].transit_leg.availability.raw_label == "GNWL 7"
    assert any("IGNAV_API_KEY" in w for w in res.warnings)

    # Re-running the exact same search makes ZERO new HTTP calls (served from DiskResponseCache)
    calls_before = len(calls)
    res_repeat = optimize_routes(
        origin_city="Kanpur",
        destination_city="Kota",
        travel_date=travel_date,
        origin_radius_km=80.0,
        dest_radius_km=80.0,
        train_provider=live_trains,
        flight_provider=IgnavFlightProvider(api_key=""),
        reference_date=today,
    )
    assert len(res_repeat.routes) == 2
    assert len(calls) == calls_before

    # Querying the next day uses the cached 14-day availability calendar & 7-day fare cache!
    hubs = {h.code: h for h in CSVHubProvider().load_hubs() if h.mode == "rail"}
    next_legs = live_trains.search_trains(
        hubs["CNB"], hubs["KOTA"], next_day, reference_date=today
    )
    assert {l.cabin_or_class: l.availability.raw_label for l in next_legs} == {
        "3A": "AVL - 14",
        "SL": "GNWL 4",
    }
    assert not any("/availability" in u for u in calls[calls_before:])
    mem_cache.close()


def test_local_railway_catalog_and_availability_only_live_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With data/railways.db, IrctcDevTrainProvider only calls /availability (0 search/fare calls)."""
    monkeypatch.delenv("IGNAV_API_KEY", raising=False)

    catalog = LocalRailwayCatalog()
    assert catalog.is_available()

    # 2026-12-12 is Saturday (12326 Gurumukhi Exp runs on Saturdays from RPAR -> LKO)
    sat = date(2026, 12, 12)
    sun = date(2026, 12, 13)
    sat_rpar = catalog.find_trains("RPAR", "LKO", sat)
    sun_rpar = catalog.find_trains("RPAR", "LKO", sun)
    assert any(t["train_no"] == "12326" for t in sat_rpar)
    assert not any(t["train_no"] == "12326" for t in sun_rpar)

    cdg_lko = catalog.find_trains("CDG", "LKO", sat)
    assert any(t["train_no"] == "12232" for t in cdg_lko)
    # 12948 originates Fri at PNBE and reaches CNB on Sat (journey_day=2)
    sat_cnb_kota = catalog.find_trains("CNB", "KOTA", date(2026, 12, 26))
    assert any(t["train_no"] == "12948" for t in sat_cnb_kota)
    assert 400.0 <= estimate_irctc_fare("SL", 650, "SF") <= 600.0
    assert 1050.0 <= estimate_irctc_fare("3A", 650, "SF") <= 1450.0

    calls: list[str] = []

    def avail_only_http(url: str, headers: dict[str, str], _timeout: float) -> dict:
        assert headers["x-api-key"] == "irctc-dev-key"
        assert "/availability" in url
        assert "/trains/search" not in url
        assert "/fare" not in url
        calls.append(url)
        return {
            "success": True,
            "availability": [{"date": "2026-12-12", "status": "AVAILABLE-0028"}],
        }

    mem_cache = DiskResponseCache(":memory:")
    live_trains = IrctcDevTrainProvider(
        api_key="irctc-dev-key",
        preferred_classes=("3A", "SL"),
        max_trains_per_pair=2,
        max_classes_per_train=2,
        max_workers=1,
        catalog=catalog,
        cache=mem_cache,
        request_fn=avail_only_http,
    )
    res = optimize_routes(
        origin_city="Ropar",
        destination_city="Lucknow",
        travel_date=sat,
        max_rail_pairs=2,
        train_provider=live_trains,
        flight_provider=IgnavFlightProvider(api_key=""),
        reference_date=date(2026, 12, 6),
    )
    assert res.routes
    assert calls
    assert all("/availability" in u for u in calls)
    assert any(r.transit_leg.service_id == "12326" for r in res.routes)
    assert any(r.transit_leg.service_id == "12232" for r in res.routes)
    assert all(r.transit_leg.availability.raw_label == "AVL - 28" for r in res.routes)
    mem_cache.close()


def test_kanpur_to_kota_live_search_finds_all_4_trains_within_10_rpm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Default live search mode discovers all 4 CNB->KOTA trains and checks them within 10 rpm."""
    monkeypatch.delenv("IGNAV_API_KEY", raising=False)
    monkeypatch.delenv("USE_LOCAL_RAILWAYS_DB", raising=False)

    calls: list[str] = []

    def fake_irctc_dev(url: str, _headers: dict[str, str], _timeout: float) -> dict:
        calls.append(url)
        if "/api/v1/trains/search" in url:
            if "from=CNB" in url and "to=KOTA" in url:
                return {
                    "status": True,
                    "data": [
                        {
                            "train_number": n,
                            "train_name": f"Train {n}",
                            "from_station": "CNB",
                            "to_station": "KOTA",
                            "departure_time": "10:00",
                            "arrival_time": "18:30",
                            "travel_duration": "08:30",
                            "distance_km": 490,
                            "classes": ["2A", "3A", "SL"],
                        }
                        for n in ("19038", "19570", "12948", "13237")
                    ],
                }
            return {"status": True, "data": []}
        if "/availability" in url:
            return {
                "success": True,
                "availability": [{"date": "2026-12-26", "status": "AVAILABLE-0021"}],
            }
        raise AssertionError(f"Unexpected URL: {url}")

    mem_cache = DiskResponseCache(":memory:")
    live_trains = IrctcDevTrainProvider(
        api_key="irctc-dev-key",
        preferred_classes=("3A", "SL", "2A"),
        max_classes_per_train=1,
        max_trains_total=20,
        requests_per_minute=10,
        cache=mem_cache,
        request_fn=fake_irctc_dev,
    )
    assert live_trains.use_local_catalog is False

    res = optimize_routes(
        origin_city="Kanpur",
        destination_city="Kota",
        travel_date=date(2026, 12, 26),
        train_provider=live_trains,
        flight_provider=IgnavFlightProvider(api_key=""),
        reference_date=date(2026, 12, 6),
    )
    assert len(res.routes) == 4
    assert {r.transit_leg.service_id for r in res.routes} == {"19038", "19570", "12948", "13237"}
    assert len(calls) <= 10
    assert res.deferred_rail_checks == 0
    mem_cache.close()


def test_ignav_flight_provider_live_pipeline_and_credit_optimizations() -> None:
    """IgnavFlightProvider parses POST /fares/one-way JSON, caches 12h on disk, and skips low-budget."""
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        assert request.method == "POST"
        assert request.url.path == "/api/fares/one-way"
        assert request.headers["X-Api-Key"] == "ignav-123"
        return httpx.Response(
            200,
            json={
                "origin": "IXC",
                "destination": "LKO",
                "itineraries": [
                    {
                        "price": {"amount": 4299, "currency": "INR"},
                        "cabin_class": "economy",
                        "outbound": {
                            "carrier": "IndiGo",
                            "duration_minutes": 85,
                            "segments": [
                                {
                                    "marketing_carrier_code": "6E",
                                    "flight_number": "6421",
                                    "departure_time_local": "2026-12-20T09:15:00",
                                    "arrival_time_local": "2026-12-20T10:40:00",
                                    "duration_minutes": 85,
                                }
                            ],
                        },
                    },
                    {
                        "price": {"amount": 72, "currency": "USD"},
                        "cabin_class": "economy",
                        "outbound": {
                            "carrier": "Air India",
                            "duration_minutes": 250,
                            "segments": [
                                {
                                    "marketing_carrier_code": "AI",
                                    "flight_number": "462",
                                    "departure_time_local": "2026-12-20T11:30:00",
                                    "arrival_time_local": "2026-12-20T12:30:00",
                                    "duration_minutes": 60,
                                },
                                {
                                    "marketing_carrier_code": "AI",
                                    "flight_number": "811",
                                    "departure_time_local": "2026-12-20T14:20:00",
                                    "arrival_time_local": "2026-12-20T15:40:00",
                                    "duration_minutes": 80,
                                },
                            ],
                        },
                    },
                ],
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    mem_cache = DiskResponseCache(":memory:")
    flights = IgnavFlightProvider(api_key="ignav-123", cache=mem_cache, client=client)
    hubs = {h.code: h for h in CSVHubProvider().load_hubs() if h.mode == "flight"}

    travel_date = date.today() + timedelta(days=10)
    legs = flights.search_flights(hubs["IXC"], hubs["LKO"], travel_date)
    assert len(legs) == 2
    assert legs[0].service_id == "6E-6421"
    assert legs[0].operator == "IndiGo"
    assert legs[0].duration_minutes == 85
    assert legs[0].cost_inr == 4299.0
    assert legs[0].departure_time == "09:15"
    assert legs[0].arrival_time == "10:40"
    assert legs[1].service_id == "AI-462/AI-811"
    assert legs[1].cost_inr == 72.0 * 85.0  # USD fallback converted to INR
    assert "1-Stop" in legs[1].service_name

    # Second call hits SQLite DiskResponseCache without spending another Ignav credit
    legs_cached = flights.search_flights(hubs["IXC"], hubs["LKO"], travel_date)
    assert len(legs_cached) == 2
    assert len(calls) == 1

    # Tight budget (< Rs 1500 remaining) skips live Ignav call altogether to preserve credits
    budget_res = optimize_routes(
        origin_city="Chandigarh",
        destination_city="Lucknow",
        travel_date=travel_date + timedelta(days=1),
        mode_filter="flight",
        max_budget_inr=1200.0,
        train_provider=MockTrainProvider(),
        flight_provider=flights,
    )
    assert budget_res.routes == []
    assert len(calls) == 1
    assert any("save credits" in w.lower() for w in budget_res.warnings)
    mem_cache.close()


def test_live_mode_errors_clearly_when_both_keys_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """optimize_routes raises a clear RuntimeError if live mode has zero API keys."""
    monkeypatch.delenv("IRCTC_DEV_API_KEY", raising=False)
    monkeypatch.delenv("IGNAV_API_KEY", raising=False)
    monkeypatch.setenv("USE_MOCK_PROVIDERS", "false")

    with pytest.raises(RuntimeError, match="IRCTC_DEV_API_KEY"):
        optimize_routes(travel_date=date.today() + timedelta(days=5))


def test_rate_limit_10_nearest_first_20_cap_and_paced_continuation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Checks 10 nearest in minute 1, caps total trains at 20, and paces up to 20."""
    monkeypatch.delenv("IGNAV_API_KEY", raising=False)

    sat = date(2026, 12, 12)
    calls: list[str] = []
    sleeps: list[float] = []

    def fake_avail(url: str, _headers: dict[str, str], _timeout: float) -> dict:
        calls.append(url)
        return {
            "success": True,
            "availability": [{"date": "2026-12-12", "status": "AVAILABLE-0016"}],
        }

    mem_cache = DiskResponseCache(":memory:")

    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        # Simulate the 62s sliding window clearing after sleeping
        with mem_cache._lock:
            mem_cache._conn.execute("DELETE FROM rate_log")
            mem_cache._conn.commit()

    live_trains = IrctcDevTrainProvider(
        api_key="irctc-dev-key",
        preferred_classes=("3A",),
        max_trains_per_pair=6,
        max_classes_per_train=1,
        max_trains_total=20,
        requests_per_minute=10,
        catalog=LocalRailwayCatalog(),
        cache=mem_cache,
        request_fn=fake_avail,
        sleep_fn=fake_sleep,
    )

    # Phase 1 (non-blocking): checks exactly 10 nearest trains first and defers remaining up to 20
    res_phase1 = optimize_routes(
        origin_city="Ropar",
        destination_city="Lucknow",
        travel_date=sat,
        max_hubs_per_mode=8,
        max_rail_pairs=6,
        max_trains_total=20,
        pace_rate_limit=False,
        train_provider=live_trains,
        flight_provider=IgnavFlightProvider(api_key=""),
        reference_date=date(2026, 12, 6),
    )
    assert len(calls) == 10
    assert len(res_phase1.routes) == 10
    assert res_phase1.deferred_rail_checks == 10
    assert res_phase1.retry_after_seconds > 0
    # Nearby RPAR/CDG/SIR trains are prioritized ahead of distant LDH/UMB
    checked_origins = {r.origin_hub.code for r in res_phase1.routes}
    assert {"RPAR", "CDG", "SIR"}.issubset(checked_origins)

    # Phase 2 (paced): uses cached first 10 (0 new calls), sleeps once, checks next 10 -> 20 total
    res_phase2 = optimize_routes(
        origin_city="Ropar",
        destination_city="Lucknow",
        travel_date=sat,
        max_hubs_per_mode=8,
        max_rail_pairs=6,
        max_trains_total=20,
        pace_rate_limit=True,
        train_provider=live_trains,
        flight_provider=IgnavFlightProvider(api_key=""),
        reference_date=date(2026, 12, 6),
    )
    assert len(sleeps) == 1
    assert len(calls) == 20
    assert len(res_phase2.routes) == 20
    assert res_phase2.deferred_rail_checks == 0
    mem_cache.close()


def test_http_429_returns_partial_results_cleanly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unexpected HTTP 429 mid-batch preserves fetched routes and sets retry_after."""
    monkeypatch.delenv("IGNAV_API_KEY", raising=False)

    counter = {"n": 0}

    def flaky_http(_url: str, _headers: dict[str, str], _timeout: float) -> dict:
        counter["n"] += 1
        if counter["n"] >= 3:
            raise RuntimeError("irctc.dev credit/rate limit reached (HTTP 429): Max 10 requests/minute")
        return {
            "success": True,
            "availability": [{"date": "2026-12-12", "status": "AVAILABLE-0009"}],
        }

    mem_cache = DiskResponseCache(":memory:")
    live_trains = IrctcDevTrainProvider(
        api_key="irctc-dev-key",
        preferred_classes=("3A",),
        max_trains_per_pair=4,
        max_classes_per_train=1,
        max_trains_total=20,
        requests_per_minute=10,
        catalog=LocalRailwayCatalog(),
        cache=mem_cache,
        request_fn=flaky_http,
    )
    res = optimize_routes(
        origin_city="Ropar",
        destination_city="Lucknow",
        travel_date=date(2026, 12, 12),
        max_rail_pairs=4,
        pace_rate_limit=False,
        train_provider=live_trains,
        flight_provider=IgnavFlightProvider(api_key=""),
        reference_date=date(2026, 12, 6),
    )
    assert len(res.routes) == 2
    assert res.deferred_rail_checks > 0
    assert res.retry_after_seconds == 62
    mem_cache.close()


def test_irctc_dev_camel_case_search_schema_day_offset_and_unreserved_filter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Live irctc.dev trainNo/departure/runningDays list + day offset + UNRESERVED filter."""
    monkeypatch.delenv("IGNAV_API_KEY", raising=False)
    monkeypatch.setenv("USE_LOCAL_RAILWAYS_DB", "false")

    avail_trains_called: list[str] = []

    def fake_irctc_dev(url: str, _headers: dict[str, str], _timeout: float) -> dict:
        if "/api/v1/trains/search" in url:
            if "from=CNB" in url and "to=KOTA" in url:
                return {
                    "success": True,
                    "data": [
                        {
                            "trainNo": "05037",
                            "trainName": "BNY-BDTS UNRESERVED SPL",
                            "trainType": "SPECIAL",
                            "fromStation": "CNB",
                            "toStation": "KOTA",
                            "departure": "08:15",
                            "arrival": "20:00",
                            "durationMin": 705,
                            "durationStr": "11:45",
                            "runningDays": ["Thu"],
                            "classes": [],
                            "distance": "587",
                            "fromStationDayOffset": 1,
                            "toStationDayOffset": 2,
                        },
                        {
                            "trainNo": "04167",
                            "trainName": "CNB UDN SPL",
                            "trainType": "SPECIAL",
                            "fromStation": "CNB",
                            "toStation": "KOTA",
                            "departure": "22:00",
                            "arrival": "11:15",
                            "durationMin": 795,
                            "durationStr": "13:15",
                            "runningDays": ["Fri"],
                            "classes": [],
                            "distance": "587",
                            "fromStationDayOffset": 0,
                            "toStationDayOffset": 1,
                        },
                        {
                            "trainNo": "19038",
                            "trainName": "AVADH EXPRESS",
                            "trainType": "Mail/Express",
                            "fromStation": "CNB",
                            "toStation": "KOTA",
                            "departure": "01:45",
                            "arrival": "12:15",
                            "durationMin": 630,
                            "durationStr": "10:30",
                            "runningDays": ["Thu"],
                            "classes": ["2A", "3A", "SL"],
                            "distance": "590",
                            "fromStationDayOffset": 1,
                            "toStationDayOffset": 1,
                        },
                        {
                            "trainNo": "99999",
                            "trainName": "MONDAY ONLY EXP",
                            "trainType": "Mail/Express",
                            "fromStation": "CNB",
                            "toStation": "KOTA",
                            "departure": "09:00",
                            "arrival": "18:00",
                            "durationMin": 540,
                            "durationStr": "09:00",
                            "runningDays": ["Mon"],
                            "classes": ["3A"],
                            "distance": "580",
                            "fromStationDayOffset": 0,
                            "toStationDayOffset": 0,
                        },
                    ],
                }
            return {"success": True, "data": []}
        if "/availability" in url:
            train_no = url.split("/trains/")[1].split("/")[0]
            avail_trains_called.append(train_no)
            return {
                "success": True,
                "availability": [{"date": "2026-12-25", "status": "AVAILABLE-0014"}],
            }
        raise AssertionError(f"Unexpected URL: {url}")

    mem_cache = DiskResponseCache(":memory:")
    live_trains = IrctcDevTrainProvider(
        api_key="irctc-dev-key",
        preferred_classes=("3A", "SL"),
        max_trains_per_pair=2,
        max_classes_per_train=1,
        max_trains_total=20,
        requests_per_minute=10,
        cache=mem_cache,
        request_fn=fake_irctc_dev,
    )

    res = optimize_routes(
        origin_city="Kanpur",
        destination_city="Kota",
        travel_date=date(2026, 12, 25),  # Friday; 19038 runs Thu with dayOffset=1
        train_provider=live_trains,
        flight_provider=IgnavFlightProvider(api_key=""),
        reference_date=date(2026, 12, 6),
    )
    found_ids = {r.transit_leg.service_id for r in res.routes}
    assert found_ids == {"19038", "04167"}
    # UNRESERVED train (05037) and non-running train (99999) never hit availability
    assert set(avail_trains_called) == {"19038", "04167"}
    # Regular express (19038) prioritized ahead of SPECIAL (04167) and fallback empty classes worked
    route_by_id = {r.transit_leg.service_id: r for r in res.routes}
    assert route_by_id["19038"].transit_leg.departure_time == "01:45"
    assert route_by_id["04167"].transit_leg.cabin_or_class == "3A"
    assert route_by_id["04167"].transit_leg.availability.raw_label == "AVL - 14"
    mem_cache.close()


def test_kanpur_includes_govindpuri_and_anwarganj_like_delhi_terminals() -> None:
    """Kanpur exposes CNB, GOY, CPA and pairs select all home terminals before distant towns."""
    provider = CSVHubProvider()
    kanpur = provider.resolve_city("Kanpur")
    kota = provider.resolve_city("Kota")
    delhi = provider.resolve_city("Delhi")
    mumbai = provider.resolve_city("Mumbai")
    hubs = provider.load_hubs()

    kanpur_hubs, _ = filter_hubs_within_radius(
        (kanpur.latitude, kanpur.longitude), hubs, 80.0, side="origin"
    )
    kota_hubs, _ = filter_hubs_within_radius(
        (kota.latitude, kota.longitude), hubs, 80.0, side="destination"
    )
    kanpur_rail_codes = [h.code for h in kanpur_hubs if h.mode == "rail"]
    assert {"CNB", "GOY", "CPA"}.issubset(kanpur_rail_codes)

    kanpur_pairs = select_candidate_hub_pairs(
        (kanpur.latitude, kanpur.longitude),
        (kota.latitude, kota.longitude),
        kanpur_hubs,
        kota_hubs,
        max_rail_pairs=4,
    )
    kanpur_rail_origins = [o.code for o, _ in kanpur_pairs if o.mode == "rail"]
    assert kanpur_rail_origins[:2] in (["CNB", "GOY"], ["GOY", "CNB"])
    assert "ON" in kanpur_rail_origins  # ON has direct Kota trains ahead of CPA (0 Kota trains)

    # Kanpur -> Ropar prioritizes connected Chandigarh/Ambala/RPAR hubs rather than repeating empty RPAR pairs
    ropar = provider.resolve_city("Ropar")
    ropar_hubs, _ = filter_hubs_within_radius(
        (ropar.latitude, ropar.longitude), hubs, 80.0, side="destination"
    )
    k2r_pairs = select_candidate_hub_pairs(
        (kanpur.latitude, kanpur.longitude),
        (ropar.latitude, ropar.longitude),
        kanpur_hubs,
        ropar_hubs,
        max_rail_pairs=6,
    )
    k2r_dests = {d.code for _, d in k2r_pairs if d.mode == "rail"}
    assert "CDG" in k2r_dests
    assert len(k2r_dests) >= 2

    # Same home-city diversity applies to Delhi terminals (NDLS, NZM, ANVT)
    delhi_hubs, _ = filter_hubs_within_radius(
        (delhi.latitude, delhi.longitude), hubs, 80.0, side="origin"
    )
    mumbai_hubs, _ = filter_hubs_within_radius(
        (mumbai.latitude, mumbai.longitude), hubs, 80.0, side="destination"
    )
    delhi_pairs = select_candidate_hub_pairs(
        (delhi.latitude, delhi.longitude),
        (mumbai.latitude, mumbai.longitude),
        delhi_hubs,
        mumbai_hubs,
        max_rail_pairs=3,
    )
    assert set(o.code for o, _ in delhi_pairs if o.mode == "rail") == {"NDLS", "NZM", "ANVT"}


def test_class_selector_top_2_and_strict_single_class_filtering(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Top 2 checks both 3A and SL per train; explicit class (e.g. SL) strictly filters to SL."""
    import gui

    monkeypatch.delenv("IGNAV_API_KEY", raising=False)
    monkeypatch.setenv("USE_LOCAL_RAILWAYS_DB", "false")

    def fake_irctc_dev(url: str, _headers: dict[str, str], _timeout: float) -> dict:
        if "/api/v1/trains/search" in url:
            if "from=CNB" in url and "to=KOTA" in url:
                return {
                    "success": True,
                    "data": [
                        {
                            "trainNo": "12942",
                            "trainName": "PARASNATH EXP",
                            "trainType": "Superfast",
                            "fromStation": "CNB",
                            "toStation": "KOTA",
                            "departure": "08:10",
                            "arrival": "17:40",
                            "durationMin": 570,
                            "classes": ["2A", "3A", "SL"],
                            "distance": "587",
                        }
                    ],
                }
            return {"success": True, "data": []}
        if "/availability" in url:
            if "class=3A" in url:
                return {
                    "success": True,
                    "availability": [{"date": "2026-12-25", "status": "RLWL 10"}],
                }
            if "class=SL" in url:
                return {
                    "success": True,
                    "availability": [{"date": "2026-12-25", "status": "AVAILABLE-0042"}],
                }
            raise AssertionError(f"Unexpected class queried: {url}")
        raise AssertionError(f"Unexpected URL: {url}")

    mem_cache = DiskResponseCache(":memory:")
    live_trains = IrctcDevTrainProvider(
        api_key="irctc-dev-key",
        max_classes_per_train=1,
        max_trains_total=20,
        requests_per_minute=10,
        cache=mem_cache,
        request_fn=fake_irctc_dev,
    )

    pref_top2, max_top2, strict_top2 = gui.parse_class_choice("Top 2 (Pref)")
    res_top2 = optimize_routes(
        origin_city="Kanpur",
        destination_city="Kota",
        travel_date=date(2026, 12, 25),
        preferred_classes=pref_top2,
        max_classes_per_train=max_top2,
        strict_classes=strict_top2,
        train_provider=live_trains,
        flight_provider=IgnavFlightProvider(api_key=""),
        reference_date=date(2026, 12, 6),
    )
    assert {(r.transit_leg.service_id, r.transit_leg.cabin_or_class) for r in res_top2.routes} == {
        ("12942", "3A"),
        ("12942", "SL"),
    }
    sl_route = next(r for r in res_top2.routes if r.transit_leg.cabin_or_class == "SL")
    assert sl_route.transit_leg.availability.raw_label == "AVL - 42"

    pref_sl, max_sl, strict_sl = gui.parse_class_choice("SL")
    res_sl = optimize_routes(
        origin_city="Kanpur",
        destination_city="Kota",
        travel_date=date(2026, 12, 25),
        preferred_classes=pref_sl,
        max_classes_per_train=max_sl,
        strict_classes=strict_sl,
        train_provider=live_trains,
        flight_provider=IgnavFlightProvider(api_key=""),
        reference_date=date(2026, 12, 6),
    )
    assert len(res_sl.routes) == 1
    assert res_sl.routes[0].transit_leg.cabin_or_class == "SL"
    mem_cache.close()


def test_waitlist_and_regret_filter_removes_unviable_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Routes with REGRET, GNWL>40, RLWL>=20, PQWL>=15, TQWL>=10 are filtered when >=6 rail options exist."""
    assert is_viable_availability(AvailabilityStatus.regret()) is False
    assert is_viable_availability(AvailabilityStatus.available(12)) is True
    assert is_viable_availability(AvailabilityStatus.rac(8)) is True
    assert is_viable_availability(AvailabilityStatus.waitlist(40, "GNWL")) is True
    assert is_viable_availability(AvailabilityStatus.waitlist(41, "GNWL")) is False
    assert is_viable_availability(AvailabilityStatus.waitlist(19, "RLWL")) is True
    assert is_viable_availability(AvailabilityStatus.waitlist(20, "RLWL")) is False
    assert is_viable_availability(AvailabilityStatus.waitlist(14, "PQWL")) is True
    assert is_viable_availability(AvailabilityStatus.waitlist(15, "PQWL")) is False
    assert is_viable_availability(AvailabilityStatus.waitlist(9, "TQWL")) is True
    assert is_viable_availability(AvailabilityStatus.waitlist(10, "TQWL")) is False

    # Compound strings from irctc.dev ('REGRET/RLWL 13' -> RLWL 13, 'PQWL13/WL7' -> PQWL 7)
    from providers.trains import parse_irctc_availability

    parsed_compound_rlwl = parse_irctc_availability("REGRET/RLWL 13")
    assert parsed_compound_rlwl.status_type == "RLWL"
    assert parsed_compound_rlwl.waitlist_number == 13
    assert is_viable_availability(parsed_compound_rlwl) is True

    parsed_pqwl7 = parse_irctc_availability("PQWL13/WL7")
    assert parsed_pqwl7.status_type == "PQWL"
    assert parsed_pqwl7.waitlist_number == 7
    assert is_viable_availability(parsed_pqwl7) is True

    assert parse_irctc_availability("REGRET/WL").status_type == "REGRET"

    monkeypatch.delenv("IGNAV_API_KEY", raising=False)
    monkeypatch.setenv("USE_LOCAL_RAILWAYS_DB", "false")

    statuses_by_train = {
        "10001": "REGRET",
        "10002": "GNWL45/WL41",  # GNWL 41 > 40 -> removed
        "10003": "RLWL 20",      # RLWL 20 >= 20 -> removed
        "10004": "GNWL40/WL35",  # GNWL 35 <= 40 -> kept
        "10005": "PQWL13/WL7",   # PQWL 7 < 15 -> kept
        "10006": "REGRET/RLWL 13",  # RLWL 13 < 20 -> kept
        "10007": "AVAILABLE-0010",  # kept
        "10008": "RAC 4",        # kept
        "10009": "GNWL20/WL10",  # kept
    }

    def fake_irctc_dev(url: str, _headers: dict[str, str], _timeout: float) -> dict:
        if "/api/v1/trains/search" in url:
            if "from=CNB" in url and "to=KOTA" in url:
                return {
                    "success": True,
                    "data": [
                        {
                            "trainNo": tid,
                            "trainName": f"Train {tid}",
                            "fromStation": "CNB",
                            "toStation": "KOTA",
                            "departure": "10:00",
                            "arrival": "18:00",
                            "durationMin": 480,
                            "classes": ["3A"],
                        }
                        for tid in statuses_by_train
                    ],
                }
            return {"success": True, "data": []}
        if "/availability" in url:
            tid = url.split("/trains/")[1].split("/")[0]
            return {
                "success": True,
                "availability": [{"date": "2026-12-25", "status": statuses_by_train[tid]}],
            }
        raise AssertionError(f"Unexpected URL: {url}")

    mem_cache = DiskResponseCache(":memory:")
    live_trains = IrctcDevTrainProvider(
        api_key="irctc-dev-key",
        max_trains_per_pair=10,
        max_classes_per_train=1,
        max_trains_total=20,
        requests_per_minute=20,
        cache=mem_cache,
        request_fn=fake_irctc_dev,
    )
    res = optimize_routes(
        origin_city="Kanpur",
        destination_city="Kota",
        travel_date=date(2026, 12, 25),
        train_provider=live_trains,
        flight_provider=IgnavFlightProvider(api_key=""),
        reference_date=date(2026, 12, 6),
    )
    assert {r.transit_leg.service_id for r in res.routes} == {"10004", "10005", "10006", "10007", "10008", "10009"}
    assert any("Filtered out 3 unviable option(s)" in w for w in res.warnings)
    mem_cache.close()

    # Fallback: when fewer than 6 viable rail results exist, relax WL caps (never REGRET) to reach 6
    sparse_statuses = {
        "10001": "REGRET",
        "10002": "GNWL 45",
        "10003": "RLWL 25",
        "10004": "GNWL 10",
        "10005": "AVAILABLE-0005",
        "10006": "RAC 3",
        "10007": "GNWL 50",
    }

    def fake_sparse(url: str, _headers: dict[str, str], _timeout: float) -> dict:
        if "/api/v1/trains/search" in url:
            if "from=CNB" in url and "to=KOTA" in url:
                return {
                    "success": True,
                    "data": [
                        {
                            "trainNo": tid,
                            "trainName": f"Train {tid}",
                            "fromStation": "CNB",
                            "toStation": "KOTA",
                            "departure": "10:00",
                            "arrival": "18:00",
                            "durationMin": 480,
                            "classes": ["3A"],
                        }
                        for tid in sparse_statuses
                    ],
                }
            return {"success": True, "data": []}
        if "/availability" in url:
            tid = url.split("/trains/")[1].split("/")[0]
            return {
                "success": True,
                "availability": [{"date": "2026-12-25", "status": sparse_statuses[tid]}],
            }
        raise AssertionError(f"Unexpected URL: {url}")

    mem_cache2 = DiskResponseCache(":memory:")
    sparse_trains = IrctcDevTrainProvider(
        api_key="irctc-dev-key",
        max_trains_per_pair=10,
        max_classes_per_train=1,
        max_trains_total=20,
        requests_per_minute=20,
        cache=mem_cache2,
        request_fn=fake_sparse,
    )
    res_sparse = optimize_routes(
        origin_city="Kanpur",
        destination_city="Kota",
        travel_date=date(2026, 12, 25),
        train_provider=sparse_trains,
        flight_provider=IgnavFlightProvider(api_key=""),
        reference_date=date(2026, 12, 6),
    )
    assert len(res_sparse.routes) == 6
    assert "10001" not in {r.transit_leg.service_id for r in res_sparse.routes}
    assert any("Relaxed waitlist limits for 3 option(s) to ensure at least 6 rail results." in w for w in res_sparse.warnings)
    mem_cache2.close()


def test_pro_tier_has_no_rate_limit_caps_at_20_trains_and_filters_wl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Default Pro mode enforces 0 per-minute rate limits, checks up to 20 trains immediately, and filters."""
    monkeypatch.delenv("IGNAV_API_KEY", raising=False)

    train_catalog = [
        {
            "trainNo": f"200{idx:02d}",
            "trainName": f"Express {idx}",
            "fromStation": "CNB",
            "toStation": "KOTA",
            "departure": "08:00",
            "arrival": "16:00",
            "durationMin": 480 + idx,
            "classes": ["3A"],
        }
        for idx in range(25)
    ]
    avail_calls = 0

    def fake_http(url: str, _headers: dict[str, str], _timeout: float) -> dict:
        nonlocal avail_calls
        if "/api/v1/trains/search" in url:
            if "from=CNB" in url and "to=KOTA" in url:
                return {"success": True, "data": train_catalog}
            return {"success": True, "data": []}
        if "/availability" in url:
            avail_calls += 1
            tid = url.split("/trains/")[1].split("/")[0]
            num = int(tid) - 20000
            status = "REGRET" if num < 3 else "AVAILABLE-0010"
            return {
                "success": True,
                "availability": [{"date": "2026-12-25", "status": status}],
            }
        raise AssertionError(f"Unexpected URL: {url}")

    mem_cache = DiskResponseCache(":memory:")
    live_trains = IrctcDevTrainProvider(
        api_key="pro-key",
        max_trains_per_pair=25,
        max_classes_per_train=1,
        max_trains_total=20,
        cache=mem_cache,
        request_fn=fake_http,
    )
    assert live_trains.requests_per_minute == 0

    res = optimize_routes(
        origin_city="Kanpur",
        destination_city="Kota",
        travel_date=date(2026, 12, 25),
        max_trains_total=20,
        train_provider=live_trains,
        flight_provider=IgnavFlightProvider(api_key=""),
        reference_date=date(2026, 12, 6),
    )

    assert avail_calls == 20  # capped at 20 trains, checked in one pass with no per-minute limit
    assert res.deferred_rail_checks == 0
    assert res.retry_after_seconds == 0
    assert len(res.routes) == 17  # 3 REGRET filtered out
    assert any("Filtered out 3 unviable option(s)" in w for w in res.warnings)
    mem_cache.close()


def test_sabarmati_bg_supported_and_yards_legacy_codes_cleaned() -> None:
    """Sabarmati BG (SBIB) resolves cleanly; railways.db has no yards/cabins or legacy station codes."""
    import sqlite3

    provider = CSVHubProvider()
    sbib_city = provider.resolve_city("Sabarmati BG")
    assert sbib_city.name == "Sabarmati"
    kanpur = provider.resolve_city("Kanpur")
    hubs = provider.load_hubs()
    assert any(h.code == "SBIB" and h.tier == "major" for h in hubs)
    assert any(h.code == "MMCT" and h.city == "Mumbai" for h in hubs)

    orig_hubs, _ = filter_hubs_within_radius(
        (sbib_city.latitude, sbib_city.longitude), hubs, 80.0, side="origin"
    )
    dest_hubs, _ = filter_hubs_within_radius(
        (kanpur.latitude, kanpur.longitude), hubs, 80.0, side="destination"
    )
    pairs = select_candidate_hub_pairs(
        (sbib_city.latitude, sbib_city.longitude),
        (kanpur.latitude, kanpur.longitude),
        orig_hubs,
        dest_hubs,
        max_rail_pairs=4,
    )
    pair_codes = {(o.code, d.code) for o, d in pairs if o.mode == "rail"}
    assert ("SBIB", "GOY") in pair_codes
    assert ("SBIB", "CNB") in pair_codes

    db = sqlite3.connect("data/railways.db")
    try:
        # Yards, cabins, goods sheds, and 0-stop ghost stations are removed
        facility_cnt = db.execute(
            """
            SELECT COUNT(*) FROM stations
            WHERE UPPER(name) LIKE '%CABIN%'
               OR UPPER(name) LIKE '%YARD%'
               OR UPPER(name) LIKE '%SIDING%'
               OR UPPER(name) LIKE '%GOODS%'
               OR UPPER(name) LIKE '%WORKSHOP%'
               OR UPPER(name) LIKE '%BLOCK HUT%'
            """
        ).fetchone()[0]
        assert facility_cnt == 0
        empty_cnt = db.execute(
            "SELECT COUNT(*) FROM stations s WHERE NOT EXISTS (SELECT 1 FROM stops st WHERE st.station_code=s.code)"
        ).fetchone()[0]
        assert empty_cnt == 0

        # Legacy codes upgraded to modern active codes
        for old_code in ("SBI", "SBT", "ADIJ", "JHS", "ALD", "MGS", "HBJ", "FD", "CSTM", "BCT", "MUV"):
            assert db.execute("SELECT 1 FROM stations WHERE code = ?", (old_code,)).fetchone() is None
        for new_code in ("SBIB", "VGLJ", "PRYJ", "DDU", "RKMP", "AYC", "CSMT", "MMCT", "BSBS"):
            assert db.execute("SELECT 1 FROM stations WHERE code = ?", (new_code,)).fetchone() is not None
    finally:
        db.close()


def test_expanded_tier2_cities_and_hubs_supported() -> None:
    """Expanded Tier-2 cities (Meerut, Bhuj, Azamgarh, Bhilai, Goa, Hubballi, etc.) resolve cleanly."""
    provider = CSVHubProvider()
    hubs = provider.load_hubs()

    expected = {
        "Meerut": {"MTC", "MUT"},
        "Bhuj": {"BHUJ", "BHJ"},
        "Azamgarh": {"AMH"},
        "Bhilai": {"BIA", "BPHB", "DURG"},
        "Darbhanga": {"DBG", "DBR"},
        "Goa": {"MAO", "GOI"},
        "Hubballi": {"UBL", "HBX"},
        "Dibrugarh": {"DBRG", "DIB"},
        "Warangal": {"WL", "KZJ"},
    }
    for city_name, req_codes in expected.items():
        loc = provider.resolve_city(city_name)
        inc, _ = filter_hubs_within_radius((loc.latitude, loc.longitude), hubs, 80.0, side="origin")
        assert req_codes.issubset({h.code for h in inc}), f"Missing hubs for {city_name}"

    assert provider.resolve_city("Aurangabad").name == "Chhatrapati Sambhajinagar"
    assert provider.resolve_city("Kathgodam").name == "Haldwani"


def test_gui_city_filter_and_dark_theme() -> None:
    """GUI city search prioritizes prefix matches, uses readable class presets, and defines dark/light palettes."""
    import gui

    cities = ["New Delhi", "Kanpur", "Kochi", "Muzaffarpur", "Meerut", "Ajmer"]
    assert gui.filter_cities(cities, "") == cities
    assert gui.filter_cities(cities, "ka") == ["Kanpur"]
    assert gui.filter_cities(cities, "me") == ["Meerut", "Ajmer"]
    assert gui.parse_class_choice("SL+3AC") == (("3A", "SL"), 2, False)
    assert gui.parse_class_choice("SL+3AC+2AC") == (("3A", "SL", "2A"), 3, False)
    assert gui.parse_class_choice("Auto (Best 1)") == (None, 1, False)
    assert set(gui.THEMES.keys()) == {"dark", "light"}
    for mode in ("dark", "light"):
        assert {"bg", "surface", "fg", "accent", "avl_bg", "danger_bg"}.issubset(gui.THEMES[mode].keys())


def test_default_transport_mode_is_rail() -> None:
    """Default transport mode in CLI and GUI is 'rail'."""
    import gui
    import main

    assert gui.DEFAULT_TRANSPORT_MODE == "rail"
    assert main.parse_args([]).mode == "rail"


def test_two_part_broken_rail_fallback_via_major_hub_with_90m_buffer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When direct viable rail < 6, break journey via nearest major hub with >=90m transfer buffer."""
    import gui
    from optimizer import select_connecting_major_hubs

    monkeypatch.delenv("IGNAV_API_KEY", raising=False)
    monkeypatch.setenv("USE_LOCAL_RAILWAYS_DB", "false")

    hub_provider = CSVHubProvider()
    cdg_city = hub_provider.resolve_city("Chandigarh")
    hyd_city = hub_provider.resolve_city("Hyderabad")
    all_hubs = hub_provider.load_hubs()
    inc_o, _ = filter_hubs_within_radius(
        (cdg_city.latitude, cdg_city.longitude), all_hubs, 80.0, side="origin"
    )
    inc_d, _ = filter_hubs_within_radius(
        (hyd_city.latitude, hyd_city.longitude), all_hubs, 80.0, side="destination"
    )
    major_hubs = select_connecting_major_hubs(
        origin_coords=(cdg_city.latitude, cdg_city.longitude),
        dest_coords=(hyd_city.latitude, hyd_city.longitude),
        origin_hubs=inc_o,
        dest_hubs=inc_d,
        all_hubs=all_hubs,
        origin_city_name=cdg_city.name,
        dest_city_name=hyd_city.name,
        max_hubs=3,
    )
    assert any(h.city == "Delhi" for h in major_hubs)

    seen_search_pairs: list[tuple[str, str, str]] = []

    def fake_irctc(url: str, _headers: dict[str, str], _timeout: float) -> dict:
        if "/api/v1/trains/search" in url:
            from urllib.parse import parse_qs, urlparse

            qs = parse_qs(urlparse(url).query)
            frm = qs["from"][0]
            to = qs["to"][0]
            dt = qs["date"][0]
            seen_search_pairs.append((frm, to, dt))
            if frm == "CDG" and to == "NDLS":
                return {
                    "success": True,
                    "data": [
                        {
                            "trainNo": "12012",
                            "trainName": "Kalka Shatabdi",
                            "fromStation": "CDG",
                            "toStation": "NDLS",
                            "departure": "18:20",
                            "arrival": "21:50",
                            "durationMin": 210,  # arrives NDLS 21:50 same day
                            "classes": ["CC"],
                        }
                    ],
                }
            if frm == "NDLS" and to == "SC":
                return {
                    "success": True,
                    "data": [
                        {
                            "trainNo": "12799",
                            "trainName": "Too Close Conn",
                            "fromStation": "NDLS",
                            "toStation": "SC",
                            "departure": "22:55" if dt == "2026-12-25" else "05:00",
                            "arrival": "21:00",
                            "durationMin": 1325,
                            "classes": ["3A"],
                        },
                        {
                            "trainNo": "12724",
                            "trainName": "Telangana Express",
                            "fromStation": "NDLS",
                            "toStation": "SC",
                            "departure": "23:30" if dt == "2026-12-25" else "06:15",
                            "arrival": "22:15",
                            "durationMin": 1365,
                            "classes": ["3A"],
                        },
                    ],
                }
            return {"success": True, "data": []}
        if "/availability" in url:
            tid = url.split("/trains/")[1].split("/")[0]
            # 12724 on 2026-12-25 leaves at 23:30 (100m buffer >= 90m) and on 2026-12-26 at 06:15 (505m buffer)
            status = "AVAILABLE-0014" if tid in {"12012", "12724"} else "REGRET"
            return {
                "success": True,
                "availability": [
                    {"date": "2026-12-25", "status": status},
                    {"date": "2026-12-26", "status": status},
                ],
            }
        raise AssertionError(f"Unexpected URL: {url}")

    mem_cache = DiskResponseCache(":memory:")
    trains_prov = IrctcDevTrainProvider(
        api_key="irctc-dev-key",
        max_trains_per_pair=6,
        max_classes_per_train=1,
        max_trains_total=20,
        requests_per_minute=0,
        cache=mem_cache,
        request_fn=fake_irctc,
    )
    res = optimize_routes(
        origin_city="Chandigarh",
        destination_city="Hyderabad",
        travel_date=date(2026, 12, 25),
        mode_filter="rail",
        train_provider=trains_prov,
        flight_provider=IgnavFlightProvider(api_key=""),
        reference_date=date(2026, 12, 6),
    )

    broken = [r for r in res.routes if r.transfer_hub is not None and r.connecting_leg is not None]
    assert len(broken) >= 1
    assert all(r.transfer_buffer_minutes >= 90 for r in broken)
    # 12799 on 2026-12-25 had only 65m buffer (< 90m), so it must NOT pair with 12012 on 2026-12-25
    assert all(
        not (r.connecting_leg.service_id == "12799" and r.transfer_buffer_minutes < 90)
        for r in broken
        if r.connecting_leg
    )
    first_broken = broken[0]
    assert first_broken.origin_hub.code == "CDG"
    assert first_broken.transfer_hub and first_broken.transfer_hub.code == "NDLS"
    assert first_broken.connecting_leg and first_broken.connecting_leg.service_id == "12724"
    assert any("broken 2-part rail route(s)" in w for w in res.warnings)

    row_cells = gui.format_route_row(first_broken)
    assert "NDLS" in row_cells[1]
    assert row_cells[2] == "Rail (2-leg)"
    breakdown = gui.format_route_breakdown(first_broken)
    assert "Hub Wait (NDLS)" in breakdown
    card_2leg = gui.format_route_card_data(first_broken)
    assert card_2leg["corridor"] == "CDG → NDLS → SC"
    assert "₹" in str(card_2leg["price_time"])
    assert len(card_2leg["train_lines"]) == 5  # Train 1, leg1 stations, transfer wait, Train 2, leg2 stations
    joined_lines = " ".join(str(t[0]) for t in card_2leg["train_lines"])
    assert "Chandigarh Junction" in joined_lines
    assert "New Delhi Railway Station" in joined_lines
    assert "Secunderabad Junction" in joined_lines
    assert len(card_2leg["avail_pills"]) == 2
    assert len(card_2leg["breakdown_lines"]) == 6
    mem_cache.close()

    # Now verify 2-part fallback is NOT triggered when >= 6 direct viable trains exist
    hub_search_called = False

    def fake_direct_six(url: str, _headers: dict[str, str], _timeout: float) -> dict:
        nonlocal hub_search_called
        if "/api/v1/trains/search" in url:
            if "from=CDG" in url and ("to=SC" in url or "to=HYB" in url):
                to_code = "SC" if "to=SC" in url else "HYB"
                return {
                    "success": True,
                    "data": [
                        {
                            "trainNo": f"300{i}",
                            "trainName": f"Direct Exp {i}",
                            "fromStation": "CDG",
                            "toStation": to_code,
                            "departure": f"{6 + i:02d}:00",
                            "arrival": "12:00",
                            "durationMin": 1500,
                            "classes": ["3A"],
                        }
                        for i in range(6)
                    ],
                }
            if "to=NDLS" in url or "from=NDLS" in url:
                hub_search_called = True
            return {"success": True, "data": []}
        if "/availability" in url:
            return {
                "success": True,
                "availability": [{"date": "2026-12-25", "status": "AVAILABLE-0020"}],
            }
        raise AssertionError(f"Unexpected URL: {url}")

    mem_cache2 = DiskResponseCache(":memory:")
    trains_direct = IrctcDevTrainProvider(
        api_key="irctc-dev-key",
        max_trains_per_pair=6,
        max_classes_per_train=1,
        max_trains_total=20,
        requests_per_minute=0,
        cache=mem_cache2,
        request_fn=fake_direct_six,
    )
    res_direct = optimize_routes(
        origin_city="Chandigarh",
        destination_city="Hyderabad",
        travel_date=date(2026, 12, 25),
        mode_filter="rail",
        train_provider=trains_direct,
        flight_provider=IgnavFlightProvider(api_key=""),
        reference_date=date(2026, 12, 6),
    )
    assert len(res_direct.routes) == 6
    assert hub_search_called is False
    assert all(r.transfer_hub is None for r in res_direct.routes)
    mem_cache2.close()


def test_direct_routes_always_rank_above_broken_two_leg_routes() -> None:
    """Direct routes always outrank broken 2-leg routes regardless of cost, time, or preference."""
    from models import LocalTransferLeg, RouteOption, TransitLeg
    from optimizer import score_routes

    hubs = {h.code: h for h in CSVHubProvider().load_hubs() if h.mode == "rail"}
    fm = LocalTransferLeg(
        hub_code="CDG", direction="first_mile", road_distance_km=5.0, duration_minutes=15, cost_inr=20.0, rate_per_km=4.0
    )
    lm = LocalTransferLeg(
        hub_code="SC", direction="last_mile", road_distance_km=5.0, duration_minutes=15, cost_inr=20.0, rate_per_km=4.0
    )
    # Direct route is costlier, slower, and waitlisted
    direct = RouteOption(
        origin_hub=hubs["CDG"],
        dest_hub=hubs["SC"],
        first_mile_leg=fm,
        transit_leg=TransitLeg(
            mode="rail",
            operator="IR",
            service_id="19999",
            service_name="Direct Exp",
            origin_hub_code="CDG",
            destination_code="SC",
            departure_time="08:00",
            arrival_time="14:00",
            duration_minutes=1800,
            cost_inr=3000.0,
            availability=AvailabilityStatus.waitlist(25, "GNWL"),
            cabin_or_class="3A",
        ),
        last_mile_leg=lm,
        buffer_minutes=20,
        total_cost_inr=3040.0,
        total_duration_minutes=1850,
        waitlist_penalty=0.8125,
        score=0.0,
    )
    # Broken 2-leg route is much cheaper, faster, and confirmed AVL
    broken = RouteOption(
        origin_hub=hubs["CDG"],
        dest_hub=hubs["SC"],
        transfer_hub=hubs["NDLS"],
        first_mile_leg=fm,
        last_mile_leg=lm,
        transit_leg=TransitLeg(
            mode="rail",
            operator="IR",
            service_id="12012",
            service_name="Leg 1",
            origin_hub_code="CDG",
            destination_code="NDLS",
            departure_time="08:00",
            arrival_time="11:00",
            duration_minutes=180,
            cost_inr=200.0,
            availability=AvailabilityStatus.available(50),
            cabin_or_class="CC",
        ),
        connecting_leg=TransitLeg(
            mode="rail",
            operator="IR",
            service_id="12724",
            service_name="Leg 2",
            origin_hub_code="NDLS",
            destination_code="SC",
            departure_time="12:40",
            arrival_time="22:00",
            duration_minutes=560,
            cost_inr=400.0,
            availability=AvailabilityStatus.available(50),
            cabin_or_class="3A",
        ),
        transfer_buffer_minutes=100,
        buffer_minutes=20,
        total_cost_inr=640.0,
        total_duration_minutes=890,
        waitlist_penalty=0.08,
        score=0.0,
    )

    for pref in ("balanced", "cheapest", "fastest", "reliable"):
        ranked = score_routes([broken, direct], preference=pref)  # type: ignore[arg-type]
        assert ranked[0].transit_leg.service_id == "19999"
        assert ranked[0].transfer_hub is None
        assert ranked[1].transfer_hub is not None and ranked[1].transfer_hub.code == "NDLS"
