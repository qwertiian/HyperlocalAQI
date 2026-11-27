# HyperlocalAQI — Live Hyperlocal Air-Quality Platform for India

An open-source web platform that turns the **live CPCB monitoring network** into
street-level air-quality estimates, 72-hour forecasts, exposure-aware green routes
(with inhaled-dose estimates) and grounded health advice.

**Everything runs on live data.** The backend pulls the official CPCB real-time feed
from data.gov.in every 15 minutes (~560 stations, updated hourly), fits a kriging
variogram to it, rebuilds the national surface and validates itself on every refresh.
No synthetic or seeded values are used anywhere.

Live demo: https://hyperlocalaqi.onrender.com

---

## What the platform does

| Feature | How it works | Live inputs |
|---|---|---|
| **Station map** | Official CPCB AQI per station = max of the 24-h averaged pollutant sub-indices (CPCB rule: ≥ 3 pollutants incl. PM2.5 or PM10). Stations older than 3 h are greyed out and excluded. | CPCB real-time (data.gov.in) |
| **Click-anywhere AQI** | Ordinary Kriging of live stations (spherical variogram **fitted to the live field** each refresh) blended with the CAMS model (Open-Meteo) 24-h mean, with industry and weather adjustments applied to the model share only. Returns a 24-h value, a current-hour value, kriging σ and a 95 % interval. | CPCB, CAMS, Open-Meteo weather |
| **National surface** | 60 × 60 kriging lattice rebuilt on every refresh | CPCB |
| **Live self-validation** | Leave-one-station-out RMSE of nearest / IDW / kriging and empirical 95 %-interval coverage, recomputed every refresh (`/api/live/status`) | CPCB |
| **72-h forecast** | CAMS trailing-24-h AQI forecast, bias-anchored to the station's latest CPCB AQI (offset decays with e-folding 24 h) | CAMS, CPCB |
| **Metro ticker** | Mean official AQI of live stations per metro; change = hour-on-hour vs the previous CPCB update | CPCB |
| **Green Safe Route (Nagpur)** | OSRM road routes, per-vertex AQI (live kriging + context factors), inhaled PM2.5 dose by mode and health profile. "Now" uses the live diurnal ratio; 08:30/14:00/20:30 are scenarios. | CPCB, CAMS, weather, OSRM |
| **AI health advisory** | CPCB category → template → Groq Llama 3.1 8B rephrasing (Ollama / rules fallback) | — |
| **E-governance** | GRAP stage lookup, construction-dust EIA scenario | — |
| **Context layers** | 826 industrial sources (Global Energy Monitor), NASA FIRMS fires, TomTom traffic | FIRMS, TomTom |

## Repository layout

```
aqi-project/
├── backend/
│   ├── server.js        Express API (all endpoints work on the live layer)
│   └── liveData.js      Live CPCB engine: fetch, AQI, variogram fit, kriging grid, live CV, hourly archive
├── frontend/index.html  Leaflet single-page app (auto-refreshes every 15 min)
├── ingestion/
│   ├── datagovin_ingest.py   Python live CPCB fetcher + CSV/DB archiver (used by the hourly GitHub Action)
│   ├── build_industrial_layer.py, openmeteo_ingest.py, openaq_ingest.py, kaggle_ingest.py, …
├── modeling/
│   ├── interpolation.py      Interpolation benchmark on archived live CPCB snapshots (LOSO + spatial-block CV)
│   ├── forecast_prophet.py   Forecast benchmark on real CPCB hourly history (Prophet vs persistence vs seasonal-naive)
│   ├── forecast_lstm.py      LSTM 24-h forecaster + covariate ablation (real data)
│   └── explainability_shap.py  Gradient boosting + TreeSHAP, 24-h ahead (real data, no leakage)
├── data/
│   ├── live/archive/*.csv    Hourly archive of the live CPCB feed (real observations)
│   ├── live/last_known_snapshot.json  Last real snapshot, served (flagged stale) if the feed is down
│   └── processed/            Evaluation outputs + industrial inventory
└── docs/github-actions/archive-cpcb.yml  Hourly archiver template (copy to .github/workflows/ to enable)
```

## Quick start

```bash
cd aqi-project
cp .env.example .env          # set DATA_GOV_IN_API_KEY (required); other keys optional
cd backend && npm install && node server.js     # http://localhost:4000 serves API + frontend
```

The first live snapshot loads in ~5–10 s; check `http://localhost:4000/api/live/status`.

### Deploying (Render)
Set `DATA_GOV_IN_API_KEY` (and optionally `GROQ_API_KEY`, `WAQI_API_TOKEN`, `NASA_FIRMS_MAP_KEY`,
`TOMTOM_API_KEY`) in the service's **Environment** settings. Build: `cd backend && npm install`;
start: `node backend/server.js`.

### Building a real-data history
* The server appends every new CPCB hour to `data/live/archive/YYYY-MM-DD.csv`.
* For a persistent archive on free hosting, copy docs/github-actions/archive-cpcb.yml to .github/workflows/ and add repository secrets (
  `DATA_GOV_IN_API_KEY`, optionally `DATABASE_URL`), or run `python ingestion/datagovin_ingest.py` from cron.

### Reproducing the evaluation
```bash
python -m venv .venv && source .venv/bin/activate
pip install -r ingestion/requirements.txt
python modeling/interpolation.py        # live CPCB snapshots → live_cv_results.csv, live_cv_summary.json
python modeling/forecast_prophet.py     # needs data/raw/station_hour.csv (Kaggle CPCB 2015–2020)
python modeling/forecast_lstm.py
python modeling/explainability_shap.py
```

## Key API endpoints
| Endpoint | Returns |
|---|---|
| `GET /api/live/status` | Feed freshness, station counts, fitted variogram, live LOSO validation |
| `GET /api/live/stations` | All live stations with sub-indices, derived concentrations, update time |
| `GET /api/aqi/interpolate?lat&lon` | Click-anywhere estimate (kriging + CAMS fusion), attribution, weather |
| `GET /api/aqi/kriging?lat&lon` | Ordinary and regression kriging diagnostics |
| `GET /api/aqi/grid` | Live stations + kriging surface |
| `GET /api/aqi/metros`, `/api/aqi/cities` | City means of live stations |
| `GET /api/forecast/:stationId` | 72-h anchored CAMS forecast for a live station |
| `ALL /api/nagpur/routes` | Three-corridor route comparison with dose and advisory |

## Honest limitations
* The CPCB feed reports 24-h averaged sub-indices; the "current-hour" value is a model-based
  diurnal scaling (CAMS), not a measurement.
* Route context factors (street canyon, corridor) are heuristics; the regression-kriging trend
  uses distance-based AOD/NO₂ proxies, not satellite retrievals.
* On real CPCB history, Prophet does **not** beat persistence at 1–72 h (see
  `data/processed/forecast_summary.json`); the live forecast therefore uses CAMS anchored to CPCB.

Data: CPCB via data.gov.in (Government Open Data License – India), CAMS via Open-Meteo,
OpenStreetMap/OSRM, Global Energy Monitor, NASA FIRMS.
