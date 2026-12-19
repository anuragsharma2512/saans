"""Automated unit and API integration tests for Saans backend."""

from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(__file__))

import main
from scoring import (
    IST,
    ForecastCoverageError,
    build_candidate_timestamps,
    calculate_dose,
    calculate_dose_saved_pct,
    calculate_visibility_risk,
    resolve_usual_departure,
    score_candidates,
)


def _make_forecast_map(
    start_dt: datetime,
    hours_count: int,
    pm2_5_values: list[float] | None = None,
    visibility_values: list[float] | None = None,
) -> dict[datetime, dict]:
    forecast: dict[datetime, dict] = {}
    for idx in range(hours_count):
        ts = start_dt + timedelta(hours=idx)
        pm2_5 = pm2_5_values[idx] if pm2_5_values else 80.0
        vis = visibility_values[idx] if visibility_values else 4000.0
        forecast[ts] = {
            "pm2_5": pm2_5,
            "us_aqi": 150.0,
            "temperature_2m": 14.0,
            "relative_humidity_2m": 75.0,
            "visibility_m": vis,
        }
    return forecast


def _make_open_meteo_payloads(
    base_date: datetime,
    hours: int = 48,
    pm2_5_override: dict[int, float] | None = None,
    vis_override: dict[int, float] | None = None,
) -> tuple[dict, dict]:
    """Build 48-hour Open-Meteo air-quality and weather JSON payloads."""
    start = base_date.replace(hour=0, minute=0, second=0, microsecond=0)
    times = [(start + timedelta(hours=i)).strftime("%Y-%m-%dT%H:%M") for i in range(hours)]

    pm2_5_list = [
        (pm2_5_override or {}).get(i, 120.0 if (i % 24) < 11 else 45.0)
        for i in range(hours)
    ]
    us_aqi_list = [170.0 if p > 80 else 90.0 for p in pm2_5_list]
    temp_list = [12.0 + (i % 24) * 0.4 for i in range(hours)]
    rh_list = [85.0 - (i % 24) * 1.2 for i in range(hours)]
    vis_list = [
        (vis_override or {}).get(i, 1800.0 if (i % 24) < 9 else 7000.0)
        for i in range(hours)
    ]

    aq_payload = {
        "hourly": {
            "time": times,
            "pm2_5": pm2_5_list,
            "us_aqi": us_aqi_list,
        }
    }
    wx_payload = {
        "hourly": {
            "time": times,
            "temperature_2m": temp_list,
            "relative_humidity_2m": rh_list,
            "visibility": vis_list,
        }
    }
    return aq_payload, wx_payload


@pytest.fixture(autouse=True)
def clear_cache() -> None:
    main._FORECAST_CACHE.clear()


# --- Scoring Tests ---


def test_calculate_dose_exact() -> None:
    dose = calculate_dose(pm2_5=100.0, duration_minutes=45, mode="bike", sensitivity="asthma")
    assert dose == pytest.approx(168.0)


def test_visibility_risk_zero_at_or_above_2000m() -> None:
    assert calculate_visibility_risk(2000.0, "bike") == pytest.approx(0.0)
    assert calculate_visibility_risk(5500.0, "walk") == pytest.approx(0.0)


def test_visibility_risk_100_at_or_below_100m() -> None:
    assert calculate_visibility_risk(100.0, "bike") == pytest.approx(100.0)
    assert calculate_visibility_risk(50.0, "bike") == pytest.approx(100.0)
    assert calculate_visibility_risk(50.0, "metro") == pytest.approx(5.0)


def test_visibility_risk_intermediate_linear_interpolation() -> None:
    risk = calculate_visibility_risk(1050.0, "car")
    assert risk == pytest.approx(35.0)


def test_best_hour_selection_lowest_score() -> None:
    usual_dt = datetime(2026, 12, 20, 8, 0, tzinfo=IST)
    start_dt = usual_dt - timedelta(hours=2)
    pm2_5_vals = [140.0, 120.0, 112.0, 70.0, 42.0]
    vis_vals = [2000.0, 3000.0, 5500.0, 6500.0, 7500.0]
    forecast = _make_forecast_map(start_dt, 5, pm2_5_vals, vis_vals)

    result = score_candidates(
        forecast_by_ts=forecast,
        usual_dt=usual_dt,
        window_hours=2,
        duration_minutes=45,
        mode="bike",
        sensitivity="asthma",
    )

    assert result["best_hour"] == 10
    assert result["best_timestamp"] == datetime(2026, 12, 20, 10, 0, tzinfo=IST).isoformat()
    assert result["usual_hour"] == 8
    assert result["best_pm2_5"] == pytest.approx(42.0)
    assert result["usual_pm2_5"] == pytest.approx(112.0)
    assert sum(1 for item in result["hourly"] if item["is_best"]) == 1
    assert sum(1 for item in result["hourly"] if item["is_usual"]) == 1


def test_dose_saved_percentage_positive_and_negative() -> None:
    assert calculate_dose_saved_pct(100.0, 38.0) == pytest.approx(62.0)
    assert calculate_dose_saved_pct(50.0, 60.0) == pytest.approx(-20.0)


def test_zero_dose_no_division_by_zero() -> None:
    assert calculate_dose_saved_pct(0.0, 0.0) == pytest.approx(0.0)

    usual_dt = datetime(2026, 12, 20, 8, 0, tzinfo=IST)
    start_dt = usual_dt - timedelta(hours=1)
    forecast = _make_forecast_map(start_dt, 3, [0.0, 0.0, 0.0], [3000.0, 3000.0, 3000.0])

    result = score_candidates(
        forecast_by_ts=forecast,
        usual_dt=usual_dt,
        window_hours=1,
        duration_minutes=30,
        mode="walk",
        sensitivity="none",
    )
    assert result["dose_saved_pct"] == pytest.approx(0.0)
    assert result["usual_dose"] == pytest.approx(0.0)
    assert result["best_dose"] == pytest.approx(0.0)


def test_equal_score_tie_breaking_is_chronological() -> None:
    usual_dt = datetime(2026, 12, 20, 8, 0, tzinfo=IST)
    start_dt = usual_dt - timedelta(hours=1)
    forecast = _make_forecast_map(start_dt, 3, [50.0, 100.0, 50.0], [4000.0, 4000.0, 4000.0])

    result = score_candidates(
        forecast_by_ts=forecast,
        usual_dt=usual_dt,
        window_hours=1,
        duration_minutes=30,
        mode="auto",
        sensitivity="none",
    )
    assert result["best_hour"] == 7
    assert result["best_timestamp"] == datetime(2026, 12, 20, 7, 0, tzinfo=IST).isoformat()


def test_sensitivity_changes_absolute_dose_not_normalized_ranking() -> None:
    usual_dt = datetime(2026, 12, 20, 8, 0, tzinfo=IST)
    start_dt = usual_dt - timedelta(hours=2)
    pm2_5_vals = [130.0, 110.0, 90.0, 60.0, 40.0]
    vis_vals = [1200.0, 1500.0, 2200.0, 3000.0, 4000.0]
    forecast = _make_forecast_map(start_dt, 5, pm2_5_vals, vis_vals)

    res_none = score_candidates(forecast, usual_dt, 2, 45, "bike", "none")
    res_asthma = score_candidates(forecast, usual_dt, 2, 45, "bike", "asthma")

    assert res_asthma["usual_dose"] == pytest.approx(res_none["usual_dose"] * 1.6)
    assert res_asthma["best_dose"] == pytest.approx(res_none["best_dose"] * 1.6)

    assert res_asthma["best_hour"] == res_none["best_hour"]
    assert res_asthma["best_timestamp"] == res_none["best_timestamp"]
    assert res_asthma["dose_saved_pct"] == pytest.approx(res_none["dose_saved_pct"])
    for h_none, h_asthma in zip(res_none["hourly"], res_asthma["hourly"]):
        assert h_asthma["normalised_dose"] == pytest.approx(h_none["normalised_dose"])
        assert h_asthma["score"] == pytest.approx(h_none["score"])


def test_past_departure_hour_resolves_to_tomorrow_ist() -> None:
    now_10am = datetime(2026, 12, 19, 10, 0, tzinfo=IST)
    assert resolve_usual_departure(8, now=now_10am) == datetime(2026, 12, 20, 8, 0, tzinfo=IST)

    now_7am = datetime(2026, 12, 19, 7, 0, tzinfo=IST)
    assert resolve_usual_departure(8, now=now_7am) == datetime(2026, 12, 19, 8, 0, tzinfo=IST)


def test_midnight_crossing_window_selects_exact_date_and_timestamp() -> None:
    usual_dt = datetime(2026, 12, 20, 1, 0, tzinfo=IST)
    candidates = build_candidate_timestamps(usual_dt, window_hours=3)
    assert candidates[0] == datetime(2026, 12, 19, 22, 0, tzinfo=IST)
    assert candidates[-1] == datetime(2026, 12, 20, 4, 0, tzinfo=IST)

    start_dt = datetime(2026, 12, 19, 22, 0, tzinfo=IST)
    pm2_5_vals = [150.0, 40.0, 120.0, 110.0, 100.0, 95.0, 90.0]
    forecast = _make_forecast_map(start_dt, 7, pm2_5_vals)

    result = score_candidates(forecast, usual_dt, 3, 30, "auto", "none")
    assert result["best_hour"] == 23
    assert result["best_timestamp"] == datetime(2026, 12, 19, 23, 0, tzinfo=IST).isoformat()

    del forecast[datetime(2026, 12, 19, 23, 0, tzinfo=IST)]
    forecast[datetime(2026, 12, 20, 23, 0, tzinfo=IST)] = {
        "pm2_5": 10.0,
        "us_aqi": 20.0,
        "temperature_2m": 15.0,
        "relative_humidity_2m": 60.0,
        "visibility_m": 8000.0,
    }
    with pytest.raises(ForecastCoverageError):
        score_candidates(forecast, usual_dt, 3, 30, "auto", "none")


# --- API & Cache Tests ---


def test_health_endpoint() -> None:
    client = TestClient(main.app)
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_invalid_hour_returns_422() -> None:
    client = TestClient(main.app)
    resp = client.post(
        "/recommend",
        json={
            "latitude": 28.61,
            "longitude": 77.20,
            "usual_hour": 25,
            "duration_minutes": 45,
            "mode": "bike",
            "sensitivity": "asthma",
            "window_hours": 6,
        },
    )
    assert resp.status_code == 422


def test_invalid_travel_mode_returns_422() -> None:
    client = TestClient(main.app)
    resp = client.post(
        "/recommend",
        json={
            "latitude": 28.61,
            "longitude": 77.20,
            "usual_hour": 8,
            "duration_minutes": 45,
            "mode": "helicopter",
            "sensitivity": "asthma",
            "window_hours": 6,
        },
    )
    assert resp.status_code == 422


def test_invalid_sensitivity_returns_422() -> None:
    client = TestClient(main.app)
    resp = client.post(
        "/recommend",
        json={
            "latitude": 28.61,
            "longitude": 77.20,
            "usual_hour": 8,
            "duration_minutes": 45,
            "mode": "bike",
            "sensitivity": "athlete",
            "window_hours": 6,
        },
    )
    assert resp.status_code == 422


def test_invalid_coordinates_rejected_422() -> None:
    client = TestClient(main.app)
    resp = client.post(
        "/recommend",
        json={
            "latitude": 120.0,
            "longitude": 200.0,
            "usual_hour": 8,
            "duration_minutes": 45,
            "mode": "bike",
            "sensitivity": "asthma",
            "window_hours": 6,
        },
    )
    assert resp.status_code == 422


def test_missing_forecast_fields_handled_safely() -> None:
    client = TestClient(main.app)

    async def fake_get(url: str, params: dict | None = None) -> httpx.Response:
        return httpx.Response(200, json={"hourly": {"time": []}})

    with patch("main.httpx.AsyncClient.get", new=AsyncMock(side_effect=fake_get)):
        resp = client.post(
            "/recommend",
            json={
                "latitude": 28.61,
                "longitude": 77.20,
                "usual_hour": 8,
                "duration_minutes": 45,
                "mode": "bike",
                "sensitivity": "asthma",
                "window_hours": 6,
            },
        )
    assert resp.status_code == 502


def test_cache_fresh_then_cached_prevents_upstream_calls() -> None:
    client = TestClient(main.app)
    now_ist = datetime.now(IST)
    aq_payload, wx_payload = _make_open_meteo_payloads(now_ist)
    call_count = 0

    async def fake_get(url: str, params: dict | None = None) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        if "air-quality" in url:
            return httpx.Response(200, json=aq_payload)
        return httpx.Response(200, json=wx_payload)

    body = {
        "latitude": 28.61,
        "longitude": 77.20,
        "usual_hour": 8,
        "duration_minutes": 45,
        "mode": "bike",
        "sensitivity": "asthma",
        "window_hours": 6,
    }

    with patch("main.httpx.AsyncClient.get", new=AsyncMock(side_effect=fake_get)):
        r1 = client.post("/recommend", json=body)
        r2 = client.post("/recommend", json=body)

    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r1.json()["cache_status"] == "fresh"
    assert r2.json()["cache_status"] == "cached"
    # 2 HTTP calls on first request (air-quality + weather), 0 on second request
    assert call_count == 2


def test_stale_cache_served_after_429_and_partial_failure_does_not_corrupt_cache() -> None:
    client = TestClient(main.app)
    now_ist = datetime.now(IST)
    aq_payload, wx_payload = _make_open_meteo_payloads(now_ist)

    async def fake_get_ok(url: str, params: dict | None = None) -> httpx.Response:
        if "air-quality" in url:
            return httpx.Response(200, json=aq_payload)
        return httpx.Response(200, json=wx_payload)

    body = {
        "latitude": 28.61,
        "longitude": 77.20,
        "usual_hour": 8,
        "duration_minutes": 45,
        "mode": "bike",
        "sensitivity": "asthma",
        "window_hours": 6,
    }

    with patch("main.httpx.AsyncClient.get", new=AsyncMock(side_effect=fake_get_ok)):
        r1 = client.post("/recommend", json=body)
    assert r1.status_code == 200
    original_fetched_at = r1.json()["forecast_fetched_at"]

    # Expire the cache entry to force refresh attempt
    key = main._cache_key(28.61, 77.20)
    main._FORECAST_CACHE[key]["expires_at"] = datetime.now(IST) - timedelta(minutes=1)

    # Partial failure: air quality returns 200 with different data, weather returns 429
    bad_aq_payload, _ = _make_open_meteo_payloads(now_ist, pm2_5_override={i: 999.0 for i in range(48)})

    async def fake_get_partial_429(url: str, params: dict | None = None) -> httpx.Response:
        if "air-quality" in url:
            return httpx.Response(200, json=bad_aq_payload)
        return httpx.Response(429, json={"reason": "rate limit"})

    with patch("main.httpx.AsyncClient.get", new=AsyncMock(side_effect=fake_get_partial_429)):
        r2 = client.post("/recommend", json=body)

    assert r2.status_code == 200
    data2 = r2.json()
    assert data2["cache_status"] == "stale"
    # Must serve previous complete cache, not the 999.0 partial AQ payload
    assert data2["forecast_fetched_at"] == original_fetched_at
    assert data2["best_pm2_5"] != pytest.approx(999.0)


def test_no_cache_plus_429_returns_502() -> None:
    client = TestClient(main.app)

    async def fake_get_429(url: str, params: dict | None = None) -> httpx.Response:
        return httpx.Response(429, json={"reason": "rate limit"})

    with patch("main.httpx.AsyncClient.get", new=AsyncMock(side_effect=fake_get_429)):
        resp = client.post(
            "/recommend",
            json={
                "latitude": 28.61,
                "longitude": 77.20,
                "usual_hour": 8,
                "duration_minutes": 45,
                "mode": "bike",
                "sensitivity": "asthma",
                "window_hours": 6,
            },
        )
    assert resp.status_code == 502


def test_api_response_consistency() -> None:
    client = TestClient(main.app)
    now_ist = datetime.now(IST)
    aq_payload, wx_payload = _make_open_meteo_payloads(now_ist)

    async def fake_get_ok(url: str, params: dict | None = None) -> httpx.Response:
        if "air-quality" in url:
            return httpx.Response(200, json=aq_payload)
        return httpx.Response(200, json=wx_payload)

    with patch("main.httpx.AsyncClient.get", new=AsyncMock(side_effect=fake_get_ok)):
        resp = client.post(
            "/recommend",
            json={
                "latitude": 28.61,
                "longitude": 77.20,
                "usual_hour": 8,
                "duration_minutes": 45,
                "mode": "bike",
                "sensitivity": "asthma",
                "window_hours": 6,
            },
        )

    assert resp.status_code == 200
    data = resp.json()
    best_items = [item for item in data["hourly"] if item["is_best"]]
    usual_items = [item for item in data["hourly"] if item["is_usual"]]

    assert len(best_items) == 1
    assert len(usual_items) == 1

    best_item = best_items[0]
    usual_item = usual_items[0]

    assert data["best_hour"] == best_item["hour"]
    assert data["best_timestamp"] == best_item["timestamp"]
    assert data["best_dose"] == pytest.approx(best_item["dose"])
    assert data["usual_hour"] == usual_item["hour"]
    assert data["usual_dose"] == pytest.approx(usual_item["dose"])
    expected_saved = calculate_dose_saved_pct(usual_item["dose"], best_item["dose"])
    assert data["dose_saved_pct"] == pytest.approx(expected_saved)
