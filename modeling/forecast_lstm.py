"""
LSTM 24-h-ahead AQI forecaster with a covariate ablation — REAL CPCB hourly data
================================================================================
Data: data/raw/station_hour.csv (CPCB hourly, Kaggle compilation, Rao 2020).
For each of the 12 most complete stations (Oct 2019 – Feb 2020):
  * train: 1 Oct – 31 Dec 2019; test: 1 Jan – 29 Feb 2020 (chronological)
  * input: the previous 24 hours; target: AQI 24 hours ahead
  * variant A: AQI only; variant B: AQI + PM2.5, PM10, NO2, CO, O3 (all observed at time t,
    so there is no target leakage)
  * baseline: persistence (AQI at time t)
Model: 1-layer LSTM (32 hidden units) -> linear head; Adam (lr 1e-3), 30 epochs, MSE loss,
inputs standardised with training-set statistics only.

Output: data/processed/ablation_results.csv
"""
from pathlib import Path

import numpy as np
import pandas as pd
import torch
import torch.nn as nn

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw" / "station_hour.csv"
OUT = ROOT / "data" / "processed" / "ablation_results.csv"
SEQ, HORIZON = 24, 24
COVS = ["PM2.5", "PM10", "NO2", "CO", "O3"]
torch.manual_seed(0)
np.random.seed(0)


class LSTMForecaster(nn.Module):
    def __init__(self, n_features, hidden=32):
        super().__init__()
        self.lstm = nn.LSTM(n_features, hidden, batch_first=True)
        self.head = nn.Linear(hidden, 1)

    def forward(self, x):
        out, _ = self.lstm(x)
        return self.head(out[:, -1, :]).squeeze(-1)


def windows(arr, target):
    X, y, last = [], [], []
    for i in range(SEQ, len(arr) - HORIZON):
        w = arr[i - SEQ:i]
        t = target[i - 1 + HORIZON]
        if np.isnan(w).any() or np.isnan(t):
            continue
        X.append(w); y.append(t); last.append(target[i - 1])
    return np.array(X, np.float32), np.array(y, np.float32), np.array(last, np.float32)


def fit_eval(train, test, cols):
    mu, sd = train[cols].mean().values, train[cols].std().values + 1e-6
    tr = ((train[cols].values - mu) / sd).astype(np.float32)
    te = ((test[cols].values - mu) / sd).astype(np.float32)
    ymu, ysd = train.AQI.mean(), train.AQI.std()
    Xtr, ytr, _ = windows(tr, ((train.AQI.values - ymu) / ysd))
    Xte, yte, last = windows(te, test.AQI.values)
    if len(Xtr) < 200 or len(Xte) < 100:
        return None
    model = LSTMForecaster(len(cols))
    opt = torch.optim.Adam(model.parameters(), lr=1e-3)
    lossf = nn.MSELoss()
    Xt, yt = torch.tensor(Xtr), torch.tensor(ytr, dtype=torch.float32)
    for _ in range(30):
        perm = torch.randperm(len(Xt))
        for b in range(0, len(Xt), 128):
            idx = perm[b:b + 128]
            opt.zero_grad(); loss = lossf(model(Xt[idx]), yt[idx]); loss.backward(); opt.step()
    with torch.no_grad():
        pred = model(torch.tensor(Xte)).numpy() * ysd + ymu
    rmse = lambda p: float(np.sqrt(np.mean((p - yte) ** 2)))
    return rmse(pred), rmse(last), float(np.mean(np.abs(pred - yte)))


def main():
    df = pd.read_csv(RAW, usecols=["StationId", "Datetime", "AQI"] + COVS, parse_dates=["Datetime"])
    df = df[(df.Datetime >= "2019-10-01") & (df.Datetime < "2020-03-01")]
    comp = df.groupby("StationId").apply(lambda g: g[["AQI"] + COVS].notna().all(axis=1).mean()).sort_values(ascending=False)
    rows = []
    for st in comp.index[:12]:
        g = df[df.StationId == st].set_index("Datetime").asfreq("h")
        g[COVS] = g[COVS].interpolate(limit=3)
        train, test = g[g.index < "2020-01-01"], g[g.index >= "2020-01-01"]
        a = fit_eval(train, test, ["AQI"])
        b = fit_eval(train, test, ["AQI"] + COVS)
        if a and b:
            rows.append({"station_id": st, "rmse_aqi_only": round(a[0], 2), "rmse_with_covariates": round(b[0], 2),
                         "rmse_persistence": round(a[1], 2), "delta_rmse_covariates": round(a[0] - b[0], 2),
                         "mae_aqi_only": round(a[2], 2), "mae_with_covariates": round(b[2], 2)})
            print(rows[-1])
    res = pd.DataFrame(rows)
    res.to_csv(OUT, index=False)
    print(f"\nMean RMSE  AQI-only {res.rmse_aqi_only.mean():.2f} | with covariates {res.rmse_with_covariates.mean():.2f} | persistence {res.rmse_persistence.mean():.2f}")
    print(f"Wrote {OUT}")


if __name__ == "__main__":
    main()
