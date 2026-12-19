"""Route + departure-time optimization engine for Saans.

Pure-Python domain logic for:
- Sample-point interpolation along GeoJSON LineString routes
- Segment-level PM2.5 dose summation and worst-visibility risk
- Cross-(route x hour) normalization and best-pair selection
- Dynamic English and Hindi explanations with <5% model-resolution honesty
- OSRM routing and Nominatim/Open-Meteo geocoding helpers with caching
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Any, Callable, Coroutine
from zoneinfo import ZoneInfo

import httpx

from scoring import (
    IST,
    MODE_FACTORS,
    MODE_LABELS_HI,
    SENSITIVITY_FACTORS,
    ForecastCoverageError,
    build_candidate_timestamps,
    calculate_dose_saved_pct,
    calculate_visibility_risk,
    format_hour_12h,
)

OSRM_BASE_URL = "https://router.project-osrm.org/route/v1"
NOMINATIM_SEARCH_URL = "https://nominatim.openstreetmap.org/search"
GEOCODE_USER_AGENT = "SaansWinterHacks2026/1.0 (https://github.com/anuragsharma2512/saans)"

SUPPORTED_ROUTE_MODES = ("walk", "bike", "auto", "bus", "car")
OSRM_PROFILE_BY_MODE: dict[str, str] = {
    "walk": "foot",
    "bike": "bike",
    "auto": "driving",
    "bus": "driving",
    "car": "driving",
}

ROUTE_CACHE_TTL = timedelta(minutes=60)
GEOCODE_CACHE_TTL = timedelta(hours=6)
EXTERNAL_TIMEOUT = httpx.Timeout(connect=5.0, read=12.0, write=5.0, pool=5.0)

_ROUTE_CACHE: dict[tuple[str, float, float, float, float], dict[str, Any]] = {}
_GEOCODE_CACHE: dict[str, dict[str, Any]] = {}


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Calculate great-circle distance in metres between two (lat, lon) points."""
    r = 6371000.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lam = math.radians(lon2 - lon1)
    a = math.sin(d_phi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lam / 2.0) ** 2
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))


def sample_route_points(
    coordinates: list[list[float]],
    num_points: int = 6,
) -> list[tuple[float, float]]:
    """Sample `num_points` (5-8) evenly spaced (lat, lon) points along a GeoJSON LineString.

    GeoJSON coordinates are [lon, lat]. Returned tuples are (lat, lon).
    """
    if not coordinates:
        raise ValueError("Route geometry coordinates cannot be empty.")
    if num_points < 2:
        raise ValueError("num_points must be at least 2.")

    if len(coordinates) == 1:
        lon, lat = float(coordinates[0][0]), float(coordinates[0][1])
        return [(lat, lon) for _ in range(num_points)]

    # Build cumulative distance table along the polyline
    pts = [(float(c[1]), float(c[0])) for c in coordinates]  # (lat, lon)
    cum_dist = [0.0]
    for i in range(1, len(pts)):
        d = _haversine_m(pts[i - 1][0], pts[i - 1][1], pts[i][0], pts[i][1])
        cum_dist.append(cum_dist[-1] + d)

    total_dist = cum_dist[-1]
    if total_dist == 0.0:
        return [pts[0] for _ in range(num_points)]

    sampled: list[tuple[float, float]] = []
    seg_idx = 0
    for k in range(num_points):
        target = (k / (num_points - 1)) * total_dist
        while seg_idx < len(cum_dist) - 2 and cum_dist[seg_idx + 1] < target:
            seg_idx += 1
        d0 = cum_dist[seg_idx]
        d1 = cum_dist[seg_idx + 1]
        if d1 == d0:
            sampled.append(pts[seg_idx])
        else:
            frac = (target - d0) / (d1 - d0)
            lat = pts[seg_idx][0] + frac * (pts[seg_idx + 1][0] - pts[seg_idx][0])
            lon = pts[seg_idx][1] + frac * (pts[seg_idx + 1][1] - pts[seg_idx][1])
            sampled.append((lat, lon))

    return sampled


def extract_route_summary(osrm_route: dict[str, Any]) -> str:
    """Extract main road names from OSRM route steps or leg summary."""
    road_names: list[str] = []
    seen: set[str] = set()
    for leg in osrm_route.get("legs", []):
        for step in leg.get("steps", []):
            name = (step.get("name") or "").strip()
            if name and name not in seen:
                seen.add(name)
                road_names.append(name)
                if len(road_names) >= 4:
                    break
        if len(road_names) >= 4:
            break

    if road_names:
        return " → ".join(road_names)

    leg_summaries = [
        (leg.get("summary") or "").strip()
        for leg in osrm_route.get("legs", [])
        if (leg.get("summary") or "").strip()
    ]
    return ", ".join(leg_summaries) if leg_summaries else "Direct road route"


def calculate_route_hour_metrics(
    sample_points: list[tuple[float, float]],
    point_forecasts: list[dict[datetime, dict[str, Any]]],
    departure_ts: datetime,
    duration_seconds: float,
    mode: str,
    sensitivity: str,
) -> dict[str, Any]:
    """Calculate segment-summed PM2.5 dose, avg PM2.5, and worst-visibility risk for one hour."""
    if mode not in MODE_FACTORS:
        raise ValueError(f"Unsupported route mode: {mode}")
    if sensitivity not in SENSITIVITY_FACTORS:
        raise ValueError(f"Unsupported sensitivity: {sensitivity}")
    if len(sample_points) < 2 or len(sample_points) != len(point_forecasts):
        raise ValueError("sample_points and point_forecasts must align and have >= 2 points.")

    n_pts = len(sample_points)
    dep_ist = departure_ts.astimezone(IST)
    point_pm25: list[float] = []
    point_vis: list[float] = []

    for idx in range(n_pts):
        frac = idx / (n_pts - 1)
        arrival_dt = dep_ist + timedelta(seconds=frac * duration_seconds)
        lookup_hour = arrival_dt.replace(minute=0, second=0, microsecond=0)
        forecast_map = point_forecasts[idx]

        entry = forecast_map.get(lookup_hour) or forecast_map.get(dep_ist)
        if entry is None:
            raise ForecastCoverageError(
                f"Missing forecast data for route point {idx} at {lookup_hour.isoformat()}."
            )

        pm2_5 = entry.get("pm2_5")
        vis_m = entry.get("visibility_m")
        if pm2_5 is None or vis_m is None:
            raise ForecastCoverageError(
                f"Incomplete forecast fields for route point {idx} at {lookup_hour.isoformat()}."
            )
        point_pm25.append(float(pm2_5))
        point_vis.append(float(vis_m))

    segment_hours = (duration_seconds / 3600.0) / (n_pts - 1)
    mode_factor = MODE_FACTORS[mode]
    sens_factor = SENSITIVITY_FACTORS[sensitivity]

    total_dose = 0.0
    for idx in range(n_pts - 1):
        avg_seg_pm25 = (point_pm25[idx] + point_pm25[idx + 1]) / 2.0
        total_dose += avg_seg_pm25 * segment_hours * mode_factor * sens_factor

    avg_pm25 = sum(point_pm25) / len(point_pm25)
    worst_visibility_m = min(point_vis)
    visibility_risk = calculate_visibility_risk(worst_visibility_m, mode)

    return {
        "hour": dep_ist.hour,
        "timestamp": dep_ist.isoformat(),
        "avg_pm2_5": avg_pm25,
        "worst_visibility_m": worst_visibility_m,
        "dose": total_dose,
        "visibility_risk": visibility_risk,
    }


def generate_route_explanations(
    best_route: dict[str, Any],
    best_hour_entry: dict[str, Any],
    usual_route: dict[str, Any],
    usual_hour_entry: dict[str, Any],
    dose_saved_pct: float,
    mode: str,
    pm25_diff_pct: float,
) -> tuple[str, str]:
    """Generate honest English and Hindi explanations for route + departure-time selection."""
    usual_label = format_hour_12h(usual_hour_entry["hour"])
    best_label = format_hour_12h(best_hour_entry["hour"])
    best_dur = best_route["duration_min"]
    usual_dur = usual_route["duration_min"]

    if dose_saved_pct >= 0:
        saving_en = f"an estimated {dose_saved_pct:.1f}% lower PM2.5 dose"
        saving_hi = f"अनुमानित PM2.5 खुराक में लगभग {dose_saved_pct:.1f}% की कमी"
    else:
        saving_en = f"a {abs(dose_saved_pct):.1f}% higher PM2.5 dose (offset by lower fog visibility risk)"
        saving_hi = f"अनुमानित PM2.5 खुराक में {abs(dose_saved_pct):.1f}% की बढ़ोतरी (लेकिन बेहतर दृश्यता)"

    resolution_note_en = ""
    resolution_note_hi = ""
    if pm25_diff_pct < 5.0:
        resolution_note_en = (
            f" Across the candidate routes, forecast PM2.5 averages differ by less than 5% "
            f"({pm25_diff_pct:.1f}%), so the ranking mainly reflects departure time, "
            f"free-flow route duration ({best_dur:.0f} min), and travel mode."
        )
        resolution_note_hi = (
            f" वैकल्पिक मार्गों के बीच अनुमानित PM2.5 औसत में 5% से कम ({pm25_diff_pct:.1f}%) "
            f"का अंतर है, इसलिए यह रैंकिंग मुख्य रूप से प्रस्थान समय, अनुमानित यात्रा अवधि "
            f"({best_dur:.0f} मिनट) और यात्रा मोड पर आधारित है।"
        )

    en = (
        f"Based on the available forecast, taking Route {best_route['id']} ({best_route['summary']}, "
        f"{best_route['distance_km']:.1f} km, ~{best_dur:.0f} min free-flow) at {best_label} "
        f"instead of Route {usual_route['id']} (~{usual_dur:.0f} min) at your usual {usual_label} "
        f"gives {saving_en} ({usual_hour_entry['dose']:.1f} vs {best_hour_entry['dose']:.1f}). "
        f"Average route PM2.5 shifts from {usual_hour_entry['avg_pm2_5']:.1f} µg/m³ to "
        f"{best_hour_entry['avg_pm2_5']:.1f} µg/m³.{resolution_note_en} "
        f"This is a relative model estimate, not medical advice."
    )

    mode_hi = MODE_LABELS_HI.get(mode, mode)
    hi = (
        f"उपलब्ध पूर्वानुमान के आधार पर, सामान्य समय {usual_label} पर मार्ग {usual_route['id']} "
        f"(~{usual_dur:.0f} मिनट) के बजाय {best_label} पर {mode_hi} से मार्ग {best_route['id']} "
        f"({best_route['distance_km']:.1f} किमी, ~{best_dur:.0f} मिनट फ्री-फ्लो) चुनने पर "
        f"{saving_hi} मिलती है ({usual_hour_entry['dose']:.1f} बनाम {best_hour_entry['dose']:.1f})। "
        f"मार्ग का औसत PM2.5 {usual_hour_entry['avg_pm2_5']:.1f} µg/m³ से बदलकर "
        f"{best_hour_entry['avg_pm2_5']:.1f} µg/m³ रहने का अनुमान है।{resolution_note_hi} "
        f"यह एक सापेक्ष मॉडल अनुमान है, चिकित्सीय सलाह नहीं।"
    )
    return en, hi


def score_routes_and_hours(
    routes_data: list[dict[str, Any]],
    point_forecasts_by_route: list[list[dict[datetime, dict[str, Any]]]],
    usual_dt: datetime,
    window_hours: int,
    mode: str,
    sensitivity: str,
) -> dict[str, Any]:
    """Score every (route x departure_hour) combination and select the lowest-score pair."""
    if not routes_data:
        raise ValueError("At least one route is required.")

    candidate_timestamps = build_candidate_timestamps(usual_dt, window_hours)
    all_entries: list[tuple[int, int, datetime, dict[str, Any]]] = []
    routes_out: list[dict[str, Any]] = []

    for r_idx, route in enumerate(routes_data):
        hourly_list: list[dict[str, Any]] = []
        for h_idx, dep_ts in enumerate(candidate_timestamps):
            metrics = calculate_route_hour_metrics(
                sample_points=route["sample_points"],
                point_forecasts=point_forecasts_by_route[r_idx],
                departure_ts=dep_ts,
                duration_seconds=route["duration_s"],
                mode=mode,
                sensitivity=sensitivity,
            )
            hourly_list.append(metrics)
            all_entries.append((r_idx, h_idx, dep_ts, metrics))

        routes_out.append(
            {
                "id": route["id"],
                "distance_km": round(route["distance_m"] / 1000.0, 2),
                "duration_min": round(route["duration_s"] / 60.0, 1),
                "geometry": route["geometry"],
                "summary": route["summary"],
                "hourly": hourly_list,
            }
        )

    max_dose = max(entry[3]["dose"] for entry in all_entries)
    for _, _, _, metrics in all_entries:
        norm_dose = (metrics["dose"] / max_dose) * 100.0 if max_dose > 0.0 else 0.0
        metrics["normalised_dose"] = norm_dose
        metrics["score"] = 0.65 * norm_dose + 0.35 * metrics["visibility_risk"]

    # Lowest score wins; ties break chronologically by departure_ts, then route index.
    best_r_idx, best_h_idx, _, best_metrics = min(
        all_entries, key=lambda item: (item[3]["score"], item[2], item[0])
    )

    usual_ist = usual_dt.astimezone(IST)
    usual_h_idx = candidate_timestamps.index(usual_ist)
    usual_route = routes_out[0]
    usual_metrics = usual_route["hourly"][usual_h_idx]

    fastest_route = min(routes_out, key=lambda r: r["duration_min"])
    best_route = routes_out[best_r_idx]

    for r_idx, r_out in enumerate(routes_out):
        for h_idx, h_item in enumerate(r_out["hourly"]):
            h_item["is_best"] = r_idx == best_r_idx and h_idx == best_h_idx
            h_item["is_usual"] = r_idx == 0 and h_idx == usual_h_idx

    dose_saved_pct = calculate_dose_saved_pct(usual_metrics["dose"], best_metrics["dose"])

    # Check route-average PM2.5 spread at the best hour
    best_hour_pm25s = [r["hourly"][best_h_idx]["avg_pm2_5"] for r in routes_out]
    max_pm25 = max(best_hour_pm25s)
    min_pm25 = min(best_hour_pm25s)
    pm25_diff_pct = ((max_pm25 - min_pm25) / max_pm25 * 100.0) if max_pm25 > 0 else 0.0

    explanation_en, explanation_hi = generate_route_explanations(
        best_route=best_route,
        best_hour_entry=best_metrics,
        usual_route=usual_route,
        usual_hour_entry=usual_metrics,
        dose_saved_pct=dose_saved_pct,
        mode=mode,
        pm25_diff_pct=pm25_diff_pct,
    )

    return {
        "routes": routes_out,
        "best": {
            "route_id": best_route["id"],
            "departure_hour": best_metrics["hour"],
            "departure_timestamp": best_metrics["timestamp"],
            "dose": best_metrics["dose"],
            "dose_saved_pct": dose_saved_pct,
            "score": best_metrics["score"],
        },
        "usual": {
            "route_id": usual_route["id"],
            "departure_hour": usual_metrics["hour"],
            "departure_timestamp": usual_metrics["timestamp"],
            "dose": usual_metrics["dose"],
            "avg_pm2_5": usual_metrics["avg_pm2_5"],
            "duration_min": usual_route["duration_min"],
        },
        "fastest_route_id": fastest_route["id"],
        "pm25_route_diff_pct": round(pm25_diff_pct, 2),
        "explanation_en": explanation_en,
        "explanation_hi": explanation_hi,
    }


async def fetch_osrm_routes(
    origin_lat: float,
    origin_lon: float,
    dest_lat: float,
    dest_lon: float,
    mode: str,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Fetch up to 3 alternative road routes from OSRM with fair-use in-memory caching."""
    if mode not in OSRM_PROFILE_BY_MODE:
        raise ValueError(f"Unsupported mode for road routing: {mode}")

    profile = OSRM_PROFILE_BY_MODE[mode]
    now_ist = datetime.now(IST) if now is None else now.astimezone(IST)
    cache_key = (
        profile,
        round(origin_lat, 4),
        round(origin_lon, 4),
        round(dest_lat, 4),
        round(dest_lon, 4),
    )

    cached = _ROUTE_CACHE.get(cache_key)
    if cached is not None and now_ist < cached["expires_at"]:
        return cached["routes"]

    url = f"{OSRM_BASE_URL}/{profile}/{origin_lon},{origin_lat};{dest_lon},{dest_lat}"
    params = {
        "alternatives": "3",
        "overview": "full",
        "geometries": "geojson",
        "steps": "true",
    }

    async with httpx.AsyncClient(timeout=EXTERNAL_TIMEOUT) as client:
        resp = await client.get(url, params=params, headers={"User-Agent": GEOCODE_USER_AGENT})

    if resp.status_code != 200:
        if cached is not None:
            return cached["routes"]
        raise RuntimeError(f"OSRM routing API returned HTTP {resp.status_code}.")

    payload = resp.json()
    if payload.get("code") != "Ok" or not payload.get("routes"):
        if cached is not None:
            return cached["routes"]
        raise RuntimeError("OSRM could not find a valid route between origin and destination.")

    parsed_routes: list[dict[str, Any]] = []
    for idx, raw_route in enumerate(payload["routes"][:3], start=1):
        geometry = raw_route.get("geometry")
        coords = geometry.get("coordinates") if isinstance(geometry, dict) else None
        if not coords or len(coords) < 2:
            continue
        parsed_routes.append(
            {
                "id": idx,
                "distance_m": float(raw_route["distance"]),
                "duration_s": float(raw_route["duration"]),
                "geometry": geometry,
                "summary": extract_route_summary(raw_route),
                "sample_points": sample_route_points(coords, num_points=6),
            }
        )

    if not parsed_routes:
        raise RuntimeError("OSRM returned routes without usable geometry.")

    _ROUTE_CACHE[cache_key] = {
        "expires_at": now_ist + ROUTE_CACHE_TTL,
        "routes": parsed_routes,
    }
    return parsed_routes


async def geocode_place(query: str, now: datetime | None = None) -> list[dict[str, Any]]:
    """Geocode a place name using Nominatim (OpenStreetMap) with caching."""
    normalized = " ".join(query.strip().lower().split())
    if len(normalized) < 2:
        raise ValueError("Place query must be at least 2 characters.")

    now_ist = datetime.now(IST) if now is None else now.astimezone(IST)
    cached = _GEOCODE_CACHE.get(normalized)
    if cached is not None and now_ist < cached["expires_at"]:
        return cached["results"]

    params = {
        "q": query.strip(),
        "format": "json",
        "limit": 5,
        "countrycodes": "in",
    }
    async with httpx.AsyncClient(timeout=EXTERNAL_TIMEOUT) as client:
        resp = await client.get(
            NOMINATIM_SEARCH_URL,
            params=params,
            headers={"User-Agent": GEOCODE_USER_AGENT},
        )

    if resp.status_code != 200:
        if cached is not None:
            return cached["results"]
        raise RuntimeError(f"Geocoding API returned HTTP {resp.status_code}.")

    raw_items = resp.json()
    results = [
        {
            "name": item.get("display_name", query.strip()),
            "latitude": float(item["lat"]),
            "longitude": float(item["lon"]),
        }
        for item in raw_items
        if "lat" in item and "lon" in item
    ]

    _GEOCODE_CACHE[normalized] = {
        "expires_at": now_ist + GEOCODE_CACHE_TTL,
        "results": results,
    }
    return results


async def gather_route_forecasts(
    routes: list[dict[str, Any]],
    fetch_point_fn: Callable[[float, float], Coroutine[Any, Any, tuple[dict[datetime, dict[str, Any]], str, str]]],
) -> tuple[list[list[dict[datetime, dict[str, Any]]]], str]:
    """Fetch forecasts for all sampled route points, deduplicating nearby grid cells."""
    # Round to 2 decimal places (~1.1 km) for deduplicating Open-Meteo lookups
    unique_coords: dict[tuple[float, float], tuple[float, float]] = {}
    for route in routes:
        for lat, lon in route["sample_points"]:
            key = (round(lat, 2), round(lon, 2))
            if key not in unique_coords:
                unique_coords[key] = (lat, lon)

    coord_forecasts: dict[tuple[float, float], dict[datetime, dict[str, Any]]] = {}
    overall_cache_status = "fresh"

    for key, (lat, lon) in unique_coords.items():
        forecast_map, _, status = await fetch_point_fn(lat, lon)
        coord_forecasts[key] = forecast_map
        if status == "stale":
            overall_cache_status = "stale"
        elif status == "cached" and overall_cache_status == "fresh":
            overall_cache_status = "cached"

    point_forecasts_by_route: list[list[dict[datetime, dict[str, Any]]]] = []
    for route in routes:
        route_forecasts = [
            coord_forecasts[(round(lat, 2), round(lon, 2))]
            for lat, lon in route["sample_points"]
        ]
        point_forecasts_by_route.append(route_forecasts)

    return point_forecasts_by_route, overall_cache_status
