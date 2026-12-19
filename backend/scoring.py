"""Pure-Python scoring engine and explanation generator for Saans.

This module is intentionally independent of FastAPI and HTTP transport
so that all mathematical calculations, time-window resolution, and
explanations can be unit-tested in isolation.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

MODE_FACTORS: dict[str, float] = {
    "walk": 1.6,
    "bike": 1.4,
    "auto": 1.0,
    "bus": 1.0,
    "metro": 0.6,
    "car": 0.5,
}

SENSITIVITY_FACTORS: dict[str, float] = {
    "none": 1.0,
    "child": 1.3,
    "elderly": 1.4,
    "asthma": 1.6,
}

MODE_VISIBILITY_MULTIPLIERS: dict[str, float] = {
    "walk": 0.6,
    "bike": 1.0,
    "auto": 0.5,
    "bus": 0.3,
    "metro": 0.05,
    "car": 0.7,
}

MODE_LABELS_HI: dict[str, str] = {
    "walk": "पैदल चलने",
    "bike": "बाइक",
    "auto": "ऑटो",
    "bus": "बस",
    "metro": "मेट्रो",
    "car": "कार",
}

REQUIRED_FORECAST_FIELDS = (
    "pm2_5",
    "us_aqi",
    "temperature_2m",
    "relative_humidity_2m",
    "visibility_m",
)


class ForecastCoverageError(ValueError):
    """Raised when forecast timestamps or required fields are missing."""


def _is_valid_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def format_hour_12h(hour: int) -> str:
    """Format an integer hour (0-23) in 12-hour clock notation."""
    if hour == 0:
        return "12 AM"
    if hour < 12:
        return f"{hour} AM"
    if hour == 12:
        return "12 PM"
    return f"{hour - 12} PM"


def resolve_usual_departure(usual_hour: int, now: datetime | None = None) -> datetime:
    """Resolve usual_hour (0-23) to its next upcoming occurrence in Asia/Kolkata."""
    if not 0 <= usual_hour <= 23:
        raise ValueError("usual_hour must be between 0 and 23.")

    if now is None:
        now_ist = datetime.now(IST)
    elif now.tzinfo is None:
        now_ist = now.replace(tzinfo=IST)
    else:
        now_ist = now.astimezone(IST)

    candidate = now_ist.replace(hour=usual_hour, minute=0, second=0, microsecond=0)
    if candidate <= now_ist:
        candidate = candidate + timedelta(days=1)
    return candidate


def build_candidate_timestamps(usual_dt: datetime, window_hours: int) -> list[datetime]:
    """Build chronological candidate timestamps for usual_dt +/- window_hours."""
    if window_hours < 0 or window_hours > 12:
        raise ValueError("window_hours must be between 0 and 12.")

    usual_ist = usual_dt.replace(tzinfo=IST) if usual_dt.tzinfo is None else usual_dt.astimezone(IST)
    return [usual_ist + timedelta(hours=offset) for offset in range(-window_hours, window_hours + 1)]


def calculate_dose(
    pm2_5: float,
    duration_minutes: float,
    mode: str,
    sensitivity: str,
) -> float:
    """Calculate relative estimated inhaled PM2.5 dose."""
    if duration_minutes <= 0:
        raise ValueError("duration_minutes must be greater than zero.")
    if mode not in MODE_FACTORS:
        raise ValueError(f"Unsupported mode: {mode}")
    if sensitivity not in SENSITIVITY_FACTORS:
        raise ValueError(f"Unsupported sensitivity: {sensitivity}")

    duration_hours = duration_minutes / 60.0
    return pm2_5 * duration_hours * MODE_FACTORS[mode] * SENSITIVITY_FACTORS[sensitivity]


def calculate_visibility_risk(visibility_m: float, mode: str) -> float:
    """Calculate heuristic fog-exposure visibility risk (0-100 scaled by mode)."""
    if mode not in MODE_VISIBILITY_MULTIPLIERS:
        raise ValueError(f"Unsupported mode: {mode}")

    base_risk = ((2000.0 - visibility_m) / 1900.0) * 100.0
    clamped_base = max(0.0, min(100.0, base_risk))
    return clamped_base * MODE_VISIBILITY_MULTIPLIERS[mode]


def calculate_dose_saved_pct(usual_dose: float, best_dose: float) -> float:
    """Calculate percentage difference in estimated PM2.5 dose."""
    if usual_dose == 0.0:
        return 0.0
    return ((usual_dose - best_dose) / usual_dose) * 100.0


def generate_explanations(
    usual_hour: int,
    best_hour: int,
    usual_pm2_5: float,
    best_pm2_5: float,
    usual_visibility_m: float,
    best_visibility_m: float,
    usual_visibility_risk: float,
    best_visibility_risk: float,
    dose_saved_pct: float,
    mode: str,
) -> tuple[str, str]:
    """Generate dynamic English and Hindi explanations from calculated values."""
    usual_label = format_hour_12h(usual_hour)
    best_label = format_hour_12h(best_hour)
    usual_vis_km = usual_visibility_m / 1000.0
    best_vis_km = best_visibility_m / 1000.0

    if best_hour == usual_hour:
        reason_en = (
            f"Your usual {usual_label} departure already has the lowest combined score "
            f"in your flexibility window, with forecast PM2.5 of {usual_pm2_5:.1f} µg/m³ "
            f"and visibility of {usual_vis_km:.1f} km ({usual_visibility_m:.0f} m)."
        )
        reason_hi = (
            f"आपका सामान्य प्रस्थान समय {usual_label} इस विंडो में पहले से ही सबसे बेहतर संयुक्त स्कोर पर है, "
            f"जहाँ अनुमानित PM2.5 {usual_pm2_5:.1f} µg/m³ और दृश्यता {usual_vis_km:.1f} किमी "
            f"({usual_visibility_m:.0f} मीटर) है।"
        )
    else:
        factors_en: list[str] = []
        factors_hi: list[str] = []
        if best_pm2_5 < usual_pm2_5:
            factors_en.append("lower forecast PM2.5 exposure")
            factors_hi.append("कम अनुमानित PM2.5 संपर्क")
        if best_visibility_risk < usual_visibility_risk:
            factors_en.append("lower fog visibility risk")
            factors_hi.append("कम कोहरे का दृश्यता जोखिम")
        if not factors_en:
            factors_en.append("a better combined exposure-and-visibility balance")
            factors_hi.append("प्रदूषण और दृश्यता का बेहतर संतुलन")

        driver_en = " and ".join(factors_en)
        driver_hi = " और ".join(factors_hi)

        if dose_saved_pct >= 0:
            dose_phrase_en = f"an estimated {dose_saved_pct:.1f}% lower PM2.5 exposure dose"
            dose_phrase_hi = f"अनुमानित PM2.5 खुराक में लगभग {dose_saved_pct:.1f}% की कमी"
        else:
            dose_phrase_en = (
                f"a {abs(dose_saved_pct):.1f}% higher estimated PM2.5 dose, "
                f"offset by better visibility conditions"
            )
            dose_phrase_hi = (
                f"अनुमानित PM2.5 खुराक में {abs(dose_saved_pct):.1f}% की बढ़ोतरी, "
                f"लेकिन बेहतर दृश्यता के कारण कुल स्कोर बेहतर"
            )

        reason_en = (
            f"Based on the available forecast, departing at {best_label} instead of your usual "
            f"{usual_label} gives {dose_phrase_en}. "
            f"Forecast PM2.5 changes from {usual_pm2_5:.1f} µg/m³ at {usual_label} to "
            f"{best_pm2_5:.1f} µg/m³ at {best_label}, and visibility shifts from "
            f"{usual_vis_km:.1f} km ({usual_visibility_m:.0f} m) to "
            f"{best_vis_km:.1f} km ({best_visibility_m:.0f} m). "
            f"{best_label} scored better due to {driver_en}."
        )

        mode_hi = MODE_LABELS_HI.get(mode, mode)
        reason_hi = (
            f"उपलब्ध पूर्वानुमान के आधार पर, सामान्य समय {usual_label} के बजाय {best_label} पर "
            f"{mode_hi} से निकलने पर {dose_phrase_hi} मिल सकती है। "
            f"अनुमानित PM2.5 {usual_label} पर {usual_pm2_5:.1f} µg/m³ से बदलकर {best_label} पर "
            f"{best_pm2_5:.1f} µg/m³ है, और दृश्यता {usual_vis_km:.1f} किमी ({usual_visibility_m:.0f} मीटर) से "
            f"{best_vis_km:.1f} किमी ({best_visibility_m:.0f} मीटर) रहने का अनुमान है। "
            f"{driver_hi} के कारण {best_label} को बेहतर स्कोर मिला।"
        )

    disclaimer_en = " This is a relative estimate from forecast model data, not medical advice."
    disclaimer_hi = " यह पूर्वानुमान मॉडल पर आधारित एक सापेक्ष अनुमान है, चिकित्सीय सलाह नहीं।"
    return reason_en + disclaimer_en, reason_hi + disclaimer_hi


def score_candidates(
    forecast_by_ts: dict[datetime, dict[str, Any]],
    usual_dt: datetime,
    window_hours: int,
    duration_minutes: float,
    mode: str,
    sensitivity: str,
) -> dict[str, Any]:
    """Score all candidate departure hours and select the lowest-score hour."""
    candidate_timestamps = build_candidate_timestamps(usual_dt, window_hours)
    if not candidate_timestamps:
        raise ForecastCoverageError("No candidate departure hours were generated.")

    usual_ist = usual_dt.astimezone(IST)
    if usual_ist not in forecast_by_ts:
        raise ForecastCoverageError(
            f"Forecast data is unavailable for the usual departure time ({usual_ist.isoformat()})."
        )

    missing_timestamps = [ts for ts in candidate_timestamps if ts not in forecast_by_ts]
    if missing_timestamps:
        raise ForecastCoverageError(
            "Insufficient forecast coverage for the requested flexibility window "
            f"(missing {len(missing_timestamps)} of {len(candidate_timestamps)} candidate hours)."
        )

    candidates: list[dict[str, Any]] = []
    for ts in candidate_timestamps:
        entry = forecast_by_ts[ts]
        for field in REQUIRED_FORECAST_FIELDS:
            if field not in entry or not _is_valid_number(entry[field]):
                raise ForecastCoverageError(
                    f"Forecast entry at {ts.isoformat()} has missing or invalid '{field}'."
                )

        pm2_5 = float(entry["pm2_5"])
        us_aqi = float(entry["us_aqi"])
        temperature_2m = float(entry["temperature_2m"])
        relative_humidity_2m = float(entry["relative_humidity_2m"])
        visibility_m = float(entry["visibility_m"])

        dose = calculate_dose(pm2_5, duration_minutes, mode, sensitivity)
        visibility_risk = calculate_visibility_risk(visibility_m, mode)

        candidates.append(
            {
                "hour": ts.hour,
                "timestamp_dt": ts,
                "timestamp": ts.isoformat(),
                "pm2_5": pm2_5,
                "us_aqi": us_aqi,
                "temperature_2m": temperature_2m,
                "relative_humidity_2m": relative_humidity_2m,
                "visibility_m": visibility_m,
                "dose": dose,
                "visibility_risk": visibility_risk,
                "is_usual": ts == usual_ist,
            }
        )

    max_dose = max(item["dose"] for item in candidates)
    for item in candidates:
        normalised_dose = (item["dose"] / max_dose) * 100.0 if max_dose > 0.0 else 0.0
        item["normalised_dose"] = normalised_dose
        item["score"] = 0.65 * normalised_dose + 0.35 * item["visibility_risk"]

    # Deterministic tie-breaking: lowest score, then earliest timestamp chronologically.
    best_item = min(candidates, key=lambda item: (item["score"], item["timestamp_dt"]))
    best_timestamp_dt = best_item["timestamp_dt"]
    usual_item = next(item for item in candidates if item["is_usual"])

    for item in candidates:
        item["is_best"] = item["timestamp_dt"] == best_timestamp_dt
        del item["timestamp_dt"]

    dose_saved_pct = calculate_dose_saved_pct(usual_item["dose"], best_item["dose"])

    explanation_en, explanation_hi = generate_explanations(
        usual_hour=usual_item["hour"],
        best_hour=best_item["hour"],
        usual_pm2_5=usual_item["pm2_5"],
        best_pm2_5=best_item["pm2_5"],
        usual_visibility_m=usual_item["visibility_m"],
        best_visibility_m=best_item["visibility_m"],
        usual_visibility_risk=usual_item["visibility_risk"],
        best_visibility_risk=best_item["visibility_risk"],
        dose_saved_pct=dose_saved_pct,
        mode=mode,
    )

    return {
        "best_hour": best_item["hour"],
        "best_timestamp": best_item["timestamp"],
        "dose_saved_pct": dose_saved_pct,
        "usual_hour": usual_item["hour"],
        "usual_dose": usual_item["dose"],
        "best_dose": best_item["dose"],
        "usual_pm2_5": usual_item["pm2_5"],
        "best_pm2_5": best_item["pm2_5"],
        "usual_visibility_m": usual_item["visibility_m"],
        "best_visibility_m": best_item["visibility_m"],
        "explanation_en": explanation_en,
        "explanation_hi": explanation_hi,
        "hourly": candidates,
    }
