"""
How well does the CAMS model (via Open-Meteo) reproduce live CPCB AQI?
=====================================================================
For every station in the latest archived live CPCB snapshot, the CAMS trailing-24-h AQI
(24-h means of PM2.5, PM10, NO2, SO2 and the 8-h mean of O3, converted with the CPCB
breakpoints, exactly as the backend does) is computed at the station location for the
same hour and compared with the official CPCB AQI.

This quantifies why the platform blends CAMS with kriged ground data instead of using it
directly, and why the CAMS forecast is anchored to the station's measured value.

Output: data/processed/cams_vs_cpcb.csv, data/processed/cams_vs_cpcb_summary.json
"""
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ingestion"))
from datagovin_ingest import load_archive, sub_index  # noqa: E402

OUT = ROOT / "data" / "processed"
URL = "https://air-quality-api.open-meteo.com/v1/air-quality"


def cams_aqi24(lat, lon, hour_utc):
    """Return CAMS trailing-24-h CPCB AQI at each (lat, lon) for the given UTC hour."""
    r = requests.get(URL, params={
        "latitude": ",".join(f"{x:.4f}" for x in lat), "longitude": ",".join(f"{x:.4f}" for x in lon),
        "hourly": "pm2_5,pm10,nitrogen_dioxide,sulphur_dioxide,ozone", "past_days": 2, "forecast_days": 1, "timezone": "GMT",
    }, headers={"User-Agent": "HyperlocalAQI/2.0"}, timeout=60)
    r.raise_for_status()
    js = r.json()
    js = js if isinstance(js, list) else [js]
    out = []
    for loc in js:
        h = pd.DataFrame(loc["hourly"])
        h["time"] = pd.to_datetime(h["time"], utc=True)
        h = h.set_index("time").sort_index()
        upto = h[h.index <= hour_utc]
        m24, m8 = upto.iloc[-24:].mean(), upto.iloc[-8:].mean()
        idx = [sub_index("pm25", m24.pm2_5), sub_index("pm10", m24.pm10), sub_index("no2", m24.nitrogen_dioxide),
               sub_index("so2", m24.sulphur_dioxide), sub_index("o3", m8.ozone)]
        idx = [v for v in idx if v is not None and not np.isnan(v)]
        out.append(max(idx) if idx else np.nan)
    return out


def main():
    arch = load_archive().dropna(subset=["aqi"])
    hour = arch.last_update_utc.max()
    snap = arch[arch.last_update_utc == hour].drop_duplicates("station_id").reset_index(drop=True)
    # CPCB stamps the hour at its end in IST (e.g. 20:00 IST = 14:30 UTC); align to the CAMS hour that just ended
    cams_hour = hour.floor("h")
    vals = []
    for i in range(0, len(snap), 100):
        part = snap.iloc[i:i + 100]
        vals += cams_aqi24(part.lat.values, part.lon.values, cams_hour)
        time.sleep(1)
    snap["cams_aqi24"] = vals
    d = snap.dropna(subset=["cams_aqi24"])
    e = d.cams_aqi24 - d.aqi
    summary = {"snapshot_utc": str(hour), "stations": int(len(d)),
               "cpcb_mean": float(d.aqi.mean()), "cams_mean": float(d.cams_aqi24.mean()),
               "bias": float(e.mean()), "rmse": float(np.sqrt((e ** 2).mean())), "mae": float(e.abs().mean()),
               "pearson_r": float(np.corrcoef(d.aqi, d.cams_aqi24)[0, 1]),
               "share_cams_lower": float((e < 0).mean()),
               "same_cpcb_category_share": float((np.digitize(d.aqi, [50, 100, 200, 300, 400]) == np.digitize(d.cams_aqi24, [50, 100, 200, 300, 400])).mean())}
    OUT.mkdir(parents=True, exist_ok=True)
    d[["station_id", "name", "city", "lat", "lon", "aqi", "cams_aqi24"]].to_csv(OUT / "cams_vs_cpcb.csv", index=False)
    with open(OUT / "cams_vs_cpcb_summary.json", "w") as f:
        json.dump(summary, f, indent=2)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
