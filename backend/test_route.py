"""Automated unit and API tests for Saans route + departure-time optimizer."""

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
import route_recommend
from route_recommend import (
    calculate_route_hour_metrics,
    sample_route_points,
    score_routes_and_hours,
)
from scoring import IST


@pytest.fixture(autouse=True)
def clear_all_caches() -> None:
    main._FORECAST_CACHE.clear()
    route_recommend._ROUTE_CACHE.clear()
    route_recommend._GEOCODE_CACHE.clear()


def _make_point_forecast(
    start_dt: datetime,
    hours_count: int,
    pm2_5_by_hour: dict[int, float] | None = None,
    vis_by_hour: dict[int, float] | None = None,
) -> dict[datetime, dict]:
    data: dict[datetime, dict] = {}
    for i in range(hours_count):
        ts = start_dt + timedelta(hours=i)
        data[ts] = {
            "pm2_5": (pm2_5_by_hour or {}).get(ts.hour, 100.0),
            "us_aqi": 160.0,
            "temperature_2m": 14.0,
            "relative_humidity_2m": 75.0,
            "visibility_m": (vis_by_hour or {}).get(ts.hour, 5000.0),
        }
    return data


def test_sample_route_points_evenly_spaced() -> None:
    # Straight line along latitude 28.60 from lon 77.10 to 77.30
    coords = [[77.10, 28.60], [77.20, 28.60], [77.30, 28.60]]
    pts = sample_route_points(coords, num_points=5)

    assert len(pts) == 5
    assert pts[0] == pytest.approx((28.60, 77.10))
    assert pts[-1] == pytest.approx((28.60, 77.30))
    # Middle point should be at lon ~77.20
    assert pts[2][1] == pytest.approx(77.20, abs=1e-3)


def test_segment_dose_summation_and_worst_visibility() -> None:
    dep_ts = datetime(2026, 12, 20, 8, 0, tzinfo=IST)
    pts = [(28.60, 77.10), (28.60, 77.20), (28.60, 77.30)]  # 2 segments
    # 60 min duration -> 0.5 hr per segment
    # At 8 AM: point 0 = 100, point 1 = 120, point 2 = 80
    # Segment 0 avg = 110, Segment 1 avg = 100
    # Mode bike (1.4), sensitivity asthma (1.6) -> factor = 2.24
    # Dose = (110 * 0.5 + 100 * 0.5) * 2.24 = 105 * 2.24 = 235.2
    f0 = _make_point_forecast(dep_ts, 3, {8: 100.0, 9: 100.0}, {8: 5000.0, 9: 5000.0})
    f1 = _make_point_forecast(dep_ts, 3, {8: 120.0, 9: 120.0}, {8: 1050.0, 9: 1050.0})
    f2 = _make_point_forecast(dep_ts, 3, {8: 80.0, 9: 80.0}, {8: 4000.0, 9: 4000.0})

    metrics = calculate_route_hour_metrics(
        sample_points=pts,
        point_forecasts=[f0, f1, f2],
        departure_ts=dep_ts,
        duration_seconds=3600.0,
        mode="bike",
        sensitivity="asthma",
    )

    assert metrics["dose"] == pytest.approx(235.2)
    # Worst visibility is 1050m -> ((2000-1050)/1900)*100 * 1.0 (bike) = 50.0
    assert metrics["worst_visibility_m"] == pytest.approx(1050.0)
    assert metrics["visibility_risk"] == pytest.approx(50.0)


def test_best_route_and_hour_selection_with_honesty_note() -> None:
    usual_dt = datetime(2026, 12, 20, 8, 0, tzinfo=IST)
    start_dt = usual_dt - timedelta(hours=1)

    pts = [(28.60, 77.10), (28.60, 77.30)]
    routes_data = [
        {
            "id": 1,
            "distance_m": 32600.0,
            "duration_s": 2160.0,  # 36 min
            "geometry": {"type": "LineString", "coordinates": [[77.10, 28.60], [77.30, 28.60]]},
            "summary": "Barapullah Elevated Rd",
            "sample_points": pts,
        },
        {
            "id": 2,
            "distance_m": 33700.0,
            "duration_s": 2340.0,  # 39 min
            "geometry": {"type": "LineString", "coordinates": [[77.10, 28.60], [77.20, 28.62], [77.30, 28.60]]},
            "summary": "Akshardham Rd",
            "sample_points": pts,
        },
    ]

    # 7 AM = 130, 8 AM = 113, 9 AM = 70 across both routes (<5% route diff)
    f_shared = _make_point_forecast(
        start_dt,
        4,
        pm2_5_by_hour={7: 130.0, 8: 113.0, 9: 70.0, 10: 70.0},
        vis_by_hour={7: 3000.0, 8: 5000.0, 9: 7000.0, 10: 7000.0},
    )
    point_forecasts_by_route = [[f_shared, f_shared], [f_shared, f_shared]]

    result = score_routes_and_hours(
        routes_data=routes_data,
        point_forecasts_by_route=point_forecasts_by_route,
        usual_dt=usual_dt,
        window_hours=1,
        mode="bike",
        sensitivity="asthma",
    )

    assert result["best"]["route_id"] == 1
    assert result["best"]["departure_hour"] == 9
    assert result["best"]["dose_saved_pct"] > 30.0
    assert result["pm25_route_diff_pct"] < 5.0
    assert "less than 5%" in result["explanation_en"]
    assert "5% से कम" in result["explanation_hi"]


def test_route_recommend_endpoint_mocked_and_metro_rejected() -> None:
    client = TestClient(main.app)

    # Metro must be rejected for road routing
    bad_resp = client.post(
        "/route-recommend",
        json={
            "origin": {"name": "Mayur Vihar Phase 1", "latitude": 28.608, "longitude": 77.294},
            "destination": {"name": "Dwarka Sector 15", "latitude": 28.601, "longitude": 77.024},
            "usual_hour": 8,
            "window_hours": 3,
            "mode": "metro",
            "sensitivity": "asthma",
        },
    )
    assert bad_resp.status_code == 422

    now_ist = datetime.now(IST)
    start = now_ist.replace(hour=0, minute=0, second=0, microsecond=0)
    times = [(start + timedelta(hours=i)).strftime("%Y-%m-%dT%H:%M") for i in range(48)]
    pm2_5_list = [115.0 if (i % 24) < 10 else 65.0 for i in range(48)]

    osrm_payload = {
        "code": "Ok",
        "routes": [
            {
                "distance": 32600.0,
                "duration": 2160.0,
                "geometry": {
                    "type": "LineString",
                    "coordinates": [[77.294, 28.608], [77.15, 28.59], [77.024, 28.601]],
                },
                "legs": [
                    {
                        "summary": "Barapullah",
                        "steps": [{"name": "Barapullah Elevated Road"}, {"name": "Ring Road"}],
                    }
                ],
            }
        ],
    }
    aq_payload = {"hourly": {"time": times, "pm2_5": pm2_5_list, "us_aqi": [160.0] * 48}}
    wx_payload = {
        "hourly": {
            "time": times,
            "temperature_2m": [14.0] * 48,
            "relative_humidity_2m": [75.0] * 48,
            "visibility": [5500.0] * 48,
        }
    }

    async def fake_get(url: str, params: dict | None = None, headers: dict | None = None) -> httpx.Response:
        if "project-osrm.org" in url:
            return httpx.Response(200, json=osrm_payload)
        if "air-quality-api.open-meteo.com" in url:
            return httpx.Response(200, json=aq_payload)
        return httpx.Response(200, json=wx_payload)

    with patch("httpx.AsyncClient.get", new=AsyncMock(side_effect=fake_get)):
        resp = client.post(
            "/route-recommend",
            json={
                "origin": {"name": "Mayur Vihar Phase 1, Delhi", "latitude": 28.608, "longitude": 77.294},
                "destination": {"name": "Dwarka Sector 15, Delhi", "latitude": 28.601, "longitude": 77.024},
                "usual_hour": 8,
                "window_hours": 3,
                "mode": "bike",
                "sensitivity": "asthma",
            },
        )

    assert resp.status_code == 200
    data = resp.json()
    assert len(data["routes"]) == 1  # Handles 1 route gracefully
    assert data["best"]["route_id"] == 1
    assert data["best"]["dose_saved_pct"] > 0
    assert data["routes"][0]["summary"] == "Barapullah Elevated Road → Ring Road"
