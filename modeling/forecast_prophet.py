"""
72-hour AQI forecasting benchmark on REAL CPCB hourly data
==========================================================
Data: CPCB hourly station data, 2015–2020 (Kaggle compilation, Rao 2020:
      data/raw/station_hour.csv). The AQI column follows the CPCB method
      (24-h running averages of PM / NO2 / SO2 / NH3, 8-h of CO / O3).
      Optionally (--archive) the hourly live CPCB archive in data/live/archive/
      is used instead once it spans enough days.

Design (chronological, no leakage)
  * stations with >= 95 % AQI completeness between 2019-10-01 and 2020-02-29
  * four forecast origins: 15 Nov 2019, 15 Dec 2019, 15 Jan 2020, 15 Feb 2020 (00:00)
  * training window: the 28 days before each origin; test window: the next 72 h
  * models: Prophet (daily + weekly seasonality), persistence (last observed value),
    seasonal-naive (repeat the last 24 h)
  * metrics per horizon band (1–24 h, 25–48 h, 49–72 h) and overall; paired Wilcoxon
    tests on per-(station, origin) RMSE

Outputs (data/processed/):
  forecast_eval.csv       station, origin, method, band, rmse, mae, mape
  forecast_summary.json   aggregated metrics and tests

Usage:
    python modeling/forecast_prophet.py
    python modeling/forecast_prophet.py --archive        # evaluate on the live CPCB archive
"""
import argparse
import json
import logging
import sys
import warnings
from multiprocessing import Pool
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import wilcoxon

warnings.filterwarnings("ignore")
logging.getLogger("prophet").setLevel(logging.ERROR)
logging.getLogger("cmdstanpy").setLevel(logging.ERROR)

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw" / "station_hour.csv"
OUT = ROOT / "data" / "processed"
ORIGINS = ["2019-11-15", "2019-12-15", "2020-01-15", "2020-02-15"]
TRAIN_DAYS, HORIZON = 28, 72
BANDS = {"1-24h": (1, 24), "25-48h": (25, 48), "49-72h": (49, 72), "1-72h": (1, 72)}


def load_kaggle():
    df = pd.read_csv(RAW, usecols=["StationId", "Datetime", "AQI"], parse_dates=["Datetime"])
    w = df[(df.Datetime >= "2019-10-01") & (df.Datetime < "2020-03-01")]
    comp = w.groupby("StationId").AQI.apply(lambda s: s.notna().mean())
    keep = comp[comp >= 0.95].index
    return df[df.StationId.isin(keep)].rename(columns={"StationId": "station", "Datetime": "ds", "AQI": "y"})


def load_archive():
    sys.path.insert(0, str(ROOT / "ingestion"))
    from datagovin_ingest import load_archive as la
    a = la()
    a = a.rename(columns={"station_id": "station", "last_update_utc": "ds", "aqi": "y"})[["station", "ds", "y"]]
    a["ds"] = a.ds.dt.tz_convert("Asia/Kolkata").dt.tz_localize(None)
    return a


def score(y, p):
    e = p - y
    return {"rmse": float(np.sqrt(np.mean(e ** 2))), "mae": float(np.mean(np.abs(e))), "mape": float(np.mean(np.abs(e) / np.maximum(y, 1)) * 100)}


def run_one(args):
    station, origin, series = args
    from prophet import Prophet
    origin = pd.Timestamp(origin)
    s = series.set_index("ds").y.asfreq("h")
    train = s[(s.index >= origin - pd.Timedelta(days=TRAIN_DAYS)) & (s.index < origin)]
    test = s[(s.index >= origin) & (s.index < origin + pd.Timedelta(hours=HORIZON))]
    if train.notna().sum() < 0.8 * len(train) or test.notna().sum() < 0.8 * HORIZON or len(test) < HORIZON:
        return []
    h = np.arange(1, HORIZON + 1)
    last = train.dropna().iloc[-1]
    last24 = train.ffill().iloc[-24:].values
    preds = {"persistence": np.full(HORIZON, last), "seasonal_naive": np.tile(last24, HORIZON // 24)}
    m = Prophet(daily_seasonality=True, weekly_seasonality=True, yearly_seasonality=False, interval_width=0.8)
    m.fit(train.dropna().reset_index().rename(columns={"index": "ds"}))
    fc = m.predict(pd.DataFrame({"ds": test.index}))
    preds["prophet"] = fc.yhat.values
    cover = float(((test.values >= fc.yhat_lower.values) & (test.values <= fc.yhat_upper.values))[~np.isnan(test.values)].mean())
    rows = []
    for meth, p in preds.items():
        for band, (a, b) in BANDS.items():
            sel = (h >= a) & (h <= b) & ~np.isnan(test.values)
            r = score(test.values[sel], p[sel])
            rows.append({"station": station, "origin": str(origin.date()), "method": meth, "band": band, **r,
                         "prophet_interval80_coverage": cover if meth == "prophet" else np.nan})
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--archive", action="store_true")
    args = ap.parse_args()
    if args.archive:
        df = load_archive()
        span = (df.ds.max() - df.ds.min()).days if len(df) else 0
        if span < TRAIN_DAYS + 3:
            print(f"Live archive spans {span} days; need >= {TRAIN_DAYS + 3}. Keep the hourly archiver running.")
            return
        origins = [str((df.ds.max() - pd.Timedelta(hours=HORIZON)).floor("D").date())]
    else:
        df = load_kaggle()
        origins = ORIGINS
    stations = sorted(df.station.unique())
    print(f"{len(stations)} stations, origins {origins}")
    jobs = [(st, o, df[df.station == st][["ds", "y"]]) for st in stations for o in origins]
    with Pool() as pool:
        rows = [r for res in pool.map(run_one, jobs) for r in res]
    ev = pd.DataFrame(rows)
    OUT.mkdir(parents=True, exist_ok=True)
    ev.to_csv(OUT / "forecast_eval.csv", index=False)

    summary = {"data": "CPCB live archive" if args.archive else "CPCB hourly 2019-2020 (Kaggle, Rao 2020)",
               "stations": int(ev.station.nunique()), "origins": origins, "cases": int(ev[(ev.method == "prophet") & (ev.band == "1-72h")].shape[0]),
               "bands": {}, "tests": {}}
    for band in BANDS:
        b = ev[ev.band == band]
        summary["bands"][band] = {m: {"rmse_mean": float(g.rmse.mean()), "rmse_median": float(g.rmse.median()), "mae_mean": float(g.mae.mean()),
                                      "mape_mean": float(g.mape.mean())} for m, g in b.groupby("method")}
    allb = ev[ev.band == "1-72h"].pivot_table(index=["station", "origin"], columns="method", values="rmse")
    for base in ["persistence", "seasonal_naive"]:
        summary["tests"][f"prophet_vs_{base}"] = {"wilcoxon_p": float(wilcoxon(allb["prophet"], allb[base]).pvalue),
                                                  "share_prophet_better": float((allb["prophet"] < allb[base]).mean())}
    summary["prophet_interval80_coverage_mean"] = float(ev[(ev.method == "prophet") & (ev.band == "1-72h")].prophet_interval80_coverage.mean())
    with open(OUT / "forecast_summary.json", "w") as f:
        json.dump(summary, f, indent=2)
    for band, d in summary["bands"].items():
        print(band, {m: round(v["rmse_mean"], 2) for m, v in d.items()})
    print(summary["tests"], "Prophet 80% interval coverage:", round(summary["prophet_interval80_coverage_mean"], 3))


if __name__ == "__main__":
    main()
