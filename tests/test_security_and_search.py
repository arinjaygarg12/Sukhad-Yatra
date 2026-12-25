"""Tests for direct railways.db station search, CAPTCHA verification, and security hardening."""

from __future__ import annotations

import base64
import struct
import time
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import captcha
import server
from config import is_safe_http_url
from optimizer import optimize_routes
from providers import CSVHubProvider, LocalRailwayCatalog, MockFlightProvider, MockTrainProvider


def test_captcha_png_format_and_manager_lifecycle(monkeypatch: pytest.MonkeyPatch) -> None:
    png = captcha.render_captcha_png("AB23CD")
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    assert png[12:16] == b"IHDR"
    w, h = struct.unpack("!II", png[16:24])
    assert (w, h) == (captcha.CAPTCHA_WIDTH, captcha.CAPTCHA_HEIGHT)
    assert png.endswith(b"IEND\xaeB`\x82")

    # Different renders produce distinct images (randomized background/noise/warp)
    assert captcha.render_captcha_png("AB23CD") != png

    mgr = captcha.CaptchaManager(ttl_seconds=60, pass_ttl_seconds=60, pass_uses=2, max_attempts=3)
    seen_codes: list[str] = []
    orig_render = captcha.render_captcha_png

    def _capture(code: str, *_args, **_kwargs) -> bytes:
        seen_codes.append(code)
        return orig_render(code)

    monkeypatch.setattr(captcha, "render_captcha_png", _capture)

    ch = mgr.create_challenge()
    assert ch["content_type"] == "image/png"
    decoded = base64.b64decode(ch["image_base64"])  # type: ignore[arg-type]
    assert decoded.startswith(b"\x89PNG\r\n\x1a\n")
    secret_code = seen_codes[-1]

    # Wrong answer decrements attempts; 3rd failure invalidates challenge
    ok1, msg1 = mgr.verify_challenge(str(ch["captcha_id"]), "WRONG1")
    assert not ok1 and "2 attempts" in msg1
    ok2, msg2 = mgr.verify_challenge(str(ch["captcha_id"]), "WRONG2")
    assert not ok2 and "1 attempt" in msg2
    ok3, msg3 = mgr.verify_challenge(str(ch["captcha_id"]), secret_code)
    # Wait: 3rd attempt IS valid — verify it succeeds! Wait let's test exhaustion separately
    assert ok3 and msg3 == "ok"
    # Replay immediately rejected
    ok_replay, _ = mgr.verify_challenge(str(ch["captcha_id"]), secret_code)
    assert not ok_replay

    # Exhausting 3 wrong guesses invalidates challenge
    ch2 = mgr.create_challenge()
    code2 = seen_codes[-1]
    for _ in range(3):
        ok, _ = mgr.verify_challenge(str(ch2["captcha_id"]), "ZZZZZZ")
        assert not ok
    ok_after, _ = mgr.verify_challenge(str(ch2["captcha_id"]), code2)
    assert not ok_after

    # Expired challenge rejected
    ch3 = mgr.create_challenge()
    code3 = seen_codes[-1]
    with mgr._lock:
        mgr._challenges[str(ch3["captcha_id"])].expires_at = time.monotonic() - 1.0
    ok_exp, exp_msg = mgr.verify_challenge(str(ch3["captcha_id"]), code3)
    assert not ok_exp and "expired" in exp_msg.lower()

    # Pass token grants exactly pass_uses (2) consumptions
    issued = mgr.issue_pass()
    tok = str(issued["captcha_token"])
    assert mgr.consume_pass(tok) == (True, 1)
    assert mgr.consume_pass(tok) == (True, 0)
    assert mgr.consume_pass(tok) == (False, 0)
    # Tampered signature rejected
    assert mgr.consume_pass(tok + "x") == (False, 0)


def test_api_captcha_end_to_end_enforcement(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("APP_CLIENT_TOKEN", raising=False)
    monkeypatch.setenv("CAPTCHA_ENABLED", "true")
    server._reset_rate_limiter()

    mgr = captcha.CaptchaManager(ttl_seconds=300, pass_ttl_seconds=300, pass_uses=2)
    monkeypatch.setattr(captcha, "_MANAGER_SINGLETON", mgr)
    captured: list[str] = []
    orig_render = captcha.render_captcha_png

    def _spy(code: str, *_args, **_kwargs) -> bytes:
        captured.append(code)
        return orig_render(code)

    monkeypatch.setattr(captcha, "render_captcha_png", _spy)
    client = TestClient(server.app)

    meta = client.get("/api/meta")
    assert meta.status_code == 200
    assert meta.json()["capabilities"]["captcha_required"] is True

    payload = {
        "origin_city": "Rupnagar",
        "origin_station_code": "RPAR",
        "destination_city": "Lucknow",
        "destination_station_code": "LKO",
        "travel_date": (date.today() + timedelta(days=10)).isoformat(),
        "mode_filter": "rail",
        "use_mock": True,
    }

    # Missing captcha blocked with 403 + X-Captcha-Required
    r_missing = client.post("/api/optimize", json=payload)
    assert r_missing.status_code == 403
    assert r_missing.headers.get("X-Captcha-Required") == "true"

    # Flow 1: direct single-use captcha answer in /api/optimize
    c1 = client.get("/api/captcha/new").json()
    code1 = captured[-1]
    r_direct = client.post(
        "/api/optimize",
        json={**payload, "captcha_id": c1["captcha_id"], "captcha_answer": code1.lower()},
    )
    assert r_direct.status_code == 200
    assert len(r_direct.json()["routes"]) > 0
    # Replaying same challenge fails
    r_replay = client.post(
        "/api/optimize",
        json={**payload, "captcha_id": c1["captcha_id"], "captcha_answer": code1},
    )
    assert r_replay.status_code == 403

    # Flow 2: /api/captcha/verify -> short-lived pass token covers pass_uses (2) searches
    c2 = client.get("/api/captcha/new").json()
    code2 = captured[-1]
    v_bad = client.post("/api/captcha/verify", json={"captcha_id": c2["captcha_id"], "captcha_answer": "WRONG"})
    assert v_bad.status_code == 403
    v_ok = client.post("/api/captcha/verify", json={"captcha_id": c2["captcha_id"], "captcha_answer": code2})
    assert v_ok.status_code == 200
    tok = v_ok.json()["captcha_token"]

    p1 = client.post("/api/optimize", json=payload, headers={"X-Captcha-Token": tok})
    assert p1.status_code == 200
    assert p1.headers.get("X-Captcha-Uses-Remaining") == "1"

    p2 = client.post("/api/optimize", json=payload, headers={"X-Captcha-Token": tok})
    assert p2.status_code == 200
    assert p2.headers.get("X-Captcha-Uses-Remaining") == "0"

    p3 = client.post("/api/optimize", json=payload, headers={"X-Captcha-Token": tok})
    assert p3.status_code == 403


def test_direct_database_station_search_aliases_tokens_and_fuzzy(monkeypatch: pytest.MonkeyPatch) -> None:
    if not LocalRailwayCatalog().is_available():
        pytest.skip("data/railways.db not present")

    monkeypatch.delenv("APP_CLIENT_TOKEN", raising=False)
    monkeypatch.setenv("CAPTCHA_ENABLED", "false")
    server._reset_rate_limiter()
    client = TestClient(server.app)

    # Empty query returns top busy railway stations directly from railways.db
    empty = client.get("/api/stations/search?q=&include_places=false&limit=10")
    assert empty.status_code == 200
    body = empty.json()
    assert body["source"] == "railways.db"
    assert all(r["source"] == "station" and r["code"] for r in body["results"])
    assert body["results"][0]["code"] == "CNB"

    # Legacy alias searches resolve straight to the railway station
    assert client.get("/api/stations/search?q=Ropar&include_places=false").json()["results"][0]["code"] == "RPAR"
    assert client.get("/api/stations/search?q=Allahabad&include_places=false").json()["results"][0]["code"] == "PRYJ"
    bombay_hits = client.get("/api/stations/search?q=Bombay&include_places=false").json()["results"]
    assert any(r["code"] in {"CSMT", "LTT", "MMCT"} for r in bombay_hits[:5])
    assert any(r["code"] == "CSMT" for r in bombay_hits[:5])

    # Multi-token & punctuation-insensitive search
    mt = client.get("/api/stations/search?q=pt%20dd&include_places=false").json()["results"]
    assert any(r["code"] == "DDU" for r in mt)
    mt2 = client.get("/api/stations/search?q=kanpur%20cen&include_places=false").json()["results"]
    assert mt2[0]["code"] == "CNB"

    # Typo-tolerant fuzzy search
    fz = client.get("/api/stations/search?q=darbanga&include_places=false").json()["results"]
    assert any(r["code"] == "DBG" for r in fz)

    # Exact station selection via station_code force-includes even low-traffic stations
    provider = CSVHubProvider(enable_remote_geocoding=False)
    low_traffic = next(
        st for st in LocalRailwayCatalog().load_station_directory(min_trains=1)
        if st.train_count == 1 and st.code
    )
    loc = provider.resolve_city(f"{low_traffic.name} ({low_traffic.code})")
    assert loc.aliases == [low_traffic.code]

    nearby = client.get(
        f"/api/hubs/nearby?origin={low_traffic.name}&origin_code={low_traffic.code}&dest=Lucknow&dest_code=LKO&origin_radius_km=30&dest_radius_km=50"
    )
    assert nearby.status_code == 200
    assert any(h["code"] == low_traffic.code for h in nearby.json()["included_origin_hubs"])

    # Optimize end-to-end with explicit station codes
    res = optimize_routes(
        origin_city=low_traffic.name,
        origin_station_code=low_traffic.code,
        destination_city="Lucknow",
        dest_station_code="LKO",
        travel_date=date.today() + timedelta(days=10),
        mode_filter="rail",
        hub_provider=provider,
        train_provider=MockTrainProvider(),
        flight_provider=MockFlightProvider(),
    )
    assert any(h.code == low_traffic.code for h in res.included_origin_hubs)
    assert any(h.code == "LKO" for h in res.included_dest_hubs)


def test_security_headers_validation_redaction_and_asset_sync(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("APP_CLIENT_TOKEN", raising=False)
    monkeypatch.setenv("CAPTCHA_ENABLED", "false")
    monkeypatch.setenv("CAPTCHA_SECRET", "MY_CAPTCHA_SECRET_999")
    server._reset_rate_limiter()
    client = TestClient(server.app)

    idx = client.get("/")
    assert idx.status_code == 200
    csp = idx.headers.get("Content-Security-Policy", "")
    assert "script-src 'self';" in csp
    assert "script-src 'self' 'unsafe-inline'" not in csp
    assert idx.headers.get("X-Content-Type-Options") == "nosniff"
    assert idx.headers.get("X-Frame-Options") == "SAMEORIGIN"
    assert idx.headers.get("Cross-Origin-Opener-Policy") == "same-origin"
    assert "camera=()" in idx.headers.get("Permissions-Policy", "")

    # Oversized payload rejected with 413
    big = client.post(
        "/api/optimize",
        content="{" + (" " * 70_000) + "}",
        headers={"Content-Type": "application/json"},
    )
    assert big.status_code == 413

    # Invalid Pydantic inputs rejected with 422
    base = {
        "origin_city": "Rupnagar",
        "destination_city": "Lucknow",
        "travel_date": (date.today() + timedelta(days=10)).isoformat(),
        "use_mock": True,
    }
    assert client.post("/api/optimize", json={**base, "origin_station_code": "../bad"}).status_code == 422
    assert client.post("/api/optimize", json={**base, "preferred_classes": ["INVALID"]}).status_code == 422
    assert client.post("/api/optimize", json={**base, "preferred_classes": ["3A"] * 20}).status_code == 422
    assert client.post("/api/optimize", json={**base, "max_budget_inr": 99_999_999}).status_code == 422
    assert client.post("/api/optimize", json={**base, "depart_after": "99:99"}).status_code == 422

    # Dotfile / traversal blocked
    assert client.get("/.env").status_code == 404

    # Secret & path redaction
    scrubbed = server._redact_secrets(
        r"err MY_CAPTCHA_SECRET_999 Bearer abc.def api_key=xyz123 at C:\Users\alice\secret.py"
    )
    assert "MY_CAPTCHA_SECRET_999" not in scrubbed
    assert "abc.def" not in scrubbed
    assert "xyz123" not in scrubbed
    assert "alice" not in scrubbed

    # URL scheme helper
    assert is_safe_http_url("https://api.irctc.dev") is True
    assert is_safe_http_url("http://127.0.0.1:8000") is True
    assert is_safe_http_url("http://evil.example.com") is False
    assert is_safe_http_url("file:///etc/passwd") is False

    # Bundled Android stations asset matches exported main database CSV
    root = Path(__file__).resolve().parent.parent
    src_csv = root / "data" / "india_stations.csv"
    android_csv = root / "android" / "app" / "src" / "main" / "assets" / "india_stations.csv"
    assert src_csv.is_file() and android_csv.is_file()
    assert src_csv.read_bytes() == android_csv.read_bytes()
    assert client.get("/static/theme-init.js").status_code == 200
