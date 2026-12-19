"use client";

import { useState } from "react";
import LocationAutocomplete from "./LocationAutocomplete";
import RouteMap from "./RouteMap";

const DEMO_ORIGIN = {
  name: "Mayur Vihar Phase 1, Delhi",
  latitude: 28.6089,
  longitude: 77.2943,
};

const DEMO_DESTINATION = {
  name: "Dwarka Sector 15, Delhi",
  latitude: 28.6015,
  longitude: 77.0241,
};

const ROUTE_MODES = [
  { value: "walk", label: "Walk" },
  { value: "bike", label: "Bike" },
  { value: "auto", label: "Auto" },
  { value: "bus", label: "Bus" },
  { value: "car", label: "Car" },
];

const SENSITIVITIES = [
  { value: "none", label: "None" },
  { value: "child", label: "Child" },
  { value: "elderly", label: "Elderly" },
  { value: "asthma", label: "Asthma" },
];

const HOUR_OPTIONS = Array.from({ length: 24 }, (_, idx) => idx);
const WINDOW_OPTIONS = Array.from({ length: 12 }, (_, idx) => idx + 1);

function formatHour12(hour) {
  if (hour === 0) return "12 AM";
  if (hour < 12) return `${hour} AM`;
  if (hour === 12) return "12 PM";
  return `${hour - 12} PM`;
}

function getApiBaseUrl() {
  const configured = process.env.NEXT_PUBLIC_API_URL;
  if (configured && configured.trim().length > 0) {
    return configured.trim().replace(/\/+$/, "");
  }
  return "http://localhost:8000";
}

async function geocodePlace(query) {
  const baseUrl = getApiBaseUrl();
  const resp = await fetch(`${baseUrl}/geocode?q=${encodeURIComponent(query)}`);
  if (!resp.ok) {
    throw new Error("Could not geocode place name. Try the Demo Route preset.");
  }
  const data = await resp.json();
  if (!data.results || data.results.length === 0) {
    throw new Error(`No location match found for "${query}".`);
  }
  return data.results[0];
}

async function fetchRouteRecommendation(payload) {
  const baseUrl = getApiBaseUrl();
  let response;
  try {
    response = await fetch(`${baseUrl}/route-recommend`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
  } catch {
    throw new Error(
      "Could not reach the backend. Check whether the backend server is running."
    );
  }

  if (response.status === 502) {
    throw new Error(
      "Routing or forecast data is temporarily unavailable. Please wait a few minutes and try once."
    );
  }

  let data = null;
  try {
    data = await response.json();
  } catch {
    data = null;
  }

  if (response.status === 422) {
    const detail = Array.isArray(data?.detail)
      ? data.detail.map((item) => item.msg).join("; ")
      : data?.detail || "Please check your route input values.";
    throw new Error(`Validation error: ${detail}`);
  }

  if (!response.ok) {
    throw new Error(
      data?.detail || `Unexpected server error (HTTP ${response.status}).`
    );
  }

  return data;
}

export default function RouteOptimizer() {
  const [originQuery, setOriginQuery] = useState(DEMO_ORIGIN.name);
  const [destQuery, setDestQuery] = useState(DEMO_DESTINATION.name);
  const [resolvedOrigin, setResolvedOrigin] = useState(DEMO_ORIGIN);
  const [resolvedDest, setResolvedDest] = useState(DEMO_DESTINATION);

  const [usualHour, setUsualHour] = useState(8);
  const [windowHours, setWindowHours] = useState(3);
  const [mode, setMode] = useState("bike");
  const [sensitivity, setSensitivity] = useState("asthma");

  const [loading, setLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState("");
  const [result, setResult] = useState(null);

  function loadDemoPreset() {
    setOriginQuery(DEMO_ORIGIN.name);
    setDestQuery(DEMO_DESTINATION.name);
    setResolvedOrigin(DEMO_ORIGIN);
    setResolvedDest(DEMO_DESTINATION);
    setUsualHour(8);
    setWindowHours(3);
    setMode("bike");
    setSensitivity("asthma");
    setErrorMsg("");
  }

  async function handleResolvePlace(type) {
    if (loading) return;
    setErrorMsg("");
    try {
      if (type === "origin") {
        const match = await geocodePlace(originQuery);
        setResolvedOrigin(match);
      } else {
        const match = await geocodePlace(destQuery);
        setResolvedDest(match);
      }
    } catch (err) {
      setErrorMsg(err?.message || "Geocoding failed.");
    }
  }

  async function handleSubmit(event) {
    event.preventDefault();
    if (loading) return;
    setLoading(true);
    setErrorMsg("");

    try {
      let originObj = resolvedOrigin;
      let destObj = resolvedDest;

      if (originQuery.trim() !== resolvedOrigin.name) {
        originObj = await geocodePlace(originQuery);
        setResolvedOrigin(originObj);
      }
      if (destQuery.trim() !== resolvedDest.name) {
        destObj = await geocodePlace(destQuery);
        setResolvedDest(destObj);
      }

      const data = await fetchRouteRecommendation({
        origin: originObj,
        destination: destObj,
        usual_hour: Number(usualHour),
        window_hours: Number(windowHours),
        mode,
        sensitivity,
      });
      setResult(data);
    } catch (err) {
      setErrorMsg(err?.message || "An unexpected error occurred.");
    } finally {
      setLoading(false);
    }
  }

  const bestRoute = result?.routes?.find((r) => r.id === result.best.route_id);
  const fastestRoute = result?.routes?.find(
    (r) => r.id === result.fastest_route_id
  );

  // Flatten route x hour pairs sorted chronologically then by route id
  const comparisonRows = result
    ? result.routes
        .flatMap((route) =>
          route.hourly.map((h) => ({
            routeId: route.id,
            summary: route.summary,
            durationMin: route.duration_min,
            ...h,
          }))
        )
        .sort((a, b) => a.timestamp.localeCompare(b.timestamp) || a.routeId - b.routeId)
    : [];

  return (
    <div>
      <section className="honesty-banner route-honesty" aria-label="Route model disclosures">
        <span>
          PM2.5 is a ~45 km-resolution forecast model, not road-level measurement.
          Route ranking mainly reflects duration, mode and departure time. Route
          duration is free-flow estimate, not live traffic.
        </span>
      </section>

      <section className="card">
        <div className="card-header-row">
          <h2 className="card-title">Route + Departure Details</h2>
          <button
            type="button"
            className="btn-secondary"
            onClick={loadDemoPreset}
          >
            Load Delhi Demo Route (Mayur Vihar → Dwarka Sec 15)
          </button>
        </div>

        <form onSubmit={handleSubmit}>
          <div className="form-grid">
            <LocationAutocomplete
              id="origin"
              label="Origin place"
              placeholder="Type origin (e.g. Mayur Vihar Phase 1, Delhi)"
              value={originQuery}
              resolved={resolvedOrigin}
              onChangeQuery={(text) => setOriginQuery(text)}
              onSelect={(place) => {
                setOriginQuery(place.name);
                setResolvedOrigin(place);
              }}
            />

            <LocationAutocomplete
              id="destination"
              label="Destination place"
              placeholder="Type destination (e.g. Dwarka Sector 15, Delhi)"
              value={destQuery}
              resolved={resolvedDest}
              onChangeQuery={(text) => setDestQuery(text)}
              onSelect={(place) => {
                setDestQuery(place.name);
                setResolvedDest(place);
              }}
            />

            <div className="field">
              <label htmlFor="routeUsualHour">Usual departure hour</label>
              <select
                id="routeUsualHour"
                value={usualHour}
                onChange={(e) => setUsualHour(Number(e.target.value))}
              >
                {HOUR_OPTIONS.map((hour) => (
                  <option key={hour} value={hour}>
                    {formatHour12(hour)}
                  </option>
                ))}
              </select>
            </div>

            <div className="field">
              <label htmlFor="routeWindow">Flexibility window (± hours)</label>
              <select
                id="routeWindow"
                value={windowHours}
                onChange={(e) => setWindowHours(Number(e.target.value))}
              >
                {WINDOW_OPTIONS.map((w) => (
                  <option key={w} value={w}>
                    ±{w} {w === 1 ? "hour" : "hours"}
                  </option>
                ))}
              </select>
            </div>

            <div className="field">
              <label htmlFor="routeMode">Road travel mode (Metro: future work)</label>
              <select
                id="routeMode"
                value={mode}
                onChange={(e) => setMode(e.target.value)}
              >
                {ROUTE_MODES.map((m) => (
                  <option key={m.value} value={m.value}>
                    {m.label}
                  </option>
                ))}
              </select>
            </div>

            <div className="field">
              <label htmlFor="routeSensitivity">Sensitivity</label>
              <select
                id="routeSensitivity"
                value={sensitivity}
                onChange={(e) => setSensitivity(e.target.value)}
              >
                {SENSITIVITIES.map((s) => (
                  <option key={s.value} value={s.value}>
                    {s.label}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <div className="form-actions">
            <button type="submit" className="btn-primary" disabled={loading}>
              {loading ? "Optimizing route & hour..." : "Find best route + hour"}
            </button>
            {loading && (
              <span className="loading-note" role="status">
                Fetching OSRM road alternatives and Open-Meteo point forecasts...
              </span>
            )}
          </div>
        </form>
      </section>

      {errorMsg && (
        <div className="error-box" role="alert">
          {errorMsg}
        </div>
      )}

      {result && bestRoute && (
        <>
          <section className="card">
            <h2 className="card-title">Recommended Route + Departure</h2>
            <div className="rec-grid">
              <div className="metric-box highlight">
                <div className="metric-label">Best route &amp; time</div>
                <div className="metric-value">
                  Route {result.best.route_id} ·{" "}
                  {formatHour12(result.best.departure_hour)}
                </div>
                <div className="metric-sub">{bestRoute.summary}</div>
              </div>

              <div className="metric-box highlight">
                <div className="metric-label">Estimated dose saved</div>
                <div className="metric-value">
                  {result.best.dose_saved_pct.toFixed(1)}%
                </div>
                <div className="metric-sub">
                  Usual Route {result.usual.route_id} at{" "}
                  {formatHour12(result.usual.departure_hour)}:{" "}
                  {result.usual.dose.toFixed(1)} → {result.best.dose.toFixed(1)}
                </div>
              </div>

              <div className="metric-box">
                <div className="metric-label">Distance &amp; Free-flow</div>
                <div className="metric-value">
                  {bestRoute.distance_km.toFixed(1)} km
                </div>
                <div className="metric-sub">
                  ~{bestRoute.duration_min.toFixed(0)} min (free-flow, not live traffic)
                </div>
              </div>

              <div className="metric-box">
                <div className="metric-label">Fastest route</div>
                <div className="metric-value">Route {result.fastest_route_id}</div>
                <div className="metric-sub">
                  {fastestRoute
                    ? `${fastestRoute.distance_km.toFixed(
                        1
                      )} km · ~${fastestRoute.duration_min.toFixed(0)} min`
                    : ""}
                </div>
              </div>
            </div>

            <div className="meta-row">
              <span>Forecast date: {result.forecast_date}</span>
              <span>Timezone: {result.timezone}</span>
              <span>Route PM2.5 spread: {result.pm25_route_diff_pct.toFixed(1)}%</span>
              <span>Cache status: {result.cache_status}</span>
            </div>
          </section>

          <section className="card">
            <h2 className="card-title">Route Map (OpenStreetMap + OSRM)</h2>
            <RouteMap
              routes={result.routes}
              bestRouteId={result.best.route_id}
              origin={result.origin}
              destination={result.destination}
            />
          </section>

          <section className="card">
            <h2 className="card-title">Why this route &amp; hour? (English &amp; Hindi)</h2>
            <div className="explanations-grid">
              <div className="explanation-box">
                <h3>English</h3>
                <p>{result.explanation_en}</p>
              </div>
              <div className="explanation-box">
                <h3>हिन्दी (Hindi)</h3>
                <p>{result.explanation_hi}</p>
              </div>
            </div>
          </section>

          <section className="card">
            <h2 className="card-title">Route × Departure Hour Comparison</h2>
            <div className="table-wrap">
              <table className="score-table">
                <thead>
                  <tr>
                    <th>Route</th>
                    <th>Time</th>
                    <th>Free-flow Dur.</th>
                    <th>Avg PM2.5</th>
                    <th>Est. Dose</th>
                    <th>Vis. Risk</th>
                    <th>Score</th>
                    <th>Status</th>
                  </tr>
                </thead>
                <tbody>
                  {comparisonRows.map((row) => {
                    const rowClass = row.is_best
                      ? "row-best"
                      : row.is_usual
                      ? "row-usual"
                      : "";
                    return (
                      <tr
                        key={`${row.routeId}-${row.timestamp}`}
                        className={rowClass}
                      >
                        <td>
                          Route {row.routeId} ({row.summary})
                        </td>
                        <td>{formatHour12(row.hour)}</td>
                        <td>~{row.durationMin.toFixed(0)} min</td>
                        <td>{row.avg_pm2_5.toFixed(1)} µg/m³</td>
                        <td>{row.dose.toFixed(1)}</td>
                        <td>{row.visibility_risk.toFixed(1)}</td>
                        <td>{row.score.toFixed(1)}</td>
                        <td>
                          {row.is_best && (
                            <span className="status-pill pill-best">Best</span>
                          )}
                          {row.is_usual && (
                            <span className="status-pill pill-usual">Usual</span>
                          )}
                          {!row.is_best && !row.is_usual && "Candidate"}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </section>
        </>
      )}
    </div>
  );
}
