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


def test_backend_wake_up_respects_15_minute_cooldown(tmp_path) -> None:
    state_file = tmp_path / "backend_state.json"
    client = TestClient(server.app)

    # First launch ever -> wakes backend and saves timestamp
    assert (
        gui.wake_backend_if_needed(
            backend_url="http://testserver",
            state_path=state_file,
            now_ts=1000.0,
            client=client,
        )
        is True
    )
    assert gui.load_last_backend_call_ts(state_file) == 1000.0

    # Within 15 minutes (e.g. +10 min) -> skips ping
    assert (
        gui.wake_backend_if_needed(
            backend_url="http://testserver",
            state_path=state_file,
            now_ts=1000.0 + 600.0,
            client=client,
        )
        is False
    )

    # After 15 minutes (+900s) -> pings again and updates timestamp
    assert (
        gui.wake_backend_if_needed(
            backend_url="http://testserver",
            state_path=state_file,
            now_ts=1000.0 + 900.0,
            client=client,
        )
        is True
    )
    assert gui.load_last_backend_call_ts(state_file) == 1900.0
