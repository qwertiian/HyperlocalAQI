"""
Live CPCB ingestion — official real-time AQI from data.gov.in
=============================================================
Resource: "Real time Air Quality Index from various locations"
          https://www.data.gov.in/resource/real-time-air-quality-index-various-locations
          (id 3b01bcb8-0b14-4abf-b6f2-c1bfd384ba69, published by CPCB, updated hourly)

Each record is one (station, pollutant) pair with the 24-hour average / min / max
CPCB *sub-index* (not a concentration — e.g. CO values of 1–150 cannot be mg/m³),
plus station coordinates and the last update time (IST).

This script
  * fetches the full national feed,
  * computes each station's official AQI (max sub-index; CPCB rule: >= 3 pollutants,
    one of which is PM2.5 or PM10),
  * derives 24-h concentrations by inverting the CPCB breakpoints,
  * appends the snapshot to data/live/archive/YYYY-MM-DD.csv (one row per station-hour),
  * optionally writes stations + readings to the database (Supabase/PostGIS or SQLite).

The same logic runs inside the backend (backend/liveData.js); this module is used by the
offline evaluation scripts and by the hourly GitHub Actions archiver.

Usage:
    python ingestion/datagovin_ingest.py            # fetch, archive CSV, write DB
    python ingestion/datagovin_ingest.py --no-db    # fetch + archive CSV only
"""
import argparse
import csv
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from dotenv import load_dotenv

load_dotenv()

ROOT = Path(__file__).resolve().parent.parent
ARCHIVE_DIR = ROOT / "data" / "live" / "archive"
RESOURCE_ID = "3b01bcb8-0b14-4abf-b6f2-c1bfd384ba69"
BASE_URL = f"https://api.data.gov.in/resource/{RESOURCE_ID}"
IST = timezone(timedelta(hours=5, minutes=30))

POLLUTANT_KEYS = {"PM2.5": "pm25", "PM10": "pm10", "NO2": "no2", "SO2": "so2", "CO": "co", "OZONE": "o3", "NH3": "nh3"}
# CPCB NAQI breakpoints: (index_lo, index_hi, conc_lo, conc_hi); µg/m³, CO in mg/m³
BREAKPOINTS = {
    "pm25": [(0, 50, 0, 30), (50, 100, 30, 60), (100, 200, 60, 90), (200, 300, 90, 120), (300, 400, 120, 250), (400, 500, 250, 380)],
    "pm10": [(0, 50, 0, 50), (50, 100, 50, 100), (100, 200, 100, 250), (200, 300, 250, 350), (300, 400, 350, 430), (400, 500, 430, 510)],
    "no2": [(0, 50, 0, 40), (50, 100, 40, 80), (100, 200, 80, 180), (200, 300, 180, 280), (300, 400, 280, 400), (400, 500, 400, 520)],
    "so2": [(0, 50, 0, 40), (50, 100, 40, 80), (100, 200, 80, 380), (200, 300, 380, 800), (300, 400, 800, 1600), (400, 500, 1600, 2100)],
    "co": [(0, 50, 0, 1), (50, 100, 1, 2), (100, 200, 2, 10), (200, 300, 10, 17), (300, 400, 17, 34), (400, 500, 34, 46)],
    "o3": [(0, 50, 0, 50), (50, 100, 50, 100), (100, 200, 100, 168), (200, 300, 168, 208), (300, 400, 208, 748), (400, 500, 748, 1000)],
    "nh3": [(0, 50, 0, 200), (50, 100, 200, 400), (100, 200, 400, 800), (200, 300, 800, 1200), (300, 400, 1200, 1800), (400, 500, 1800, 2400)],
}
ARCHIVE_FIELDS = ["station_id", "name", "city", "state", "lat", "lon", "last_update_utc", "aqi", "dominant",
                  "pm25_si", "pm10_si", "no2_si", "so2_si", "co_si", "o3_si", "nh3_si"]


def sub_index(pollutant, conc):
    """Concentration -> CPCB sub-index."""
    if conc is None or conc < 0:
        return None
    for ilo, ihi, clo, chi in BREAKPOINTS[pollutant]:
        if conc <= chi:
            return ilo + (ihi - ilo) * (conc - clo) / (chi - clo)
    ilo, ihi, clo, chi = BREAKPOINTS[pollutant][-1]
    return min(500.0, ilo + (ihi - ilo) * (conc - clo) / (chi - clo))


def conc_from_sub_index(pollutant, idx):
    """CPCB sub-index -> concentration (exact inverse of the breakpoint map)."""
    if idx is None:
        return None
    for ilo, ihi, clo, chi in BREAKPOINTS[pollutant]:
        if idx <= ihi:
            return clo + (chi - clo) * (idx - ilo) / (ihi - ilo)
    return BREAKPOINTS[pollutant][-1][3]


def slug(s):
    return re.sub(r"[^a-z0-9]+", "_", str(s).lower()).strip("_")[:80]


def _num(v):
    try:
        return None if v in (None, "", "NA") else float(v)
    except ValueError:
        return None


def fetch_records(api_key, page=1000, timeout=45, retries=3):
    """Download the whole feed in pages; each page is retried on timeouts / 5xx."""
    import time
    records, offset, total = [], 0, None
    while total is None or offset < total:
        for attempt in range(retries):
            try:
                # data.gov.in stalls requests sent with the default "python-requests" User-Agent
                r = requests.get(BASE_URL, params={"api-key": api_key, "format": "json", "limit": page, "offset": offset},
                                 headers={"User-Agent": "HyperlocalAQI/2.0 (+https://github.com/qwertiian/HyperlocalAQI)"}, timeout=timeout)
                r.raise_for_status()
                js = r.json()
                break
            except (requests.Timeout, requests.ConnectionError, requests.HTTPError):
                if attempt == retries - 1:
                    raise
                time.sleep(3 * (attempt + 1))
        batch = js.get("records", [])
        total = int(js.get("total", len(batch)))
        records += batch
        if not batch:
            break
        offset += len(batch)
    return records


def parse_records(records):
    """Group (station, pollutant) records into station dicts with official AQI."""
    by = {}
    for r in records:
        key = POLLUTANT_KEYS.get(r.get("pollutant_id"))
        if not key:
            continue
        st = by.setdefault(r["station"], {
            "station_id": "cpcb_" + slug(r["station"]), "name": r["station"], "city": r.get("city"), "state": r.get("state"),
            "lat": _num(r.get("latitude")), "lon": _num(r.get("longitude")), "last_update_ist": r.get("last_update"),
            "si": {}, "si_min": {}, "si_max": {},
        })
        avg = _num(r.get("avg_value"))
        if avg is not None:
            st["si"][key] = avg
            st["si_min"][key] = _num(r.get("min_value"))
            st["si_max"][key] = _num(r.get("max_value"))
    out = []
    for st in by.values():
        if st["lat"] is None or st["lon"] is None:
            continue
        valid = {k: v for k, v in st["si"].items() if v is not None}
        aqi = dominant = None
        if len(valid) >= 3 and ("pm25" in valid or "pm10" in valid):
            dominant = max(valid, key=valid.get)
            aqi = round(valid[dominant])
        try:
            t = datetime.strptime(st["last_update_ist"], "%d-%m-%Y %H:%M:%S").replace(tzinfo=IST).astimezone(timezone.utc)
        except (TypeError, ValueError):
            t = None
        st.update({
            "aqi": aqi, "dominant": dominant, "last_update_utc": t.isoformat().replace("+00:00", "Z") if t else None,
            "conc": {k: conc_from_sub_index(k, v) for k, v in valid.items()},
        })
        out.append(st)
    return out


def fetch_live_stations(api_key=None):
    api_key = api_key or os.getenv("DATA_GOV_IN_API_KEY", "")
    if not api_key:
        raise RuntimeError("DATA_GOV_IN_API_KEY is not set (register free at https://data.gov.in)")
    return parse_records(fetch_records(api_key))


def archive_csv(stations, archive_dir=ARCHIVE_DIR):
    """Append one row per station for this feed hour (skips an hour that is already archived)."""
    archive_dir.mkdir(parents=True, exist_ok=True)
    fresh = [s for s in stations if s["last_update_utc"]]
    if not fresh:
        return 0
    hour = max(s["last_update_utc"] for s in fresh)
    path = archive_dir / f"{hour[:10]}.csv"
    if path.exists():
        with open(path, newline="") as f:
            if any(row.get("last_update_utc", "").startswith(hour[:16]) for row in csv.DictReader(f)):
                return 0
    new = not path.exists()
    with open(path, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=ARCHIVE_FIELDS)
        if new:
            w.writeheader()
        for s in fresh:
            w.writerow({"station_id": s["station_id"], "name": s["name"], "city": s["city"], "state": s["state"],
                        "lat": s["lat"], "lon": s["lon"], "last_update_utc": s["last_update_utc"], "aqi": s["aqi"],
                        "dominant": s["dominant"], **{f"{k}_si": s["si"].get(k) for k in BREAKPOINTS}})
    return len(fresh)


def load_archive(archive_dir=ARCHIVE_DIR):
    """All archived station-hours as a pandas DataFrame (real CPCB observations only)."""
    import pandas as pd
    files = sorted(f for f in Path(archive_dir).glob("*.csv") if ".openaq" not in f.name)  # official feed rows only
    if not files:
        return pd.DataFrame(columns=ARCHIVE_FIELDS)
    df = pd.concat([pd.read_csv(f) for f in files], ignore_index=True)
    df["last_update_utc"] = pd.to_datetime(df["last_update_utc"], utc=True)
    return df.drop_duplicates(["station_id", "last_update_utc"])


def write_db(stations):
    sys.path.insert(0, os.path.dirname(__file__))
    from db import get_conn, upsert_station, insert_reading  # noqa: E402
    conn = get_conn()
    n = 0
    for s in stations:
        if s["aqi"] is None or not s["last_update_utc"]:
            continue
        upsert_station(conn, station_id=s["station_id"], name=s["name"], source="cpcb_live", lat=s["lat"], lon=s["lon"], city=s["city"])
        insert_reading(conn, s["station_id"], "aqi", float(s["aqi"]), "index", s["last_update_utc"])
        for k, unit in (("pm25", "ug/m3"), ("pm10", "ug/m3"), ("no2", "ug/m3"), ("so2", "ug/m3"), ("co", "mg/m3"), ("o3", "ug/m3")):
            c = s["conc"].get(k)
            if c is not None:
                insert_reading(conn, s["station_id"], k, round(c, 2), unit, s["last_update_utc"])
        n += 1
    conn.commit()
    conn.close()
    return n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-db", action="store_true", help="only append the CSV archive")
    args = ap.parse_args()
    stations = fetch_live_stations()
    valid = [s for s in stations if s["aqi"] is not None]
    hour = max((s["last_update_utc"] for s in stations if s["last_update_utc"]), default=None)
    print(f"CPCB live feed: {len(stations)} stations, {len(valid)} with a valid AQI, feed hour {hour}")
    print(f"Archived {archive_csv(stations)} station rows to {ARCHIVE_DIR}")
    if not args.no_db:
        print(f"Wrote {write_db(stations)} stations to the database")


if __name__ == "__main__":
    main()
