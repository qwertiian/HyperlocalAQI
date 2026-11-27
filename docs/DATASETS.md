# Verified Data Sources (checked live, Aug 2026)

Your original plan doc already flags that free-tier terms shift often — re-verify
before depending on a limit number below. What's confirmed here is that the
**endpoint/registration flow itself is live**, checked at build time of this scaffold.

## Ground-station AQI (primary, live)

- **data.gov.in — Real Time AQI from various locations** (CPCB, updated hourly) — the platform's
  primary data source: https://www.data.gov.in/resource/real-time-air-quality-index-various-locations
  (resource `3b01bcb8-0b14-4abf-b6f2-c1bfd384ba69`). Verified 27 Nov 2026: 565 stations,
  7 pollutants each. Each record gives the **24-h average / min / max CPCB sub-index** per
  pollutant (not a concentration), station coordinates and last update (IST). Fetched by
  `backend/liveData.js` and `ingestion/datagovin_ingest.py`. Note: requests with the default
  `python-requests` User-Agent stall; send a custom one.
- **WAQI / AQICN** — https://aqicn.org/api — live relay of CPCB stations on the **US-EPA scale**;
  shown only as a cross-check, never blended (different scale).
- **OpenAQ v3** — https://docs.openaq.org — optional, `ingestion/openaq_ingest.py`.
- **Kaggle — Air Quality Data in India (2015–2020)** (CPCB hourly):
  https://www.kaggle.com/datasets/rohanrao/air-quality-data-in-india — real historical data used
  for the forecasting / SHAP / LSTM benchmarks.

## Satellite (AOD / trace gases)

- **Google Earth Engine — Sentinel-5P catalog**:
  https://developers.google.com/earth-engine/datasets/catalog/sentinel-5p
- Register a noncommercial project: https://code.earthengine.google.com/register —
  as of your plan doc, this now requires a short eligibility questionnaire; do this
  in Week 1, not Week 12, since quota tiers can gate mid-project usage.
- **Copernicus Data Space Ecosystem** (direct download alternative to GEE):
  https://dataspace.copernicus.eu

## Weather

- **Open-Meteo** — https://open-meteo.com — no key, no card, generous
  non-commercial limits. This is what `ingestion/openmeteo_ingest.py` uses; verified
  working with a live test call during scaffold build.
- **OpenWeatherMap classic endpoints** — https://openweathermap.org/api — ~1,000
  calls/day free, no card. Avoid One Call 3.0/4.0 (card-on-file requirement even for
  the free quota).

## Reference / grounding

- **CPCB National AQI methodology** (breakpoints used in
  `advisory/aqi_thresholds.py`): https://cpcb.nic.in/National-Air-Quality-Index/
- **WHO Global Air Quality Guidelines (2021)**:
  https://www.who.int/publications/i/item/9789240034228

## Hosting (only needed once you deploy beyond your laptop for the demo)

- Backend: Render or Railway free tier — re-check limits right before deploying, not
  at project start (their terms have changed repeatedly).
- Frontend: Vercel or Netlify free tier — stable and generous for a static/React app.
- Database: Supabase free tier (500MB DB) — check current quota at signup.

## Practical note

Re-run a quick manual check on each of these right before you build the piece of the
pipeline that depends on it. This scaffold's ingestion scripts already fail
gracefully (print a message and skip) if a key isn't set yet, so nothing else breaks
if one service is temporarily unavailable.
