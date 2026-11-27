"""
Spatial interpolation benchmark on LIVE CPCB data
=================================================
Evaluates how well AQI at an unmonitored location can be predicted from the other
live CPCB stations. Uses only real observations: every hourly snapshot archived in
data/live/archive/*.csv (written by the backend and by ingestion/datagovin_ingest.py).
If the archive is empty, the current live feed is fetched.

Predictors
  * nearest station
  * IDW (p = 2, haversine distance)
  * Ordinary Kriging, PyKrige (spherical variogram fitted automatically, km coordinates)
  * Ordinary Kriging as run by the backend (spherical variogram fitted by WLS on the
    live empirical semivariogram, k <= 10 stations within 150 km)

Protocols
  * leave-one-station-out (LOSO)
  * spatial-block CV: 2 degree x 2 degree blocks withheld in turn
Also reported: bootstrap 95% CI of RMSE differences, Wilcoxon signed-rank tests and the
empirical coverage of the backend kriging 95% interval.

Outputs (data/processed/):
  live_cv_results.csv      one row per station x snapshot x protocol with all predictions
  live_cv_summary.json     metrics per protocol and method, variogram fits, tests

Usage:
    python modeling/interpolation.py                 # all archived snapshots
    python modeling/interpolation.py --latest-only   # most recent snapshot only
"""
import argparse
import json
import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import wilcoxon

warnings.filterwarnings("ignore")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ingestion"))
from datagovin_ingest import load_archive, fetch_live_stations  # noqa: E402

OUT = ROOT / "data" / "processed"
R_EARTH = 6371.0


def haversine(lat1, lon1, lat2, lon2):
    lat1, lon1, lat2, lon2 = map(np.radians, (lat1, lon1, lat2, lon2))
    a = np.sin((lat2 - lat1) / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2
    return 2 * R_EARTH * np.arcsin(np.sqrt(a))


def to_km(lat, lon, lat0=22.0, lon0=80.0):
    """Equirectangular projection around India (adequate for variogram fitting)."""
    x = np.radians(lon - lon0) * R_EARTH * np.cos(np.radians(lat0))
    y = np.radians(lat - lat0) * R_EARTH
    return x, y


# ------------------------------------------------------------- backend-equivalent kriging
def fit_spherical(lat, lon, z, bin_km=10, max_km=300, min_pairs=20):
    D = haversine(lat[:, None], lon[:, None], lat[None, :], lon[None, :])
    G = 0.5 * (z[:, None] - z[None, :]) ** 2
    iu = np.triu_indices(len(z), 1)
    h, g = D[iu], G[iu]
    m = (h > 0) & (h < max_km)
    h, g = h[m], g[m]
    b = (h // bin_km).astype(int)
    bins = []
    for k in np.unique(b):
        sel = b == k
        if sel.sum() >= min_pairs:
            bins.append((h[sel].mean(), g[sel].mean(), sel.sum()))
    bins = np.array(bins)
    best = None
    for a in range(10, 601, 5):
        f = np.where(bins[:, 0] >= a, 1.0, 1.5 * bins[:, 0] / a - 0.5 * (bins[:, 0] / a) ** 3)
        w = bins[:, 2] / np.maximum(bins[:, 1], 1) ** 2
        X = np.column_stack([np.ones_like(f), f])
        W = np.diag(w)
        try:
            c0, c = np.linalg.solve(X.T @ W @ X, X.T @ W @ bins[:, 1])
        except np.linalg.LinAlgError:
            continue
        if c0 < 0:
            c0, c = 0.0, (w * f * bins[:, 1]).sum() / (w * f * f).sum()
        if c < 0:
            c, c0 = 0.0, (w * bins[:, 1]).sum() / w.sum()
        sse = (w * (c0 + c * f - bins[:, 1]) ** 2).sum()
        if best is None or sse < best[3]:
            best = (c0, c, a, sse)
    return {"nugget": float(best[0]), "psill": float(best[1]), "range": float(best[2]),
            "empirical": [{"h": float(x), "gamma": float(y), "n": int(n)} for x, y, n in bins]}


def gamma_sph(h, v):
    h = np.asarray(h, float)
    r = np.where(h >= v["range"], v["nugget"] + v["psill"],
                 v["nugget"] + v["psill"] * (1.5 * h / v["range"] - 0.5 * (h / v["range"]) ** 3))
    return np.where(h <= 0, 0.0, r)


def krige_backend(tlat, tlon, tz, qlat, qlon, v, max_r=150, k=10):
    d = haversine(qlat, qlon, tlat, tlon)
    o = np.argsort(d)
    o = o[d[o] <= max_r][:k]
    if len(o) == 0:
        return None, None
    if d[o[0]] < 0.2:
        return float(tz[o[0]]), 0.0
    n = len(o)
    A = np.zeros((n + 1, n + 1))
    for i in range(n):
        A[i, :n] = gamma_sph(haversine(tlat[o[i]], tlon[o[i]], tlat[o], tlon[o]), v)
        A[i, i] = 1e-6
    A[:n, n] = A[n, :n] = 1.0
    b = np.append(gamma_sph(d[o], v), 1.0)
    try:
        s = np.linalg.solve(A, b)
    except np.linalg.LinAlgError:
        return None, None
    return float(s[:n] @ tz[o]), float(max(0.0, s[n] + s[:n] @ b[:n]))


def idw(tlat, tlon, tz, qlat, qlon, p=2):
    d = np.maximum(haversine(qlat, qlon, tlat, tlon), 0.05)
    w = 1 / d ** p
    return float((w * tz).sum() / w.sum())


def pykrige_predict(tlat, tlon, tz, qlat, qlon):
    from pykrige.ok import OrdinaryKriging
    x, y = to_km(tlat, tlon)
    qx, qy = to_km(np.atleast_1d(qlat), np.atleast_1d(qlon))
    ok = OrdinaryKriging(x, y, tz, variogram_model="spherical", verbose=False, enable_plotting=False)
    z, _ = ok.execute("points", qx, qy)
    return np.asarray(z, float)


# ------------------------------------------------------------- evaluation
def evaluate_snapshot(df, hour):
    lat, lon, z = df.lat.values, df.lon.values, df.aqi.values.astype(float)
    v = fit_spherical(lat, lon, z)
    n = len(z)
    rows = []
    # LOSO
    for i in range(n):
        m = np.arange(n) != i
        d = haversine(lat[i], lon[i], lat[m], lon[m])
        okb, var = krige_backend(lat[m], lon[m], z[m], lat[i], lon[i], v)
        try:
            okp = float(pykrige_predict(lat[m], lon[m], z[m], lat[i], lon[i])[0])
        except Exception:
            okp = np.nan
        iw = idw(lat[m], lon[m], z[m], lat[i], lon[i])
        rows.append({"hour": hour, "protocol": "loso", "station_id": df.station_id.iat[i], "y": z[i],
                     "nearest": z[m][d.argmin()], "idw": iw,
                     "ok_pykrige": okp, "ok_backend": okb if okb is not None else iw,  # server falls back to IDW "ok_backend_sd": np.sqrt(var) if var is not None else np.nan,
                     "nn_dist_km": d.min()})
    # spatial-block CV (2-degree blocks)
    blk = (np.floor(lat / 2) * 1000 + np.floor(lon / 2)).astype(int)
    for b in np.unique(blk):
        te = blk == b
        tr = ~te
        try:
            okp_all = pykrige_predict(lat[tr], lon[tr], z[tr], lat[te], lon[te])
        except Exception:
            okp_all = np.full(te.sum(), np.nan)
        vb = fit_spherical(lat[tr], lon[tr], z[tr])
        for j, i in enumerate(np.where(te)[0]):
            d = haversine(lat[i], lon[i], lat[tr], lon[tr])
            okb, var = krige_backend(lat[tr], lon[tr], z[tr], lat[i], lon[i], vb)
            iw = idw(lat[tr], lon[tr], z[tr], lat[i], lon[i])
            rows.append({"hour": hour, "protocol": "block2deg", "station_id": df.station_id.iat[i], "y": z[i],
                         "nearest": z[tr][d.argmin()], "idw": iw,
                         "ok_pykrige": okp_all[j], "ok_backend": okb if okb is not None else iw, "ok_backend_sd": np.sqrt(var) if var is not None else np.nan,
                         "nn_dist_km": d.min()})
    return pd.DataFrame(rows), v


def metrics(y, p):
    m = ~np.isnan(p)
    y, p = y[m], p[m]
    e = p - y
    return {"n": int(len(y)), "rmse": float(np.sqrt((e ** 2).mean())), "mae": float(np.abs(e).mean()), "bias": float(e.mean()),
            "r2": float(1 - (e ** 2).sum() / ((y - y.mean()) ** 2).sum()), "r": float(np.corrcoef(p, y)[0, 1])}


def summarise(res):
    out = {}
    rng = np.random.default_rng(42)
    methods = ["nearest", "idw", "ok_pykrige", "ok_backend"]
    for proto, g in res.groupby("protocol"):
        y = g.y.values
        s = {m: metrics(y, g[m].values.astype(float)) for m in methods}
        tests = {}
        for m in ["idw", "ok_pykrige", "ok_backend"]:
            for base in ["nearest", "idw"]:
                if m == base:
                    continue
                ok = ~(np.isnan(g[m].values.astype(float)) | np.isnan(g[base].values.astype(float)))
                yy, pm, pb = y[ok], g[m].values[ok].astype(float), g[base].values[ok].astype(float)
                diffs = []
                for _ in range(2000):
                    ix = rng.integers(0, len(yy), len(yy))
                    diffs.append(np.sqrt(((pb[ix] - yy[ix]) ** 2).mean()) - np.sqrt(((pm[ix] - yy[ix]) ** 2).mean()))
                tests[f"{m}_vs_{base}"] = {"rmse_reduction_ci95": [float(np.percentile(diffs, 2.5)), float(np.percentile(diffs, 97.5))],
                                           "wilcoxon_p": float(wilcoxon(np.abs(pb - yy), np.abs(pm - yy)).pvalue),
                                           "share_better": float((np.abs(pm - yy) < np.abs(pb - yy)).mean())}
        sd = g.ok_backend_sd.values.astype(float)
        cov_mask = ~np.isnan(sd) & (g.nn_dist_km.values <= 150) & (sd > 0)
        cover = np.abs(g.y.values[cov_mask] - g.ok_backend.values[cov_mask].astype(float)) <= 1.96 * sd[cov_mask]
        s["tests"] = tests
        s["ok_backend_coverage95"] = float(cover.mean()) if cover.size else None
        out[proto] = s
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--latest-only", action="store_true")
    args = ap.parse_args()
    arch = load_archive()
    if arch.empty:
        print("Archive empty — fetching the live CPCB feed now")
        st = fetch_live_stations()
        arch = pd.DataFrame([{"station_id": s["station_id"], "lat": s["lat"], "lon": s["lon"], "aqi": s["aqi"],
                              "last_update_utc": pd.Timestamp(s["last_update_utc"])} for s in st if s["aqi"] is not None and s["last_update_utc"]])
    arch = arch.dropna(subset=["aqi", "lat", "lon"])
    hours = sorted(arch.last_update_utc.unique())
    if args.latest_only:
        hours = hours[-1:]
    print(f"Evaluating {len(hours)} live CPCB snapshot(s): {[str(h) for h in hours]}")
    all_res, fits = [], {}
    for h in hours:
        snap = arch[arch.last_update_utc == h].drop_duplicates("station_id")
        # merge stations sharing identical coordinates (none expected in the live feed, checked here)
        key = snap.lat.round(5).astype(str) + "_" + snap.lon.round(5).astype(str)
        dup = int(key.duplicated().sum())
        snap = snap.assign(_k=key).groupby("_k", as_index=False).agg(station_id=("station_id", "first"), lat=("lat", "mean"), lon=("lon", "mean"), aqi=("aqi", "mean"))
        res, v = evaluate_snapshot(snap, str(h))
        fits[str(h)] = {"stations": int(len(snap)), "duplicate_coordinates_merged": dup, **{k: v[k] for k in ("nugget", "psill", "range")}}
        all_res.append(res)
        print(f"  {h}: {len(snap)} stations; variogram nugget={v['nugget']:.0f} psill={v['psill']:.0f} range={v['range']:.0f} km")
    res = pd.concat(all_res, ignore_index=True)
    OUT.mkdir(parents=True, exist_ok=True)
    res.to_csv(OUT / "live_cv_results.csv", index=False)
    summary = {"snapshots": fits, "results": summarise(res),
               "observed": {"mean": float(res[res.protocol == "loso"].y.mean()), "sd": float(res[res.protocol == "loso"].y.std()),
                            "min": float(res.y.min()), "max": float(res.y.max())}}
    # empirical variogram of the latest snapshot for plotting
    last = arch[arch.last_update_utc == hours[-1]].drop_duplicates("station_id")
    summary["latest_empirical_variogram"] = fit_spherical(last.lat.values, last.lon.values, last.aqi.values.astype(float))
    with open(OUT / "live_cv_summary.json", "w") as f:
        json.dump(summary, f, indent=2)
    for proto, s in summary["results"].items():
        print(f"\n[{proto}]")
        for m in ["nearest", "idw", "ok_pykrige", "ok_backend"]:
            print(f"  {m:11s} RMSE {s[m]['rmse']:6.2f}  MAE {s[m]['mae']:6.2f}  R2 {s[m]['r2']:.3f}  n={s[m]['n']}")
        print(f"  backend kriging 95% coverage: {s['ok_backend_coverage95']}")
    print(f"\nWrote {OUT/'live_cv_results.csv'} and {OUT/'live_cv_summary.json'}")


if __name__ == "__main__":
    main()
