"""FastAPI application for Saans: winter smog and fog departure optimizer.

Local execution:
    uvicorn main:app --reload --port 8000

AWS Lambda execution:
    handler = Mangum(app)

Note on AWS Lambda caching:
    The 30-minute location cache is stored in process memory as a best-effort
    optimization per Lambda execution environment. Lambda environments can be
    recycled at any time, and separate Lambda instances do not share this
    in-memory cache. It is not persistent or globally shared.
"""

from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta
from typing import Any, Literal

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from mangum import Mangum
from pydantic import BaseModel, Field

from route_recommend import (
    fetch_osrm_routes,
    gather_route_forecasts,
    geocode_place,
    score_routes_and_hours,
)
from scoring import (
    IST,
    ForecastCoverageError,
    resolve_usual_departure,
    score_candidates,
)

AIR_QUALITY_API_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"
WEATHER_API_URL = "https://api.open-meteo.com/v1/forecast"

CACHE_TTL = timedelta(minutes=30)
HTTP_TIMEOUT = httpx.Timeout(connect=5.0, read=10.0, write=5.0, pool=5.0)

# Best-effort in-memory cache keyed by (rounded_lat, rounded_lon).
# Only complete, validated (air-quality + weather) pairs are stored here.
_FORECAST_CACHE: dict[tuple[float, float], dict[str, Any]] = {}


def _get_allowed_origins() -> list[str]:
    """Return allowed CORS origins.

    CORS CONFIGURATION LOCATION:
    For local development, this defaults to ["http://localhost:3000"].
    For production on AWS Amplify, set the ALLOWED_ORIGINS environment variable
    (e.g. "https://main.d1234567890.amplifyapp.com") or replace the default
    list below with your exact Amplify domain. Never use "*" in production.
    """
    raw = os.getenv("ALLOWED_ORIGINS", "").strip()
    if raw:
        origins = [origin.strip().rstrip("/") for origin in raw.split(",") if origin.strip()]
        return [o for o in origins if o != "*"] or ["http://localhost:3000"]
    return ["http://localhost:3000"]


app = FastAPI(
    title="Saans API",
    description="Exposure-dose departure optimizer for winter smog and fog commutes.",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_get_allowed_origins(),
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type"],
)


class RecommendRequest(BaseModel):
    latitude: float = Field(..., ge=-90.0, le=90.0, description="Latitude in decimal degrees")
    longitude: float = Field(..., ge=-180.0, le=180.0, description="Longitude in decimal degrees")
    usual_hour: int = Field(..., ge=0, le=23, description="Usual departure hour (0-23, Asia/Kolkata)")
    duration_minutes: float = Field(..., gt=0.0, le=720.0, description="Commute duration in minutes")
    mode: Literal["walk", "bike", "auto", "bus", "metro", "car"]
    sensitivity: Literal["none", "child", "elderly", "asthma"]
    window_hours: int = Field(..., ge=0, le=12, description="Flexibility window (+/- hours)")


class HourlyForecastItem(BaseModel):
    hour: int
    timestamp: str
    pm2_5: float
    us_aqi: float
    temperature_2m: float
    relative_humidity_2m: float
    visibility_m: float
    dose: float
    visibility_risk: float
    normalised_dose: float
    score: float
    is_best: bool
    is_usual: bool


class RecommendResponse(BaseModel):
    best_hour: int
    best_timestamp: str
    dose_saved_pct: float
    usual_hour: int
    usual_dose: float
    best_dose: float
    usual_pm2_5: float
    best_pm2_5: float
    usual_visibility_m: float
    best_visibility_m: float
    forecast_date: str
    timezone: str
    forecast_fetched_at: str
    cache_status: Literal["fresh", "cached", "stale"]
    explanation_en: str
    explanation_hi: str
    hourly: list[HourlyForecastItem]


def _cache_key(latitude: float, longitude: float) -> tuple[float, float]:
    return (round(latitude, 3), round(longitude, 3))


def _parse_open_meteo_timestamp(raw_ts: str) -> datetime:
    parsed = datetime.fromisoformat(raw_ts)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=IST)
    return parsed.astimezone(IST)


def _merge_and_validate_payloads(
    aq_payload: Any,
    weather_payload: Any,
) -> dict[datetime, dict[str, Any]]:
    """Validate and merge Open-Meteo air-quality and weather hourly payloads."""
    if not isinstance(aq_payload, dict) or not isinstance(weather_payload, dict):
        raise ValueError("Upstream Open-Meteo response is not a JSON object.")

    aq_hourly = aq_payload.get("hourly")
    wx_hourly = weather_payload.get("hourly")
    if not isinstance(aq_hourly, dict) or not isinstance(wx_hourly, dict):
        raise ValueError("Missing 'hourly' object in Open-Meteo response.")

    aq_times = aq_hourly.get("time")
    pm2_5_list = aq_hourly.get("pm2_5")
    us_aqi_list = aq_hourly.get("us_aqi")

    wx_times = wx_hourly.get("time")
    temp_list = wx_hourly.get("temperature_2m")
    rh_list = wx_hourly.get("relative_humidity_2m")
    vis_list = wx_hourly.get("visibility")

    required_lists = (aq_times, pm2_5_list, us_aqi_list, wx_times, temp_list, rh_list, vis_list)
    if any(not isinstance(lst, list) or len(lst) == 0 for lst in required_lists):
        raise ValueError("Missing or empty hourly forecast arrays in Open-Meteo response.")

    if len(aq_times) != len(pm2_5_list) or len(aq_times) != len(us_aqi_list):
        raise ValueError("Mismatched air-quality hourly array lengths.")
    if len(wx_times) != len(temp_list) or len(wx_times) != len(rh_list) or len(wx_times) != len(vis_list):
        raise ValueError("Mismatched weather hourly array lengths.")

    aq_by_ts: dict[datetime, dict[str, Any]] = {}
    for raw_ts, pm2_5, us_aqi in zip(aq_times, pm2_5_list, us_aqi_list):
        if not isinstance(raw_ts, str):
            continue
        ts = _parse_open_meteo_timestamp(raw_ts)
        aq_by_ts[ts] = {"pm2_5": pm2_5, "us_aqi": us_aqi}

    merged: dict[datetime, dict[str, Any]] = {}
    for raw_ts, temp, rh, vis in zip(wx_times, temp_list, rh_list, vis_list):
        if not isinstance(raw_ts, str):
            continue
        ts = _parse_open_meteo_timestamp(raw_ts)
        if ts in aq_by_ts:
            merged[ts] = {
                "pm2_5": aq_by_ts[ts]["pm2_5"],
                "us_aqi": aq_by_ts[ts]["us_aqi"],
                "temperature_2m": temp,
                "relative_humidity_2m": rh,
                "visibility_m": vis,
            }

    if not merged:
        raise ValueError("No overlapping hourly timestamps between air-quality and weather data.")

    return merged


async def _fetch_open_meteo_pair(latitude: float, longitude: float) -> dict[datetime, dict[str, Any]]:
    """Fetch air-quality and weather forecasts concurrently with no retry loops."""
    aq_params = {
        "latitude": latitude,
        "longitude": longitude,
        "hourly": "pm2_5,us_aqi",
        "forecast_days": 2,
        "timezone": "Asia/Kolkata",
    }
    wx_params = {
        "latitude": latitude,
        "longitude": longitude,
        "hourly": "temperature_2m,relative_humidity_2m,visibility",
        "forecast_days": 2,
        "timezone": "Asia/Kolkata",
    }

    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
        aq_resp, wx_resp = await asyncio.gather(
            client.get(AIR_QUALITY_API_URL, params=aq_params),
            client.get(WEATHER_API_URL, params=wx_params),
        )

    if aq_resp.status_code != 200:
        raise RuntimeError(f"Open-Meteo air-quality API returned HTTP {aq_resp.status_code}.")
    if wx_resp.status_code != 200:
        raise RuntimeError(f"Open-Meteo weather API returned HTTP {wx_resp.status_code}.")

    aq_payload = aq_resp.json()
    weather_payload = wx_resp.json()
    return _merge_and_validate_payloads(aq_payload, weather_payload)


async def get_forecast_data(
    latitude: float,
    longitude: float,
    now: datetime | None = None,
) -> tuple[dict[datetime, dict[str, Any]], str, str]:
    """Return (forecast_by_ts, fetched_at_iso, cache_status) using 30-min location cache."""
    now_ist = datetime.now(IST) if now is None else now.astimezone(IST)
    key = _cache_key(latitude, longitude)
    cached_entry = _FORECAST_CACHE.get(key)

    if cached_entry is not None and now_ist < cached_entry["expires_at"]:
        return cached_entry["forecast_by_ts"], cached_entry["fetched_at"], "cached"

    try:
        merged_forecast = await _fetch_open_meteo_pair(latitude, longitude)
    except Exception as exc:
        # Never overwrite or mix a complete cached entry with a partial/failed refresh.
        if cached_entry is not None:
            return cached_entry["forecast_by_ts"], cached_entry["fetched_at"], "stale"
        raise HTTPException(
            status_code=502,
            detail=f"Forecast data is temporarily unavailable from Open-Meteo: {exc}",
        ) from exc

    fetched_at_iso = now_ist.isoformat()
    _FORECAST_CACHE[key] = {
        "fetched_at": fetched_at_iso,
        "expires_at": now_ist + CACHE_TTL,
        "forecast_by_ts": merged_forecast,
    }
    return merged_forecast, fetched_at_iso, "fresh"


class PlacePoint(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    latitude: float = Field(..., ge=-90.0, le=90.0)
    longitude: float = Field(..., ge=-180.0, le=180.0)


class RouteRecommendRequest(BaseModel):
    origin: PlacePoint
    destination: PlacePoint
    usual_hour: int = Field(..., ge=0, le=23)
    window_hours: int = Field(..., ge=0, le=12)
    mode: Literal["walk", "bike", "auto", "bus", "car"]
    sensitivity: Literal["none", "child", "elderly", "asthma"]


class RouteHourlyItem(BaseModel):
    hour: int
    timestamp: str
    avg_pm2_5: float
    worst_visibility_m: float
    dose: float
    visibility_risk: float
    normalised_dose: float
    score: float
    is_best: bool
    is_usual: bool


class RouteOption(BaseModel):
    id: int
    distance_km: float
    duration_min: float
    geometry: dict[str, Any]
    summary: str
    hourly: list[RouteHourlyItem]


class BestRouteSelection(BaseModel):
    route_id: int
    departure_hour: int
    departure_timestamp: str
    dose: float
    dose_saved_pct: float
    score: float


class UsualRouteSelection(BaseModel):
    route_id: int
    departure_hour: int
    departure_timestamp: str
    dose: float
    avg_pm2_5: float
    duration_min: float


class RouteRecommendResponse(BaseModel):
    origin: PlacePoint
    destination: PlacePoint
    forecast_date: str
    timezone: str
    cache_status: Literal["fresh", "cached", "stale"]
    routes: list[RouteOption]
    best: BestRouteSelection
    usual: UsualRouteSelection
    fastest_route_id: int
    pm25_route_diff_pct: float
    explanation_en: str
    explanation_hi: str


@app.get("/health")
async def health() -> dict[str, str]:
    """Health check endpoint."""
    return {"status": "ok"}


@app.get("/geocode")
async def geocode(q: str = Query(..., min_length=2, max_length=150)) -> dict[str, Any]:
    """Geocode a place name in India via Nominatim with caching."""
    try:
        matches = await geocode_place(q)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Geocoding service temporarily unavailable: {exc}",
        ) from exc
    return {"query": q, "results": matches}


@app.post("/route-recommend", response_model=RouteRecommendResponse)
async def route_recommend(payload: RouteRecommendRequest) -> RouteRecommendResponse:
    """Optimize both road route and departure hour using OSRM + Open-Meteo."""
    now_ist = datetime.now(IST)
    usual_dt = resolve_usual_departure(payload.usual_hour, now=now_ist)

    try:
        routes = await fetch_osrm_routes(
            origin_lat=payload.origin.latitude,
            origin_lon=payload.origin.longitude,
            dest_lat=payload.destination.latitude,
            dest_lon=payload.destination.longitude,
            mode=payload.mode,
            now=now_ist,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Routing service temporarily unavailable: {exc}",
        ) from exc

    async def _fetch_point(lat: float, lon: float):
        return await get_forecast_data(lat, lon, now=now_ist)

    point_forecasts_by_route, cache_status = await gather_route_forecasts(
        routes, _fetch_point
    )

    try:
        result = score_routes_and_hours(
            routes_data=routes,
            point_forecasts_by_route=point_forecasts_by_route,
            usual_dt=usual_dt,
            window_hours=payload.window_hours,
            mode=payload.mode,
            sensitivity=payload.sensitivity,
        )
    except ForecastCoverageError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    return RouteRecommendResponse(
        origin=payload.origin,
        destination=payload.destination,
        forecast_date=usual_dt.date().isoformat(),
        timezone="Asia/Kolkata",
        cache_status=cache_status,
        **result,
    )


@app.post("/recommend", response_model=RecommendResponse)
async def recommend(payload: RecommendRequest) -> RecommendResponse:
    """Compute hourly PM2.5 dose, visibility risk, and best departure recommendation."""
    now_ist = datetime.now(IST)
    usual_dt = resolve_usual_departure(payload.usual_hour, now=now_ist)

    forecast_by_ts, fetched_at_iso, cache_status = await get_forecast_data(
        payload.latitude,
        payload.longitude,
        now=now_ist,
    )

    try:
        scored = score_candidates(
            forecast_by_ts=forecast_by_ts,
            usual_dt=usual_dt,
            window_hours=payload.window_hours,
            duration_minutes=payload.duration_minutes,
            mode=payload.mode,
            sensitivity=payload.sensitivity,
        )
    except ForecastCoverageError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    return RecommendResponse(
        **scored,
        forecast_date=usual_dt.date().isoformat(),
        timezone="Asia/Kolkata",
        forecast_fetched_at=fetched_at_iso,
        cache_status=cache_status,
    )


handler = Mangum(app)
