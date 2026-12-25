"""Tests for the FastAPI backend (server.py) and GUI remote fetch client."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

import gui
import server


def test_health_endpoint_is_open() -> None:
    client = TestClient(server.app)
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_optimize_endpoint_and_gui_remote_fetch_roundtrip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APP_CLIENT_TOKEN", "secret-family-token")
    monkeypatch.setenv("CAPTCHA_ENABLED", "false")
    server._reset_rate_limiter()
    client = TestClient(server.app)

    future_date = date.today() + timedelta(days=10)
    payload = {
        "origin_city": "Ropar",
        "destination_city": "Lucknow",
        "travel_date": future_date.isoformat(),
        "mode_filter": "rail",
        "use_mock": True,
    }

    # Missing or wrong token rejected with 401
    assert client.post("/api/optimize", json=payload).status_code == 401
    assert (
        client.post(
            "/api/optimize", json=payload, headers={"X-App-Token": "wrong"}
        ).status_code
        == 401
    )

    # Valid token returns full OptimizationResult JSON
    resp = client.post(
        "/api/optimize", json=payload, headers={"X-App-Token": "secret-family-token"}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["origin_city"]["name"] == "Ropar"
    assert body["destination_city"]["name"] == "Lucknow"
    assert len(body["routes"]) > 0

    # GUI helper deserializes the response into OptimizationResult cleanly
    parsed = gui.fetch_routes_from_backend(
        backend_url="http://testserver",
        origin_city="Ropar",
        destination_city="Lucknow",
        travel_date=future_date,
        origin_radius_km=80.0,
        dest_radius_km=80.0,
        preference="balanced",
        mode_filter="rail",
        max_budget_inr=None,
        preferred_classes=("3A", "SL"),
        max_classes_per_train=2,
        strict_classes=False,
        use_mock=True,
        app_token="secret-family-token",
        client=client,
    )
    assert len(parsed.routes) > 0
    assert parsed.routes[0].rank == 1


def test_cities_endpoint_and_rate_limiter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_CLIENT_TOKEN", "tok")
    monkeypatch.setattr(server, "RATE_LIMIT_PER_MIN", 2)
    server._reset_rate_limiter()
    client = TestClient(server.app)

    headers = {"X-App-Token": "tok"}
    r1 = client.get("/api/cities", headers=headers)
    assert r1.status_code == 200
    assert "Kanpur" in r1.json()["cities"]

    r2 = client.get("/api/cities", headers=headers)
    assert r2.status_code == 200

    r3 = client.get("/api/cities", headers=headers)
    assert r3.status_code == 429


def test_backend_wake_up_respects_15_minute_cooldown(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    monkeypatch.setenv("CAPTCHA_ENABLED", "false")
    state_file = tmp_path / "backend_state.json"
    client = TestClient(server.app)

    # First launch ever -> wakes backend via default origin -> dest POST and saves timestamp
    assert (
        gui.wake_backend_if_needed(
            backend_url="http://testserver",
            state_path=state_file,
            now_ts=1000.0,
            client=client,
            origin_city="Ropar",
            destination_city="Lucknow",
            retry_delays=(),
            use_mock=True,
        )
        is True
    )
    assert gui.load_last_backend_call_ts(state_file) == 1000.0

    # Within 15 minutes (e.g. +10 min) -> skips call
    assert (
        gui.wake_backend_if_needed(
            backend_url="http://testserver",
            state_path=state_file,
            now_ts=1000.0 + 600.0,
            client=client,
            origin_city="Ropar",
            destination_city="Lucknow",
            retry_delays=(),
            use_mock=True,
        )
        is False
    )

    # After 15 minutes (+900s) -> warms backend again and updates timestamp
    assert (
        gui.wake_backend_if_needed(
            backend_url="http://testserver",
            state_path=state_file,
            now_ts=1000.0 + 900.0,
            client=client,
            origin_city="Ropar",
            destination_city="Lucknow",
            retry_delays=(),
            use_mock=True,
        )
        is True
    )
    assert gui.load_last_backend_call_ts(state_file) == 1900.0


def test_http_500_retries_three_total_attempts_for_wake_and_search(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    import httpx

    monkeypatch.setenv("APP_CLIENT_TOKEN", "tok123")
    monkeypatch.setenv("CAPTCHA_ENABLED", "false")
    state_file = tmp_path / "backend_state.json"
    future_date = date.today() + timedelta(days=10)

    # 1. Wake-up: two 500s followed by 200 succeeds on attempt #3
    wake_calls: list[dict[str, object]] = []

    class _WakeFakeClient:
        def post(self, url, json, headers, timeout):  # type: ignore[no-untyped-def]
            wake_calls.append({"url": url, "json": json, "headers": headers})
            status = 500 if len(wake_calls) < 3 else 200
            return httpx.Response(status, json={"routes": []} if status == 200 else {"detail": "cold start"})

    assert (
        gui.wake_backend_if_needed(
            backend_url="http://fake-render",
            state_path=state_file,
            now_ts=2000.0,
            client=_WakeFakeClient(),  # type: ignore[arg-type]
            origin_city="Kanpur",
            destination_city="Kota",
            travel_date=future_date,
            app_token="tok123",
            retry_delays=(),
        )
        is True
    )
    assert len(wake_calls) == 3
    assert wake_calls[0]["url"] == "http://fake-render/api/optimize"
    assert wake_calls[0]["json"]["origin_city"] == "Kanpur"  # type: ignore[index]
    assert wake_calls[0]["json"]["destination_city"] == "Kota"  # type: ignore[index]
    assert wake_calls[0]["headers"]["X-App-Token"] == "tok123"  # type: ignore[index]
    assert gui.load_last_backend_call_ts(state_file) == 2000.0

    # 2. Search: three consecutive 500s -> stops after 3 attempts and raises RuntimeError
    search_calls = 0

    class _Always500Client:
        def post(self, url, json, headers, timeout):  # type: ignore[no-untyped-def]
            nonlocal search_calls
            search_calls += 1
            return httpx.Response(500, json={"detail": "booting"})

    with pytest.raises(RuntimeError, match="HTTP 500"):
        gui.fetch_routes_from_backend(
            backend_url="http://fake-render",
            origin_city="Kanpur",
            destination_city="Kota",
            travel_date=future_date,
            origin_radius_km=80.0,
            dest_radius_km=80.0,
            preference="balanced",
            mode_filter="rail",
            max_budget_inr=None,
            preferred_classes=("SL", "3A"),
            max_classes_per_train=2,
            strict_classes=False,
            client=_Always500Client(),  # type: ignore[arg-type]
            retry_delays=(),
            state_path=tmp_path / "search_state.json",
        )
    assert search_calls == 3

    # 3. Search: first call returns 500, second returns real 200 -> succeeds
    server._reset_rate_limiter()
    tc = TestClient(server.app)
    attempt_num = 0

    class _FlakyThenOkClient:
        def post(self, url, json, headers, timeout):  # type: ignore[no-untyped-def]
            nonlocal attempt_num
            attempt_num += 1
            if attempt_num == 1:
                return httpx.Response(500, json={"detail": "waking up"})
            return tc.post(url, json=json, headers=headers)

    parsed = gui.fetch_routes_from_backend(
        backend_url="http://testserver",
        origin_city="Ropar",
        destination_city="Lucknow",
        travel_date=future_date,
        origin_radius_km=80.0,
        dest_radius_km=80.0,
        preference="balanced",
        mode_filter="rail",
        max_budget_inr=None,
        preferred_classes=("SL", "3A"),
        max_classes_per_train=2,
        strict_classes=False,
        use_mock=True,
        app_token="tok123",
        client=_FlakyThenOkClient(),  # type: ignore[arg-type]
        retry_delays=(),
        state_path=tmp_path / "search_state_ok.json",
    )
    assert attempt_num == 2
    assert len(parsed.routes) > 0


def test_server_unhandled_exception_returns_redacted_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APP_CLIENT_TOKEN", "tok-abc")
    monkeypatch.setenv("IRCTC_DEV_API_KEY", "SUPERSECRETKEY1234")
    monkeypatch.setenv("CAPTCHA_ENABLED", "false")
    server._reset_rate_limiter()

    def _boom(**_kwargs):  # type: ignore[no-untyped-def]
        raise KeyError("bad payload containing SUPERSECRETKEY1234")

    monkeypatch.setattr(server, "optimize_routes", _boom)
    tc = TestClient(server.app)
    resp = tc.post(
        "/api/optimize",
        json={
            "origin_city": "Ropar",
            "destination_city": "Lucknow",
            "travel_date": (date.today() + timedelta(days=10)).isoformat(),
            "mode_filter": "rail",
            "use_mock": True,
        },
        headers={"X-App-Token": "tok-abc"},
    )
    assert resp.status_code == 500
    detail = resp.json()["detail"]
    assert "KeyError" in detail
    assert "SUPERSECRETKEY1234" not in detail
    assert "[REDACTED]" in detail


def test_parallel_batch_handles_rate_limit_without_crashing() -> None:
    from models import Hub
    from providers.trains import IrctcDevTrainProvider, _RateLimitReached

    provider = IrctcDevTrainProvider(
        api_key="dummy-key",
        requests_per_minute=0,
        max_workers=4,
    )
    orig = Hub(
        code="CDG", name="Chandigarh", city="Chandigarh", state="Chandigarh",
        mode="rail", tier="major", latitude=30.7, longitude=76.8,
    )
    dest = Hub(
        code="LKO", name="Lucknow", city="Lucknow", state="Uttar Pradesh",
        mode="rail", tier="major", latitude=26.8, longitude=80.9,
    )

    def _always_rl(*_args, **_kwargs):  # type: ignore[no-untyped-def]
        raise _RateLimitReached(45.0)

    provider._build_train_class_legs = _always_rl  # type: ignore[method-assign]
    tasks = [
        (orig, dest, {"train_no": "12232"}, None),
        (orig, dest, {"train_no": "15012"}, None),
    ]
    legs, deferred, retry_after = provider.fetch_prioritized_batch(
        tasks, date.today() + timedelta(days=10)
    )
    assert legs == []
    assert deferred == 2
    assert retry_after == 45


def test_retry_handles_transient_502_and_dns_but_skips_auth_502(tmp_path) -> None:
    import httpx

    future_date = date.today() + timedelta(days=10)
    ok_payload = {
        "origin_city": {"name": "Ropar", "state": "Punjab", "latitude": 30.9, "longitude": 76.5},
        "destination_city": {"name": "Lucknow", "state": "UP", "latitude": 26.8, "longitude": 80.9},
        "routes": [],
        "included_origin_hubs": [],
        "excluded_origin_hubs": [],
        "included_dest_hubs": [],
        "excluded_dest_hubs": [],
        "days_ahead": 10,
    }

    # 1. Transient 502 (HTML/empty) + DNS ConnectError -> succeeds on attempt #3
    attempts = 0

    class _TransientClient:
        def post(self, url, json, headers, timeout):  # type: ignore[no-untyped-def]
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                return httpx.Response(502, text="<html>Bad Gateway</html>")
            if attempts == 2:
                raise httpx.ConnectError("Unable to resolve host")
            return httpx.Response(200, json=ok_payload)

    res = gui.fetch_routes_from_backend(
        backend_url="http://fake-render",
        origin_city="Ropar",
        destination_city="Lucknow",
        travel_date=future_date,
        origin_radius_km=80.0,
        dest_radius_km=80.0,
        preference="balanced",
        mode_filter="rail",
        max_budget_inr=None,
        preferred_classes=("SL", "3A"),
        max_classes_per_train=2,
        strict_classes=False,
        client=_TransientClient(),  # type: ignore[arg-type]
        retry_delays=(),
        state_path=tmp_path / "transient.json",
    )
    assert attempts == 3
    assert res.origin_city.name == "Ropar"

    # 2. Permanent auth 502 -> fails immediately after 1 attempt
    auth_attempts = 0

    class _Auth502Client:
        def post(self, url, json, headers, timeout):  # type: ignore[no-untyped-def]
            nonlocal auth_attempts
            auth_attempts += 1
            return httpx.Response(502, json={"detail": "authentication failed (HTTP 401)"})

    with pytest.raises(RuntimeError, match="HTTP 502"):
        gui.fetch_routes_from_backend(
            backend_url="http://fake-render",
            origin_city="Ropar",
            destination_city="Lucknow",
            travel_date=future_date,
            origin_radius_km=80.0,
            dest_radius_km=80.0,
            preference="balanced",
            mode_filter="rail",
            max_budget_inr=None,
            preferred_classes=("SL", "3A"),
            max_classes_per_train=2,
            strict_classes=False,
            client=_Auth502Client(),  # type: ignore[arg-type]
            retry_delays=(),
            state_path=tmp_path / "auth502.json",
        )
    assert auth_attempts == 1
