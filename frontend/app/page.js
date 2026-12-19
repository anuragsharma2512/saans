"use client";

import { useState } from "react";
import LocationAutocomplete from "./LocationAutocomplete";
import RouteOptimizer from "./RouteOptimizer";

// --- Model / Configuration Constants ---
const DEFAULT_LOCATION = {
  query: "Delhi",
  name: "Delhi, India",
  latitude: 28.61,
  longitude: 77.2,
};

const TRAVEL_MODES = [
  { value: "walk", label: "Walk" },
  { value: "bike", label: "Bike" },
  { value: "auto", label: "Auto" },
  { value: "bus", label: "Bus" },
  { value: "metro", label: "Metro" },
  { value: "car", label: "Car" },
];

const SENSITIVITIES = [
  { value: "none", label: "None" },
  { value: "child", label: "Child" },
  { value: "elderly", label: "Elderly" },
  { value: "asthma", label: "Asthma" },
];

const WINDOW_OPTIONS = Array.from({ length: 12 }, (_, idx) => idx + 1);
const HOUR_OPTIONS = Array.from({ length: 24 }, (_, idx) => idx);

function formatHour12(hour) {
  if (hour === 0) return "12 AM";
  if (hour < 12) return `${hour} AM`;
  if (hour === 12) return "12 PM";
  return `${hour - 12} PM`;
}

function formatVisibility(meters) {
  return `${(meters / 1000).toFixed(1)} km (${Math.round(meters)} m)`;
}

function getApiBaseUrl() {
  const configured = process.env.NEXT_PUBLIC_API_URL;
  if (configured && configured.trim().length > 0) {
    return configured.trim().replace(/\/+$/, "");
  }
  return "http://localhost:8000";
}

// --- Controller / API Service ---
async function geocodeCustomLocation(query) {
  const baseUrl = getApiBaseUrl();
  let response;
  try {
    response = await fetch(`${baseUrl}/geocode?q=${encodeURIComponent(query)}`);
  } catch {
    throw new Error(
      "Could not reach the backend. Check whether the backend server is running."
    );
  }
  if (!response.ok) {
    throw new Error("Could not look up that location. Please try another name.");
  }
  const data = await response.json();
  if (!data.results || data.results.length === 0) {
    throw new Error(`No location match found for "${query}".`);
  }
  return data.results[0];
}

async function fetchRecommendation(payload) {
  const baseUrl = getApiBaseUrl();
  let response;

  try {
    response = await fetch(`${baseUrl}/recommend`, {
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
      "Forecast data is temporarily unavailable. Please wait a few minutes and click once."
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
      : data?.detail || "Please check your input values.";
    throw new Error(`Validation error: ${detail}`);
  }

  if (!response.ok) {
    throw new Error(
      data?.detail || `Unexpected server error (HTTP ${response.status}).`
    );
  }

  return data;
}

// --- View ---
export default function HomePage() {
  const [activeTab, setActiveTab] = useState("departure");

  // Default demo values: Delhi, 8 AM, 45 minutes, Bike, Asthma, +/- 6 hours
  const [locationQuery, setLocationQuery] = useState(DEFAULT_LOCATION.query);
  const [resolvedLocation, setResolvedLocation] = useState(DEFAULT_LOCATION);
  const [usualHour, setUsualHour] = useState(8);
  const [durationMinutes, setDurationMinutes] = useState(45);
  const [mode, setMode] = useState("bike");
  const [sensitivity, setSensitivity] = useState("asthma");
  const [windowHours, setWindowHours] = useState(6);

  const [loading, setLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState("");
  const [result, setResult] = useState(null);

  async function handleFindLocation() {
    if (loading || !locationQuery.trim()) return;
    setErrorMsg("");
    try {
      const match = await geocodeCustomLocation(locationQuery);
      setResolvedLocation({ ...match, query: locationQuery.trim() });
    } catch (err) {
      setErrorMsg(err?.message || "Could not find location.");
    }
  }

  async function handleSubmit(event) {
    event.preventDefault();
    if (loading) return;

    setLoading(true);
    setErrorMsg("");

    try {
      const trimmed = locationQuery.trim();
      if (!trimmed) {
        throw new Error("Please enter a location name.");
      }

      let targetLocation = resolvedLocation;
      if (!resolvedLocation || resolvedLocation.query !== trimmed) {
        const match = await geocodeCustomLocation(trimmed);
        targetLocation = { ...match, query: trimmed };
        setResolvedLocation(targetLocation);
      }

      const data = await fetchRecommendation({
        latitude: targetLocation.latitude,
        longitude: targetLocation.longitude,
        usual_hour: Number(usualHour),
        duration_minutes: Number(durationMinutes),
        mode,
        sensitivity,
        window_hours: Number(windowHours),
      });
      setResult(data);
    } catch (err) {
      setErrorMsg(err?.message || "An unexpected error occurred.");
    } finally {
      setLoading(false);
    }
  }

  const maxPm25 = result?.hourly?.length
    ? Math.max(...result.hourly.map((h) => h.pm2_5), 1)
    : 1;

  return (
    <main className="container">
      <header className="header">
        <span className="header-badge">Winter Hacks 2026</span>
        <h1>Saans — Winter Smog &amp; Fog Departure Optimizer</h1>
        <p>
          Compare hourly PM2.5 exposure dose and fog visibility risk across your
          flexibility window to choose a relatively better commute departure time.
        </p>
      </header>

      <section className="honesty-banner" aria-label="Model disclosures">
        <span>Open-Meteo forecast (model data) — not a station reading.</span>
        <span>Dose is a relative estimate, not a medical measurement.</span>
        <span>Saans provides informational estimates, not medical advice.</span>
      </section>

      <nav className="mode-tabs" aria-label="Optimizer mode">
        <button
          type="button"
          className={`tab-btn ${activeTab === "departure" ? "is-active" : ""}`}
          onClick={() => setActiveTab("departure")}
        >
          Departure Time Optimizer
        </button>
        <button
          type="button"
          className={`tab-btn ${activeTab === "route" ? "is-active" : ""}`}
          onClick={() => setActiveTab("route")}
        >
          Route + Departure Optimizer
        </button>
      </nav>

      {activeTab === "route" ? (
        <RouteOptimizer />
      ) : (
        <>

      <section className="card">
        <h2 className="card-title">Commute Details</h2>
        <form onSubmit={handleSubmit}>
          <div className="form-grid">
            <LocationAutocomplete
              id="locationInput"
              label="Location"
              placeholder="Type a city, area, or landmark (e.g. Delhi, Bistupur)"
              value={locationQuery}
              resolved={resolvedLocation}
              onChangeQuery={(text) => setLocationQuery(text)}
              onSelect={(place) => {
                setLocationQuery(place.name);
                setResolvedLocation({ ...place, query: place.name });
              }}
            />

            <div className="field">
              <label htmlFor="usualHour">Usual departure hour</label>
              <select
                id="usualHour"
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
              <label htmlFor="duration">Commute duration (minutes)</label>
              <input
                id="duration"
                type="number"
                min={1}
                max={720}
                value={durationMinutes}
                onChange={(e) => setDurationMinutes(e.target.value)}
                required
              />
            </div>

            <div className="field">
              <label htmlFor="mode">Travel mode</label>
              <select
                id="mode"
                value={mode}
                onChange={(e) => setMode(e.target.value)}
              >
                {TRAVEL_MODES.map((item) => (
                  <option key={item.value} value={item.value}>
                    {item.label}
                  </option>
                ))}
              </select>
            </div>

            <div className="field">
              <label htmlFor="sensitivity">Sensitivity</label>
              <select
                id="sensitivity"
                value={sensitivity}
                onChange={(e) => setSensitivity(e.target.value)}
              >
                {SENSITIVITIES.map((item) => (
                  <option key={item.value} value={item.value}>
                    {item.label}
                  </option>
                ))}
              </select>
            </div>

            <div className="field">
              <label htmlFor="windowHours">Flexibility window (± hours)</label>
              <select
                id="windowHours"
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
          </div>

          <div className="form-actions">
            <button type="submit" className="btn-primary" disabled={loading}>
              {loading ? "Calculating..." : "Find my best hour"}
            </button>
            {loading && (
              <span className="loading-note" role="status">
                Fetching live Open-Meteo air-quality &amp; weather forecasts...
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

      {result && (
        <>
          <section className="card">
            <h2 className="card-title">Recommendation Summary</h2>
            <div className="rec-grid">
              <div className="metric-box highlight">
                <div className="metric-label">Best departure</div>
                <div className="metric-value">{formatHour12(result.best_hour)}</div>
                <div className="metric-sub">
                  Usual: {formatHour12(result.usual_hour)}
                </div>
              </div>

              <div className="metric-box highlight">
                <div className="metric-label">Estimated dose saved</div>
                <div className="metric-value">
                  {result.dose_saved_pct.toFixed(1)}%
                </div>
                <div className="metric-sub">
                  {result.usual_dose.toFixed(1)} → {result.best_dose.toFixed(1)}
                </div>
              </div>

              <div className="metric-box">
                <div className="metric-label">PM2.5 comparison</div>
                <div className="metric-value">
                  {result.best_pm2_5.toFixed(1)} µg/m³
                </div>
                <div className="metric-sub">
                  Usual: {result.usual_pm2_5.toFixed(1)} µg/m³
                </div>
              </div>

              <div className="metric-box">
                <div className="metric-label">Visibility comparison</div>
                <div className="metric-value">
                  {(result.best_visibility_m / 1000).toFixed(1)} km
                </div>
                <div className="metric-sub">
                  Usual: {formatVisibility(result.usual_visibility_m)}
                </div>
              </div>
            </div>

            <div className="meta-row">
              <span>Forecast date: {result.forecast_date}</span>
              <span>Timezone: {result.timezone}</span>
              <span>Cache status: {result.cache_status}</span>
            </div>
          </section>

          <section className="card">
            <h2 className="card-title">Why this hour? (English &amp; Hindi)</h2>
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
            <h2 className="card-title">Hourly PM2.5 Forecast (µg/m³)</h2>
            <div className="legend">
              <span className="legend-item">
                <span className="legend-swatch swatch-best" /> Recommended hour
              </span>
              <span className="legend-item">
                <span className="legend-swatch swatch-usual" /> Usual hour
              </span>
              <span className="legend-item">
                <span className="legend-swatch swatch-normal" /> Other candidate hours
              </span>
            </div>

            <div className="chart-scroll">
              <div className="chart-bars">
                {result.hourly.map((item) => {
                  const heightPct = Math.max(
                    4,
                    Math.round((item.pm2_5 / maxPm25) * 100)
                  );
                  const barClasses = [
                    "bar-fill",
                    item.is_best ? "is-best" : "",
                    item.is_usual ? "is-usual" : "",
                  ]
                    .filter(Boolean)
                    .join(" ");

                  return (
                    <div key={item.timestamp} className="bar-col">
                      <span className="bar-val">{item.pm2_5.toFixed(0)}</span>
                      <div className="bar-track">
                        <div
                          className={barClasses}
                          style={{ height: `${heightPct}%` }}
                          title={`${formatHour12(item.hour)}: ${item.pm2_5.toFixed(
                            1
                          )} µg/m³`}
                        />
                      </div>
                      <span className="bar-label">{formatHour12(item.hour)}</span>
                    </div>
                  );
                })}
              </div>
            </div>
          </section>

          <section className="card">
            <h2 className="card-title">Hourly Score Comparison</h2>
            <div className="table-wrap">
              <table className="score-table">
                <thead>
                  <tr>
                    <th>Time</th>
                    <th>PM2.5 (µg/m³)</th>
                    <th>Visibility</th>
                    <th>Est. Dose</th>
                    <th>Vis. Risk</th>
                    <th>Combined Score</th>
                    <th>Status</th>
                  </tr>
                </thead>
                <tbody>
                  {result.hourly.map((item) => {
                    const rowClass = item.is_best
                      ? "row-best"
                      : item.is_usual
                      ? "row-usual"
                      : "";
                    return (
                      <tr key={item.timestamp} className={rowClass}>
                        <td>{formatHour12(item.hour)}</td>
                        <td>{item.pm2_5.toFixed(1)}</td>
                        <td>{formatVisibility(item.visibility_m)}</td>
                        <td>{item.dose.toFixed(1)}</td>
                        <td>{item.visibility_risk.toFixed(1)}</td>
                        <td>{item.score.toFixed(1)}</td>
                        <td>
                          {item.is_best && (
                            <span className="status-pill pill-best">Best hour</span>
                          )}
                          {item.is_usual && (
                            <span className="status-pill pill-usual">Usual hour</span>
                          )}
                          {!item.is_best && !item.is_usual && "Candidate"}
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
        </>
      )}

      <footer className="footer">
        <div>
          Air-quality and weather forecasts by Open-Meteo, using CAMS data where
          applicable.
        </div>
        <div>
          Sources:{" "}
          <a href="https://open-meteo.com/" target="_blank" rel="noreferrer">
            Open-Meteo
          </a>{" "}
          |{" "}
          <a
            href="https://ads.atmosphere.copernicus.eu/"
            target="_blank"
            rel="noreferrer"
          >
            Copernicus Atmosphere Data Store (CAMS)
          </a>
        </div>
      </footer>
    </main>
  );
}
