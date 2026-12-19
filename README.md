# Saans — Winter Smog & Fog Departure Optimizer

Saans is an exposure-dose departure optimizer for winter smog and fog commutes in India. Built for **Winter Hacks 2026** (WeMakeDevs × AWS Builder Center).

---

## 1. Problem Statement

During winter, Indian cities experience severe air pollution, temperature inversions, dense smog, and low-visibility fog. Conventional AQI dashboards only show a single current number, which does not tell commuters *when* to leave or how their travel mode, commute duration, and personal sensitivity affect their total exposure.

## 2. Why Winter Smog and Fog Matter for Indian Commuters

Morning inversion layers often trap high PM2.5 concentrations and dense fog during peak commute hours (such as 7–9 AM), whereas afternoon mixing can reduce PM2.5 levels and improve visibility. Shifting a departure by even a few hours—when a commuter has flexibility—can meaningfully change estimated exposure and fog risk.

## 3. Saans Solution

Saans combines hourly **Open-Meteo Air Quality** (`pm2_5`, `us_aqi`) and **Open-Meteo Weather** (`temperature_2m`, `relative_humidity_2m`, `visibility`) forecasts across a user's flexibility window (`±1` to `±12` hours) in `Asia/Kolkata` time, scores every candidate hour, and recommends the lowest-score departure hour with dynamic **English** and **Hindi** explanations.

## 4. Core Features

- City presets for **Delhi** (`28.61, 77.20`) and **Jamshedpur** (`22.8046, 86.2029`).
- Exposure-dose + fog visibility-risk scoring across 6 travel modes and 4 sensitivity categories.
- Chronological `Asia/Kolkata` departure window supporting midnight-crossing windows.
- Concurrent Open-Meteo fetching (`asyncio.gather`) with a 30-minute per-location best-effort cache and stale fallback on HTTP 429 or upstream errors.
- Dynamic English and Hindi explanations generated from calculated values.
- Responsive CSS-only hourly PM2.5 bar chart and hourly score comparison table.

## 5. Technology Stack

- **Frontend:** Next.js (App Router, JavaScript only, plain CSS, no chart library), hosted on **AWS Amplify**.
- **Backend:** Python, FastAPI, Pydantic, httpx, Mangum, pytest, packaged with **AWS SAM** on **AWS Lambda** + **Amazon API Gateway** (`ap-south-1`).
- **Data Sources:** Open-Meteo Air Quality API & Open-Meteo Weather Forecast API (no API key required).

## 6. Architecture

```text
Browser
   |
   v
Next.js frontend on AWS Amplify
   |
   | POST /recommend
   v
Amazon API Gateway
   |
   v
AWS Lambda + FastAPI + Mangum
   |
   +---- Scoring Engine
   |
   +---- 30-minute best-effort cache
   |
   v
Open-Meteo Air Quality API + Weather API
```

## 7. Mathematical Scoring Model

### Estimated PM2.5 Dose

$$\text{dose} = \text{pm2\_5} \times \left(\frac{\text{duration\_minutes}}{60}\right) \times \text{mode\_factor} \times \text{sensitivity\_factor}$$

### Mode and Sensitivity Factors

| Travel Mode | Dose Factor | Visibility Multiplier |
|---|---:|---:|
| `walk` | 1.6 | 0.6 |
| `bike` | 1.4 | 1.0 |
| `auto` | 1.0 | 0.5 |
| `bus` | 1.0 | 0.3 |
| `metro` | 0.6 | 0.05 |
| `car` | 0.5 | 0.7 |

| Sensitivity | Factor |
|---|---:|
| `none` | 1.0 |
| `child` | 1.3 |
| `elderly` | 1.4 |
| `asthma` | 1.6 |

### Visibility-Risk Model

$$\text{base\_visibility\_risk} = \text{clamp}\left(\frac{2000 - \text{visibility\_m}}{1900} \times 100,\; 0,\; 100\right)$$

$$\text{visibility\_risk} = \text{base\_visibility\_risk} \times \text{mode\_visibility\_multiplier}$$

### Normalized Dose, Combined Score, and Dose Saved

$$\text{normalised\_dose} = \begin{cases} \frac{\text{dose}}{\max(\text{dose})} \times 100 & \text{if } \max(\text{dose}) > 0 \\ 0 & \text{otherwise} \end{cases}$$

$$\text{hour\_score} = 0.65 \times \text{normalised\_dose} + 0.35 \times \text{visibility\_risk}$$

- Lowest `hour_score` wins; ties break chronologically (earliest timestamp).
- `dose_saved_pct = ((usual_dose - best_dose) / usual_dose) * 100` (returns `0` if `usual_dose == 0`; negative values are shown honestly if the recommended hour has higher PM2.5 dose offset by visibility).

## 8. API Endpoints

- `GET /health` → `{"status": "ok"}`
- `POST /recommend` → Validates inputs, fetches/caches Open-Meteo data, and returns `best_hour`, `best_timestamp`, `dose_saved_pct`, comparisons, dynamic English/Hindi explanations, and `hourly[]` breakdown.

## 9. Repository Structure

```text
saans/
├── .gitignore
├── amplify.yml
├── README.md
├── backend/
│   ├── main.py
│   ├── scoring.py
│   ├── test_scoring.py
│   ├── requirements.txt
│   └── template.yaml
└── frontend/
    ├── package.json
    ├── next.config.js
    └── app/
        ├── globals.css
        ├── layout.js
        └── page.js
```

## 10. Local Setup (Windows PowerShell)

### Backend (Terminal 1)

```powershell
python -m venv backend\.venv
backend\.venv\Scripts\Activate.ps1
pip install -r backend\requirements.txt
pytest -v backend\test_scoring.py
Set-Location backend
uvicorn main:app --reload --port 8000
```

### Frontend (Terminal 2)

```powershell
Set-Location frontend
npm install
npm run dev
```

Open `http://localhost:3000`.

## 11. Testing

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\test_scoring.py
```

All tests mock Open-Meteo HTTP calls and do not require live internet access.

## 12. AWS Deployment

1. **Backend (`ap-south-1`, stack `saans-api`)**:
   - Remove `backend\.venv` before packaging so it is not bundled into Lambda.
   - Run `sam build` and `sam deploy --guided` inside `backend/`.
   - Copy the `ApiUrl` output (no trailing slash).
2. **Frontend (AWS Amplify)**:
   - Connect GitHub repo (`main` branch, app root `frontend`).
   - Set environment variable `NEXT_PUBLIC_API_URL` to the deployed `ApiUrl` (no trailing slash).
   - Deploy and copy the Amplify domain.
3. **Production CORS**:
   - Update `ALLOWED_ORIGINS` (in `backend/template.yaml` / `sam deploy --parameter-overrides AllowedOrigins=https://<amplify-domain>` and `CorsConfiguration` in `backend/template.yaml` / `backend/main.py`) to allow only the Amplify domain, then redeploy the backend.

## 13. Environment Configuration

- **Backend:** `ALLOWED_ORIGINS` (comma-separated allowed origins; defaults to `http://localhost:3000`).
- **Frontend:** `NEXT_PUBLIC_API_URL` (deployed API Gateway `ApiUrl` with no trailing slash; defaults to `http://localhost:8000` locally).

## 14. Data Attribution

Air-quality and weather forecasts provided by Open-Meteo. Air-quality forecasts use CAMS data where applicable.

- [Open-Meteo](https://open-meteo.com/)
- [Copernicus Atmosphere Data Store (CAMS)](https://ads.atmosphere.copernicus.eu/)

## 15. Limitations

- Forecasts are model-based estimates, not actual ground monitoring-station measurements.
- Estimated PM2.5 dose is a relative exposure indicator, not a medically validated inhaled dose measurement.
- Visibility risk is a heuristic fog-exposure weighting, not a validated road-safety probability.
- The Lambda 30-minute in-memory cache is best-effort per execution environment and is not persistent or globally shared across Lambda instances.
- Saans provides informational estimates only and does not provide medical advice.

## 16. Future Improvements

- User accounts, saved commute profiles, and scheduled morning alerts (e.g., Cognito, DynamoDB, EventBridge, SNS).
- Route-level corridor scoring and real-time transit integration.
