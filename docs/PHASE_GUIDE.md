# Live-Data Runbook

The platform has no offline/demo mode: every station value comes from the live CPCB feed.

## 1. Keys
* **Required:** `DATA_GOV_IN_API_KEY` — https://data.gov.in → My Account → API keys.
* Optional: `GROQ_API_KEY` (advisory LLM), `WAQI_API_TOKEN` (cross-check), `NASA_FIRMS_MAP_KEY`
  (fires), `TOMTOM_API_KEY` (traffic), `DATABASE_URL` (Supabase archive).

## 2. Run the platform
```bash
cd backend && npm install && node server.js
curl localhost:4000/api/live/status     # source "live", ~530 active stations, fitted variogram, live CV
```
`backend/liveData.js` refreshes every 15 min. If data.gov.in is unreachable the last real
snapshot (`data/live/latest_snapshot.json`, else `data/live/last_known_snapshot.json`) is
served and the UI shows "Last snapshot".

Note: data.gov.in stalls requests that use the default `python-requests` User-Agent; both
fetchers send `HyperlocalAQI/2.0`.

## 3. Archive real observations (for evaluation)
* Automatically by the server: `data/live/archive/YYYY-MM-DD.csv` (one row per station-hour).
* Persistently: copy `docs/github-actions/archive-cpcb.yml` to `.github/workflows/` (add repo secrets) or cron
  `python ingestion/datagovin_ingest.py` (writes CSV + database).

## 4. Evaluate
| Script | Data | Output |
|---|---|---|
| `modeling/interpolation.py` | archived live CPCB snapshots | `live_cv_results.csv`, `live_cv_summary.json` |
| `modeling/forecast_prophet.py` | CPCB hourly 2019–20 (Kaggle) or `--archive` | `forecast_eval.csv`, `forecast_summary.json` |
| `modeling/forecast_lstm.py` | CPCB hourly 2019–20 | `ablation_results.csv` |
| `modeling/explainability_shap.py` | CPCB hourly 2019–20 | `feature_importance.csv`, `shap_summary.png` |

The Kaggle file (`data/raw/station_hour.csv`) is not in git (220 MB); download it from
https://www.kaggle.com/datasets/rohanrao/air-quality-data-in-india.

## 5. Database
`database/schema.sql` (Supabase/PostGIS). Live rows are written with `stations.source = 'cpcb_live'`.
If your database still holds rows from the old synthetic seeders, remove them before analysis, e.g.
`delete from readings where station_id in (select station_id from stations where source <> 'cpcb_live');`
