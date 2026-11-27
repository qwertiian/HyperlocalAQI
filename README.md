# HyperlocalAQI — Live Hyperlocal Air Quality for India

**Live platform:** https://hyperlocalaqi.onrender.com

HyperlocalAQI turns India's live air-quality monitoring network into street-level
estimates, 72-hour forecasts, exposure-aware green routes (with inhaled-dose estimates)
and grounded health advice.

**Everything runs on live data.** The server reads the official CPCB real-time station
feed every 15 minutes (≈ 560 stations, updated hourly by CPCB), re-learns the spatial
pattern of pollution from it, rebuilds the national map and checks its own accuracy after
every update. No synthetic or stored dummy values are used.

*Major Project, Department of CSE, Shri Ramdeobaba College of Engineering and Management
(RCOEM), Nagpur — Achintya Goyal, Ajatshatru Kaushik, Anuj Gupta; guide: Dr. Sweta Jain.*

---

## What you can do on the platform

| Feature | What it shows |
|---|---|
| **Live station map** | Official CPCB AQI for every reporting station, its dominant pollutant, all pollutant sub-indices and the update time. Stations that stop reporting (> 3 h) are greyed out. |
| **Click-anywhere AQI** | An estimate for any point in India: kriging of nearby live stations, blended with the CAMS atmospheric model far from stations. Shows a 24-hour value, the current hour, an uncertainty (σ) and a 95% interval. |
| **72-hour forecast** | CAMS model forecast anchored to the station's latest measured value. |
| **Metro ticker** | Mean official AQI of each metro's live stations, with hour-on-hour change. |
| **Green Safe Route (Nagpur)** | Three real road routes compared by modelled inhaled PM2.5 (µg) for driving, cycling or walking and five health profiles. |
| **AI health advisor** | Advice grounded in the CPCB category for the selected profile, phrased by an open-weight LLM. |
| **E-governance tools** | GRAP stage lookup and a construction-dust impact scenario. |
| **Context layers** | 826 industrial sources, NASA satellite fire detections, live traffic, weather and boundary-layer height. |

## How it works

```
 CPCB live feed ──► official AQI per station ──► variogram fitted to live data ──► kriging surface
 (every 15 min)          (CPCB rules)              (re-fitted every refresh)        + live self-test
                                                                                         │
 CAMS model + weather ─────────────────► click-anywhere fusion, forecasts, routes ◄──────┘
```

1. **Live data.** The primary source is CPCB's real-time feed on data.gov.in. It reports,
   per station and pollutant, the 24-hour average CPCB *sub-index*. A station's AQI is the
   highest sub-index (CPCB rule: at least three pollutants, including PM2.5 or PM10). When
   that feed cannot be reached from the server, the same CPCB stations are read through the
   OpenAQ relay and averaged the CPCB way (24 h; 8 h for O₃ and CO) as hours accumulate.
2. **Kriging that re-learns itself.** After each update the semivariogram (how AQI
   differences grow with distance) is re-fitted to the live data by weighted least squares,
   and Ordinary Kriging uses it to estimate AQI between stations, with an honest error bar.
3. **Live self-validation.** After each update every station is hidden in turn and predicted
   from the others; the error and the share of 95% intervals that contain the truth are
   published at `/api/live/status`.
4. **Fusion with the CAMS model.** Far from stations the kriged value is blended with the
   CAMS model (adjusted for nearby industry and weather); near stations, measurements dominate.
5. **Routes and dose.** Road routes come from OpenStreetMap/OSRM. Along each route the AQI is
   adjusted for street canyons, time of day and corridor type, converted to PM2.5 and turned
   into inhaled mass: *D = C × V<sub>E</sub> × k × T* (US-EPA ventilation rates).

## Results on real data

Live snapshot of 532 CPCB stations (27 Nov 2026, 20:00 IST):

| Method | Leave-one-station-out RMSE | Spatial-block CV RMSE |
|---|---|---|
| Nearest station | 54.8 | 71.4 |
| Inverse distance weighting | 45.8 | 64.2 |
| **Kriging, live-fitted variogram** | **44.2** | **59.2** |

* The kriging 95% intervals contained the true value **96.8%** of the time (89.6% when whole regions are withheld).
* The CAMS model alone placed only 29% of stations in the correct AQI category, so it is blended and anchored rather than used directly.
* On real CPCB hourly data (63 stations, 238 forecasts), "AQI stays the same" (persistence) beat Prophet over 72 h (RMSE 73.1 vs 101.7); the live forecast therefore uses the anchored CAMS model.

Outputs: `data/processed/` · live snapshot: `data/live/archive/`.

## Repository layout

```
backend/
  server.js        REST API: map, click-anywhere estimate, kriging, metros, routes, forecast, advisory
  liveData.js      live engine: feed ingestion, AQI, variogram fit, kriging grid, self-test, archive
frontend/
  index.html       Leaflet web app (auto-refreshes every 15 minutes)
ingestion/         live CPCB fetcher/archiver and context-layer builders (industry, weather, …)
modeling/          evaluation on real data: interpolation CV, CAMS vs CPCB, forecasting, SHAP, LSTM
advisory/          CPCB category templates and LLM advisory generator
database/          PostgreSQL/PostGIS schema
data/
  live/            archived live CPCB snapshots and the last known snapshot
  processed/       evaluation outputs and the industrial-source inventory
docs/DATASETS.md   data sources and attribution
```

## Main API endpoints

| Endpoint | Returns |
|---|---|
| `GET /api/live/status` | Data source, feed time, station counts, fitted variogram, live self-test |
| `GET /api/live/stations` | All live stations with sub-indices, concentrations and update times |
| `GET /api/aqi/interpolate?lat=&lon=` | Estimate for any point (measured value at stations), with σ, pollutants, attribution |
| `GET /api/aqi/grid` | Live stations and the kriging surface |
| `GET /api/aqi/metros` | Metro city averages |
| `GET /api/forecast/:stationId` | 72-h anchored forecast for a station |
| `GET /api/nagpur/routes?startLat=&startLon=&endLat=&endLon=&mode=` | Three-route comparison with inhaled dose |

## Limitations

* CPCB publishes 24-hour averages; the "current hour" value is scaled with the CAMS model, not measured.
* Differences between individual roads come from modelled street-canyon and corridor factors and still need mobile-sensor validation.
* Advice is informational, not medical, and has not been clinically reviewed.

## Data sources

CPCB real-time air quality (data.gov.in, Government Open Data License – India) · OpenAQ ·
CAMS via Open-Meteo · OpenStreetMap / OSRM · Global Energy Monitor · NASA FIRMS · TomTom ·
WAQI. See `docs/DATASETS.md`.
