"""
SHAP explanation of a 24-h-ahead AQI model — REAL CPCB hourly data, no target leakage
=====================================================================================
Data: data/raw/station_hour.csv (CPCB hourly, Kaggle compilation, Rao 2020), stations with
>= 95 % AQI completeness, Oct 2019 – Feb 2020.
Target: AQI at t + 24 h.  Features (all known at time t): AQI(t), AQI(t-1), AQI(t-24),
PM2.5, PM10, NO2, CO, O3 at t, hour of day, day of week.
Split: train Oct – Dec 2019, test Jan – Feb 2020. Model: GradientBoostingRegressor
(150 trees, depth 3). Explanations: exact TreeSHAP on the test set.

Outputs (data/processed/): feature_importance.csv, shap_summary.png, shap_model_metrics.json
"""
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import shap
from sklearn.ensemble import GradientBoostingRegressor

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw" / "station_hour.csv"
OUT = ROOT / "data" / "processed"
POLL = ["PM2.5", "PM10", "NO2", "CO", "O3"]


def build():
    df = pd.read_csv(RAW, usecols=["StationId", "Datetime", "AQI"] + POLL, parse_dates=["Datetime"])
    df = df[(df.Datetime >= "2019-10-01") & (df.Datetime < "2020-03-01")]
    comp = df.groupby("StationId").AQI.apply(lambda s: s.notna().mean())
    frames = []
    for st in comp[comp >= 0.95].index:
        g = df[df.StationId == st].set_index("Datetime").asfreq("h")
        f = pd.DataFrame(index=g.index)
        f["aqi_t"] = g.AQI
        f["aqi_lag1"] = g.AQI.shift(1)
        f["aqi_lag24"] = g.AQI.shift(24)
        for p in POLL:
            f[p.lower().replace(".", "")] = g[p]
        f["hour"] = g.index.hour
        f["dow"] = g.index.dayofweek
        f["target_aqi_t+24"] = g.AQI.shift(-24)
        frames.append(f.dropna())
    return pd.concat(frames)


def main():
    d = build()
    feats = [c for c in d.columns if c != "target_aqi_t+24"]
    tr, te = d[d.index < "2020-01-01"], d[d.index >= "2020-01-01"]
    model = GradientBoostingRegressor(n_estimators=150, max_depth=3, random_state=0).fit(tr[feats], tr["target_aqi_t+24"])
    pred = model.predict(te[feats])
    y = te["target_aqi_t+24"].values
    metrics = {"train_rows": int(len(tr)), "test_rows": int(len(te)),
               "rmse_model": float(np.sqrt(np.mean((pred - y) ** 2))),
               "rmse_persistence": float(np.sqrt(np.mean((te.aqi_t.values - y) ** 2)))}
    sample = te[feats].sample(min(3000, len(te)), random_state=0)
    sv = shap.TreeExplainer(model).shap_values(sample)
    imp = pd.DataFrame({"feature": feats, "mean_abs_shap": np.abs(sv).mean(axis=0)}).sort_values("mean_abs_shap", ascending=False)
    OUT.mkdir(parents=True, exist_ok=True)
    imp.to_csv(OUT / "feature_importance.csv", index=False)
    with open(OUT / "shap_model_metrics.json", "w") as f:
        json.dump(metrics, f, indent=2)
    shap.summary_plot(sv, sample, show=False)
    plt.tight_layout(); plt.savefig(OUT / "shap_summary.png", dpi=150); plt.close()
    print(metrics)
    print(imp.to_string(index=False))


if __name__ == "__main__":
    main()
