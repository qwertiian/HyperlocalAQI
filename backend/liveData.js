/**
 * Live CPCB station layer
 * ------------------------------------------------------------------
 * Pulls the official CPCB real-time feed published on data.gov.in
 * ("Real time Air Quality Index from various locations",
 *  resource 3b01bcb8-0b14-4abf-b6f2-c1bfd384ba69), which lists, for every
 * reporting CAAQMS station and pollutant, the 24-hour average / min / max
 * CPCB *sub-index* together with the station coordinates and last update.
 *
 * On every refresh this module
 *   1. computes each station's official AQI (max sub-index; CPCB rule: at
 *      least 3 pollutants, one of which must be PM2.5 or PM10),
 *   2. fits a spherical semivariogram to the live AQI field (WLS, Cressie),
 *   3. builds a national Ordinary-Kriging surface,
 *   4. runs a live leave-one-station-out check (nearest / IDW / OK) and
 *      measures the empirical coverage of the kriging 95% interval,
 *   5. archives each new hourly snapshot to data/live/archive/YYYY-MM-DD.csv.
 *
 * No synthetic values are produced anywhere. If the feed is unreachable the
 * last real snapshot on disk is served and flagged as stale.
 */
const fs = require("fs");
const path = require("path");
const https = require("https");

const RESOURCE_ID = "3b01bcb8-0b14-4abf-b6f2-c1bfd384ba69";
const REFRESH_MS = 15 * 60 * 1000;     // CPCB publishes hourly; poll every 15 min
const STALE_HOURS = 3;                  // station excluded if last update older than this

const POLLUTANT_KEYS = { "PM2.5": "pm25", "PM10": "pm10", "NO2": "no2", "SO2": "so2", "CO": "co", "OZONE": "o3", "NH3": "nh3" };

// CPCB NAQI breakpoints: [index_lo, index_hi, conc_lo, conc_hi] (µg/m³; CO in mg/m³)
const BREAKPOINTS = {
  pm25: [[0, 50, 0, 30], [50, 100, 30, 60], [100, 200, 60, 90], [200, 300, 90, 120], [300, 400, 120, 250], [400, 500, 250, 380]],
  pm10: [[0, 50, 0, 50], [50, 100, 50, 100], [100, 200, 100, 250], [200, 300, 250, 350], [300, 400, 350, 430], [400, 500, 430, 510]],
  no2:  [[0, 50, 0, 40], [50, 100, 40, 80], [100, 200, 80, 180], [200, 300, 180, 280], [300, 400, 280, 400], [400, 500, 400, 520]],
  so2:  [[0, 50, 0, 40], [50, 100, 40, 80], [100, 200, 80, 380], [200, 300, 380, 800], [300, 400, 800, 1600], [400, 500, 1600, 2100]],
  co:   [[0, 50, 0, 1], [50, 100, 1, 2], [100, 200, 2, 10], [200, 300, 10, 17], [300, 400, 17, 34], [400, 500, 34, 46]],
  o3:   [[0, 50, 0, 50], [50, 100, 50, 100], [100, 200, 100, 168], [200, 300, 168, 208], [300, 400, 208, 748], [400, 500, 748, 1000]],
  nh3:  [[0, 50, 0, 200], [50, 100, 200, 400], [100, 200, 400, 800], [200, 300, 800, 1200], [300, 400, 1200, 1800], [400, 500, 1800, 2400]],
};

/** concentration -> CPCB sub-index */
function subIndex(pollutant, conc) {
  if (conc == null || isNaN(conc) || conc < 0) return null;
  const bp = BREAKPOINTS[pollutant];
  for (const [ilo, ihi, clo, chi] of bp) {
    if (conc <= chi) return ilo + (ihi - ilo) * (conc - clo) / (chi - clo);
  }
  const [ilo, ihi, clo, chi] = bp[bp.length - 1];
  return Math.min(500, ilo + (ihi - ilo) * (conc - clo) / (chi - clo));
}

/** CPCB sub-index -> concentration (exact inverse of the linear breakpoint map) */
function concFromSubIndex(pollutant, idx) {
  if (idx == null || isNaN(idx)) return null;
  const bp = BREAKPOINTS[pollutant];
  for (const [ilo, ihi, clo, chi] of bp) {
    if (idx <= ihi) return clo + (chi - clo) * (idx - ilo) / (ihi - ilo);
  }
  return bp[bp.length - 1][3];
}

function haversine(lat1, lon1, lat2, lon2) {
  const R = 6371, toR = Math.PI / 180;
  const dLat = (lat2 - lat1) * toR, dLon = (lon2 - lon1) * toR;
  const a = Math.sin(dLat / 2) ** 2 + Math.cos(lat1 * toR) * Math.cos(lat2 * toR) * Math.sin(dLon / 2) ** 2;
  return 2 * R * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
}

function slug(s) {
  return String(s).toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_|_$/g, "").slice(0, 80);
}

/** "27-11-2026 20:00:00" (IST) -> Date */
function parseIst(s) {
  const m = /^(\d{2})-(\d{2})-(\d{4}) (\d{2}):(\d{2}):(\d{2})$/.exec(String(s || "").trim());
  if (!m) return null;
  return new Date(Date.UTC(+m[3], +m[2] - 1, +m[1], +m[4] - 5, +m[5] - 30, +m[6]));
}

function getJson(url, timeoutMs = 45000) {
  return new Promise((resolve, reject) => {
    const req = https.get(url, { headers: { "User-Agent": "HyperlocalAQI/2.0" } }, (res) => {
      let body = "";
      res.on("data", (c) => (body += c));
      res.on("end", () => {
        if (res.statusCode !== 200) return reject(new Error(`HTTP ${res.statusCode}`));
        try { resolve(JSON.parse(body)); } catch (e) { reject(e); }
      });
    });
    req.setTimeout(timeoutMs, () => req.destroy(new Error("timeout")));
    req.on("error", reject);
  });
}

/** Download the full feed in pages of 1000 records, retrying each page up to 3 times. */
async function fetchAllRecords(key, page = 1000) {
  const out = [];
  let offset = 0, total = null;
  while (total == null || offset < total) {
    const url = `https://api.data.gov.in/resource/${RESOURCE_ID}?api-key=${encodeURIComponent(key)}&format=json&limit=${page}&offset=${offset}`;
    let json = null, lastErr = null;
    for (let attempt = 0; attempt < 3 && !json; attempt++) {
      try { json = await getJson(url, 30000); } catch (e) {
        lastErr = e;
        if (/ECONNREFUSED|EHOSTUNREACH|ENETUNREACH|ENOTFOUND/.test(e.message)) break; // blocked network: retrying won't help
        await new Promise((r) => setTimeout(r, 3000 * (attempt + 1)));
      }
    }
    if (!json) throw lastErr || new Error("feed unavailable");
    const batch = json.records || [];
    total = Number(json.total || batch.length);
    out.push(...batch);
    if (!batch.length) break;
    offset += batch.length;
  }
  return out;
}

// ------------------------------------------------------------------ feed parsing
function parseCpcbRecords(records) {
  const byStation = new Map();
  for (const r of records) {
    const key = POLLUTANT_KEYS[r.pollutant_id];
    if (!key) continue;
    const name = r.station;
    if (!byStation.has(name)) {
      byStation.set(name, {
        station_id: "cpcb_" + slug(name),
        name,
        city: r.city,
        state: r.state,
        lat: parseFloat(r.latitude),
        lon: parseFloat(r.longitude),
        lastUpdateRaw: r.last_update,
        subIndex: {}, subIndexMin: {}, subIndexMax: {},
      });
    }
    const st = byStation.get(name);
    const num = (v) => (v === "NA" || v === "" || v == null || isNaN(+v)) ? null : +v;
    const avg = num(r.avg_value);
    if (avg != null) {
      st.subIndex[key] = avg;
      st.subIndexMin[key] = num(r.min_value);
      st.subIndexMax[key] = num(r.max_value);
    }
  }

  const stations = [];
  for (const st of byStation.values()) {
    if (isNaN(st.lat) || isNaN(st.lon)) continue;
    const valid = Object.entries(st.subIndex).filter(([, v]) => v != null);
    const hasPm = st.subIndex.pm25 != null || st.subIndex.pm10 != null;
    const lastUpdate = parseIst(st.lastUpdateRaw);
    let aqi = null, dominant = null;
    if (valid.length >= 3 && hasPm) {
      for (const [k, v] of valid) if (aqi == null || v > aqi) { aqi = v; dominant = k; }
      aqi = Math.round(aqi);
    }
    const conc = {};
    for (const k of ["pm25", "pm10", "no2", "so2", "co", "o3", "nh3"]) {
      const c = concFromSubIndex(k, st.subIndex[k]);
      conc[k] = c == null ? null : Number(c.toFixed(k === "co" ? 2 : 1));
    }
    const dayMax = dominant ? st.subIndexMax[dominant] : null;
    const dayMin = dominant ? st.subIndexMin[dominant] : null;
    stations.push({
      station_id: st.station_id,
      name: st.name,
      city: st.city,
      state: st.state,
      lat: st.lat,
      lon: st.lon,
      value: aqi,                 // official CPCB AQI (24-h averaged sub-indices)
      aqi,
      dominantPollutant: dominant,
      pollutantsReported: valid.length,
      subIndex: st.subIndex,
      dominantMin: dayMin,
      dominantMax: dayMax,
      concentrations: conc,       // derived by inverting CPCB breakpoints
      lastUpdate: lastUpdate ? lastUpdate.toISOString() : null,
      lastUpdateIst: st.lastUpdateRaw,
      source: "CPCB CAAQMS via data.gov.in (real-time)",
    });
  }
  return stations;
}

// ------------------------------------------------------------------ fallback source: OpenAQ relay of CPCB
// data.gov.in (NIC) refuses connections from many non-Indian hosts (e.g. overseas cloud servers).
// OpenAQ relays the same CPCB CAAQMS stations worldwide. It provides hourly concentrations, so the
// server keeps a rolling buffer per station and averages it the CPCB way (24 h; 8 h for O3 and CO).
const OPENAQ_PARAMS = [
  { id: 2, key: "pm25", toCpcb: (v) => v },            // µg/m³
  { id: 1, key: "pm10", toCpcb: (v) => v },            // µg/m³
  { id: 3, key: "o3", toCpcb: (v) => v },              // µg/m³
  { id: 15, key: "no2", toCpcb: (v) => v * 1.88 },     // ppb → µg/m³ (25 °C, 1 atm)
  { id: 101, key: "so2", toCpcb: (v) => v * 2.62 },    // ppb → µg/m³
  { id: 102, key: "co", toCpcb: (v) => v * 0.001145 }, // ppb → mg/m³
];
const AVG_HOURS = { pm25: 24, pm10: 24, no2: 24, so2: 24, nh3: 24, o3: 8, co: 8 };
const OFFICIAL_PROVIDERS = new Set(["CPCB", "caaqm", "data.gov.in"]);
const oaq = { locations: null, locationsAt: 0, buffer: {} }; // buffer[locId][param] = Map(isoHour -> value)

function getJsonWithHeaders(url, headers, timeoutMs = 30000) {
  return new Promise((resolve, reject) => {
    const req = https.get(url, { headers: { "User-Agent": "HyperlocalAQI/2.0", ...headers } }, (res) => {
      let body = "";
      res.on("data", (c) => (body += c));
      res.on("end", () => {
        if (res.statusCode !== 200) return reject(new Error(`OpenAQ HTTP ${res.statusCode}`));
        try { resolve({ json: JSON.parse(body), remaining: Number(res.headers["x-ratelimit-remaining"]), reset: Number(res.headers["x-ratelimit-reset"]) }); } catch (e) { reject(e); }
      });
    });
    req.setTimeout(timeoutMs, () => req.destroy(new Error("OpenAQ timeout")));
    req.on("error", reject);
  });
}

async function openaqGet(path, key) {
  const r = await getJsonWithHeaders(`https://api.openaq.org${path}`, { "X-API-Key": key });
  // stay well inside the free-tier limit (60 requests / minute)
  const wait = r.remaining != null && r.remaining < 5 ? (r.reset + 1) * 1000 : 1100;
  await new Promise((res) => setTimeout(res, wait));
  return r.json;
}

async function fetchOpenAQStations(key) {
  const now = Date.now();
  if (!oaq.locations || now - oaq.locationsAt > 6 * 3600 * 1000) {
    const js = await openaqGet("/v3/locations?countries_id=9&limit=1000", key);
    const locs = {};
    for (const l of js.results || []) {
      const provider = (l.provider || {}).name;
      if (!OFFICIAL_PROVIDERS.has(provider) || !l.coordinates) continue;
      const name = l.name || `OpenAQ ${l.id}`;
      const m = /,\s*([^,]+?)\s*-\s*[A-Z][A-Za-z.]*\s*$/.exec(name);
      locs[l.id] = { name, city: l.locality || (m ? m[1] : "India"), lat: l.coordinates.latitude, lon: l.coordinates.longitude, provider };
    }
    oaq.locations = locs; oaq.locationsAt = now;
  }
  const cutoff = now - STALE_HOURS * 3600 * 1000;
  for (const p of OPENAQ_PARAMS) {
    for (let page = 1; page <= 40; page++) {
      const js = await openaqGet(`/v3/parameters/${p.id}/latest?limit=1000&page=${page}`, key);
      const rows = js.results || [];
      for (const r of rows) {
        if (!oaq.locations[r.locationsId] || r.value == null || r.value < 0) continue;
        const t = Date.parse((r.datetime || {}).utc);
        if (!t || t < cutoff) continue;
        const hour = new Date(Math.floor(t / 3.6e6) * 3.6e6).toISOString();
        const b = (oaq.buffer[r.locationsId] = oaq.buffer[r.locationsId] || {});
        (b[p.key] = b[p.key] || new Map()).set(hour, p.toCpcb(r.value));
      }
      if (rows.length < 1000) break;
    }
  }
  // build station objects in the same shape as the data.gov.in parser
  const stations = [];
  for (const [id, loc] of Object.entries(oaq.locations)) {
    const b = oaq.buffer[id];
    if (!b) continue;
    const subIdx = {}, subMin = {}, subMax = {}, conc = {}, hoursUsed = {};
    let last = 0;
    for (const [k, series] of Object.entries(b)) {
      for (const h of [...series.keys()]) if (now - Date.parse(h) > 24 * 3600 * 1000) series.delete(h); // keep 24 h
      const win = [...series.entries()].filter(([h]) => now - Date.parse(h) <= AVG_HOURS[k] * 3600 * 1000);
      if (!win.length) continue;
      const vals = win.map(([, v]) => v);
      const mean = vals.reduce((a, c) => a + c, 0) / vals.length;
      subIdx[k] = Math.round(subIndex(k, mean));
      subMin[k] = Math.round(subIndex(k, Math.min(...vals)));
      subMax[k] = Math.round(subIndex(k, Math.max(...vals)));
      conc[k] = Number(mean.toFixed(k === "co" ? 2 : 1));
      hoursUsed[k] = vals.length;
      last = Math.max(last, ...win.map(([h]) => Date.parse(h)));
    }
    const valid = Object.entries(subIdx).filter(([, v]) => v != null && !isNaN(v));
    if (!valid.length) continue;
    const hasPm = subIdx.pm25 != null || subIdx.pm10 != null;
    let aqi = null, dominant = null;
    if (valid.length >= 3 && hasPm) for (const [k, v] of valid) if (aqi == null || v > aqi) { aqi = v; dominant = k; }
    const lu = new Date(last + 3.6e6); // OpenAQ stamps the start of the hour
    stations.push({
      station_id: "cpcb_" + slug(loc.name), name: loc.name, city: loc.city, state: null, lat: loc.lat, lon: loc.lon,
      value: aqi, aqi, dominantPollutant: dominant, pollutantsReported: valid.length,
      subIndex: subIdx, dominantMin: dominant ? subMin[dominant] : null, dominantMax: dominant ? subMax[dominant] : null,
      concentrations: conc, averagingHours: hoursUsed,
      lastUpdate: lu.toISOString(),
      lastUpdateIst: lu.toLocaleString("en-GB", { timeZone: "Asia/Kolkata", hour12: false }).replace(",", ""),
      source: "CPCB CAAQMS via OpenAQ relay (hourly values, rolling CPCB averaging)",
    });
  }
  return stations;
}

// ------------------------------------------------------------------ geostatistics
const DEFAULT_VARIOGRAM = { model: "spherical", nugget: 400, psill: 2000, range: 150, fitted: false, note: "default until first live fit" };
let VARIOGRAM = { ...DEFAULT_VARIOGRAM };

function sphericalGamma(h, v = VARIOGRAM) {
  if (h <= 0) return 0;
  if (h >= v.range) return v.nugget + v.psill;
  const r = h / v.range;
  return v.nugget + v.psill * (1.5 * r - 0.5 * r * r * r);
}

/** Empirical semivariogram (10-km bins up to 300 km) + weighted-least-squares spherical fit. */
function fitVariogram(stations) {
  const pts = stations.filter((s) => s.value != null);
  const BIN = 10, MAXH = 300, nb = MAXH / BIN;
  const sum = new Array(nb).fill(0), cnt = new Array(nb).fill(0), hsum = new Array(nb).fill(0);
  for (let i = 0; i < pts.length; i++) {
    for (let j = i + 1; j < pts.length; j++) {
      const h = haversine(pts[i].lat, pts[i].lon, pts[j].lat, pts[j].lon);
      if (h <= 0 || h >= MAXH) continue;
      const b = Math.floor(h / BIN);
      const d = pts[i].value - pts[j].value;
      sum[b] += 0.5 * d * d; cnt[b] += 1; hsum[b] += h;
    }
  }
  const bins = [];
  for (let b = 0; b < nb; b++) if (cnt[b] >= 20) bins.push({ h: hsum[b] / cnt[b], gamma: sum[b] / cnt[b], n: cnt[b] });
  if (bins.length < 4) return { ...DEFAULT_VARIOGRAM, empirical: bins };

  // For a fixed range the model is linear in (nugget, psill): solve WLS in closed form, grid-search the range.
  let best = null;
  for (let a = 10; a <= 600; a += 5) {
    let Sww = 0, Swf = 0, Swff = 0, Swg = 0, Swfg = 0;
    for (const { h, gamma, n } of bins) {
      const f = h >= a ? 1 : 1.5 * h / a - 0.5 * (h / a) ** 3;
      const w = n / Math.max(gamma, 1) ** 2;       // Cressie (1985) weights use model γ; empirical γ is the usual proxy
      Sww += w; Swf += w * f; Swff += w * f * f; Swg += w * gamma; Swfg += w * f * gamma;
    }
    const det = Sww * Swff - Swf * Swf;
    if (Math.abs(det) < 1e-12) continue;
    let c0 = (Swg * Swff - Swf * Swfg) / det;
    let c = (Sww * Swfg - Swf * Swg) / det;
    if (c0 < 0) { c0 = 0; c = Swfg / Swff; }
    if (c < 0) { c = 0; c0 = Swg / Sww; }
    let sse = 0;
    for (const { h, gamma, n } of bins) {
      const f = h >= a ? 1 : 1.5 * h / a - 0.5 * (h / a) ** 3;
      const w = n / Math.max(gamma, 1) ** 2;
      sse += w * (c0 + c * f - gamma) ** 2;
    }
    if (!best || sse < best.sse) best = { nugget: c0, psill: c, range: a, sse };
  }
  return {
    model: "spherical",
    nugget: Number(best.nugget.toFixed(1)),
    psill: Number(best.psill.toFixed(1)),
    range: best.range,
    fitted: true,
    pairsUsed: bins.reduce((s, b) => s + b.n, 0),
    empirical: bins.map((b) => ({ h: Number(b.h.toFixed(1)), gamma: Number(b.gamma.toFixed(1)), n: b.n })),
  };
}

function solve(A, b) {
  const n = b.length, M = A.map((r, i) => [...r, b[i]]);
  for (let i = 0; i < n; i++) {
    let p = i;
    for (let k = i + 1; k < n; k++) if (Math.abs(M[k][i]) > Math.abs(M[p][i])) p = k;
    [M[i], M[p]] = [M[p], M[i]];
    if (Math.abs(M[i][i]) < 1e-12) return null;
    for (let k = i + 1; k < n; k++) { const c = M[k][i] / M[i][i]; for (let j = i; j <= n; j++) M[k][j] -= c * M[i][j]; }
  }
  const x = new Array(n).fill(0);
  for (let i = n - 1; i >= 0; i--) { let s = M[i][n]; for (let j = i + 1; j < n; j++) s -= M[i][j] * x[j]; x[i] = s / M[i][i]; }
  return x;
}

/** Ordinary kriging with the current (live-fitted) variogram. Returns {z, variance, k, weights} or null. */
function krige(lat, lon, stations, maxRadius = 150, maxK = 10, v = VARIOGRAM) {
  const cand = [];
  for (const s of stations) {
    if (s.value == null) continue;
    const d = s.dist != null ? s.dist : haversine(lat, lon, s.lat, s.lon);
    if (d <= maxRadius) cand.push({ s, d });
  }
  cand.sort((a, b) => a.d - b.d);
  if (!cand.length) return null;
  if (cand[0].d < 0.2) return { z: cand[0].s.value, variance: 0, k: 1, weights: [{ s: cand[0].s, d: cand[0].d, w: 1 }], exact: true };
  const pts = cand.slice(0, maxK), k = pts.length, N = k + 1;
  const A = Array.from({ length: N }, () => new Array(N).fill(0)), b = new Array(N).fill(0);
  for (let i = 0; i < k; i++) {
    for (let j = 0; j < k; j++) {
      A[i][j] = i === j ? 1e-6 : sphericalGamma(haversine(pts[i].s.lat, pts[i].s.lon, pts[j].s.lat, pts[j].s.lon), v);
    }
    A[i][k] = A[k][i] = 1; b[i] = sphericalGamma(pts[i].d, v);
  }
  b[k] = 1;
  const sol = solve(A, b);
  if (!sol) return null;
  let z = 0, variance = sol[k];
  for (let i = 0; i < k; i++) { z += sol[i] * pts[i].s.value; variance += sol[i] * b[i]; }
  return { z, variance: Math.max(0, variance), k, weights: pts.map((p, i) => ({ s: p.s, d: p.d, w: sol[i] })) };
}

function idwEstimate(lat, lon, stations, p = 2) {
  let sw = 0, sz = 0;
  for (const s of stations) {
    if (s.value == null) continue;
    const d = Math.max(haversine(lat, lon, s.lat, s.lon), 0.05);
    const w = 1 / d ** p; sw += w; sz += w * s.value;
  }
  return sw ? sz / sw : null;
}

/** Live leave-one-station-out validation of nearest / IDW / OK on the current snapshot. */
function liveCrossValidation(stations) {
  const pts = stations.filter((s) => s.value != null);
  const rows = [];
  for (let i = 0; i < pts.length; i++) {
    const t = pts[i];
    const train = pts.filter((_, j) => j !== i);
    let nn = null, nd = Infinity;
    for (const s of train) { const d = haversine(t.lat, t.lon, s.lat, s.lon); if (d < nd) { nd = d; nn = s.value; } }
    const idw = idwEstimate(t.lat, t.lon, train);
    const ok = krige(t.lat, t.lon, train);
    rows.push({ y: t.value, nn, idw, ok: ok ? ok.z : idw, sd: ok ? Math.sqrt(ok.variance) : null, nd });
  }
  const metric = (key) => {
    const e = rows.map((r) => r[key] - r.y);
    const ybar = rows.reduce((s, r) => s + r.y, 0) / rows.length;
    const sse = e.reduce((s, x) => s + x * x, 0), sst = rows.reduce((s, r) => s + (r.y - ybar) ** 2, 0);
    return { rmse: Number(Math.sqrt(sse / e.length).toFixed(2)), mae: Number((e.reduce((s, x) => s + Math.abs(x), 0) / e.length).toFixed(2)),
             bias: Number((e.reduce((s, x) => s + x, 0) / e.length).toFixed(2)), r2: Number((1 - sse / sst).toFixed(3)) };
  };
  const withSd = rows.filter((r) => r.sd != null && r.nd <= 150);
  const covered = withSd.filter((r) => Math.abs(r.y - r.ok) <= 1.96 * r.sd).length;
  return {
    n: rows.length,
    nearest: metric("nn"), idw: metric("idw"), ordinaryKriging: metric("ok"),
    krigingCoverage95: withSd.length ? Number((covered / withSd.length).toFixed(3)) : null,
    medianNearestNeighbourKm: Number(rows.map((r) => r.nd).sort((a, b) => a - b)[Math.floor(rows.length / 2)].toFixed(1)),
  };
}

/** Kriging surface on a 60×60 lattice over the station bounding box, cells within 0.9° of a station. */
function buildGrid(stations) {
  const pts = stations.filter((s) => s.value != null);
  if (!pts.length) return [];
  const lats = pts.map((s) => s.lat), lons = pts.map((s) => s.lon);
  const la0 = Math.min(...lats) - 0.02, la1 = Math.max(...lats) + 0.02, lo0 = Math.min(...lons) - 0.02, lo1 = Math.max(...lons) + 0.02;
  const n = 60, cells = [];
  for (let i = 0; i < n; i++) for (let j = 0; j < n; j++) {
    const lat = la0 + (la1 - la0) * (i + 0.5) / n, lon = lo0 + (lo1 - lo0) * (j + 0.5) / n;
    let near = false;
    for (const s of pts) if (Math.abs(s.lat - lat) < 0.9 && Math.abs(s.lon - lon) < 0.9 && Math.hypot(s.lat - lat, s.lon - lon) < 0.9) { near = true; break; }
    if (!near) continue;
    const ok = krige(lat, lon, pts);
    const z = ok ? ok.z : idwEstimate(lat, lon, pts);
    if (z != null) cells.push({ lat: Number(lat.toFixed(4)), lon: Number(lon.toFixed(4)), aqi: Math.round(z), sd: ok ? Number(Math.sqrt(ok.variance).toFixed(1)) : null });
  }
  return cells;
}

// ------------------------------------------------------------------ state & refresh loop
const state = {
  stations: [],          // all parsed stations (incl. stale / invalid)
  active: [],            // fresh stations with a valid AQI → used for interpolation
  previousCityMeans: {}, // for real ticker change
  cityMeans: {},
  grid: [],
  cv: null,
  fetchedAt: null,
  feedUpdatedAt: null,
  source: "none",
  stale: true,
  error: null,
  refreshing: false,
  sourceLabel: null,
  knownStations: null,
  primaryBlockedUntil: 0,
};

let DATA_DIR = null, ARCHIVE_DIR = null, SNAPSHOT_FILE = null;

function cityMeans(stations) {
  const g = {};
  for (const s of stations) { if (s.value == null) continue; (g[s.city] = g[s.city] || []).push(s.value); }
  const out = {};
  for (const [c, v] of Object.entries(g)) out[c] = { aqi: Math.round(v.reduce((a, b) => a + b, 0) / v.length), n: v.length };
  return out;
}

function archiveSnapshot(stations, suffix = "") {
  try {
    const fresh = stations.filter((s) => s.lastUpdate);
    if (!fresh.length) return;
    const latest = fresh.map((s) => s.lastUpdate).sort().pop();
    const day = latest.slice(0, 10);
    const file = path.join(ARCHIVE_DIR, `${day}${suffix}.csv`);  // OpenAQ-relay rows kept separate from official feed rows
    const marker = path.join(ARCHIVE_DIR, `.last_archived${suffix}`);
    const last = fs.existsSync(marker) ? fs.readFileSync(marker, "utf8").trim() : "";
    if (last === latest) return; // this hour already archived
    const header = "station_id,name,city,state,lat,lon,last_update_utc,aqi,dominant,pm25_si,pm10_si,no2_si,so2_si,co_si,o3_si,nh3_si\n";
    const esc = (v) => (v == null ? "" : /[",\n]/.test(String(v)) ? `"${String(v).replace(/"/g, '""')}"` : v);
    const lines = fresh.map((s) => [s.station_id, s.name, s.city, s.state, s.lat, s.lon, s.lastUpdate, s.aqi, s.dominantPollutant,
      s.subIndex.pm25, s.subIndex.pm10, s.subIndex.no2, s.subIndex.so2, s.subIndex.co, s.subIndex.o3, s.subIndex.nh3].map(esc).join(","));
    if (!fs.existsSync(file)) fs.writeFileSync(file, header);
    fs.appendFileSync(file, lines.join("\n") + "\n");
    fs.writeFileSync(marker, latest);
  } catch (e) { console.warn("[live] archive failed:", e.message); }
}

function rememberNetwork(stations) {
  if (!stations.some((s) => s.state)) return; // only official data.gov.in snapshots carry the state field
  state.knownStations = new Map(stations.map((s) => [s.station_id, { lat: s.lat, lon: s.lon }]));
}

function applySnapshot(stations, source, fetchedAt) {
  rememberNetwork(stations);
  const now = Date.now();
  for (const s of stations) {
    s.ageHours = s.lastUpdate ? Number(((now - Date.parse(s.lastUpdate)) / 3.6e6).toFixed(1)) : null;
    s.isStale = s.ageHours == null || s.ageHours > STALE_HOURS;
  }
  let active = stations.filter((s) => s.value != null && !s.isStale);
  if (!active.length) active = stations.filter((s) => s.value != null); // everything stale → still use last real values, flagged
  const newFeedTime = stations.map((s) => s.lastUpdate).filter(Boolean).sort().pop() || null;
  // Roll the "previous" city means only when CPCB has published a new hour (real hour-on-hour change)
  if (newFeedTime && newFeedTime !== state.feedUpdatedAt && Object.keys(state.cityMeans).length) state.previousCityMeans = state.cityMeans;
  state.stations = stations;
  state.active = active;
  state.cityMeans = cityMeans(active);
  VARIOGRAM = fitVariogram(active);
  state.grid = buildGrid(active);
  state.cv = liveCrossValidation(active);
  state.fetchedAt = fetchedAt;
  state.feedUpdatedAt = newFeedTime;
  state.source = source;
  state.stale = source !== "live" || !stations.some((s) => !s.isStale);
}

async function refresh() {
  if (state.refreshing) return;
  state.refreshing = true;
  const key = process.env.DATA_GOV_IN_API_KEY;
  const oaqKey = process.env.OPENAQ_API_KEY;
  let stations = null, label = null, errors = [];
  try {
    if (!key) throw new Error("DATA_GOV_IN_API_KEY is not set");
    if (state.primaryBlockedUntil && Date.now() < state.primaryBlockedUntil) throw new Error("not reachable from this server (rechecking hourly)");
    const records = await fetchAllRecords(key);
    if (!records.length) throw new Error("feed returned no records");
    stations = parseCpcbRecords(records);
    label = "CPCB real-time feed (data.gov.in)";
  } catch (e) {
    errors.push(`data.gov.in: ${e.message}`);
    if (/ECONNREFUSED|EHOSTUNREACH|ENETUNREACH|ENOTFOUND/.test(e.message)) state.primaryBlockedUntil = Date.now() + 60 * 60 * 1000;
    // Fallback: the same CPCB stations relayed by OpenAQ (reachable from servers outside India)
    if (oaqKey) {
      try {
        stations = await fetchOpenAQStations(oaqKey);
        if (!stations.filter((s) => s.aqi != null).length) throw new Error("no fresh CPCB stations");
        label = "CPCB stations via OpenAQ relay";
      } catch (e2) { errors.push(`OpenAQ: ${e2.message}`); stations = null; }
    }
  }
  try {
    if (!stations) throw new Error(errors.join(" | "));
    const newFeed = stations.map((s) => s.lastUpdate).filter(Boolean).sort().pop();
    if (state.source === "live" && /data\.gov\.in/.test(state.sourceLabel || "") && state.feedUpdatedAt && newFeed && newFeed <= state.feedUpdatedAt) {
      state.error = `kept fresher official feed (${state.feedUpdatedAt}); fallback data were older (${newFeed})`;
      return;
    }
    applySnapshot(stations, "live", new Date().toISOString());
    state.sourceLabel = label;
    state.error = errors.length ? `primary feed unavailable (${errors.join(" | ")}); using ${label}` : null;
    try { fs.writeFileSync(SNAPSHOT_FILE, JSON.stringify({ fetchedAt: state.fetchedAt, sourceLabel: label, stations }, null, 0)); } catch (e) {}
    archiveSnapshot(stations, /OpenAQ/.test(label) ? ".openaq" : "");
    console.log(`[live] ${label}: ${stations.length} stations (${state.active.length} active), feed time ${state.feedUpdatedAt}; variogram nugget=${VARIOGRAM.nugget} psill=${VARIOGRAM.psill} range=${VARIOGRAM.range}km; LOSO RMSE OK=${state.cv.ordinaryKriging.rmse} IDW=${state.cv.idw.rmse} NN=${state.cv.nearest.rmse}`);
  } catch (e) {
    state.error = e.message;
    console.warn("[live] refresh failed:", e.message);
    if (!state.stations.length) loadSnapshotFromDisk();
  } finally {
    state.refreshing = false;
  }
}

function loadSnapshotFromDisk() {
  const candidates = [SNAPSHOT_FILE, path.join(DATA_DIR, "last_known_snapshot.json")];
  for (const f of candidates) {
    try {
      if (!fs.existsSync(f)) continue;
      const snap = JSON.parse(fs.readFileSync(f, "utf8"));
      if (snap.stations && snap.stations.length) {
        applySnapshot(snap.stations, "snapshot", snap.fetchedAt);
        state.sourceLabel = `last saved snapshot (${snap.sourceLabel || "CPCB real-time feed"})`;
        console.warn(`[live] serving last real snapshot from ${snap.fetchedAt} (${path.basename(f)})`);
        return;
      }
    } catch (e) {}
  }
}

/** Official CPCB records relayed by a visitor's browser; validated before use. */
let lastRelayAt = 0;
function ingestRelayedRecords(records) {
  if (!Array.isArray(records) || records.length < 1000) return { accepted: false, reason: "too few records" };
  if (Date.now() - lastRelayAt < 60 * 1000) return { accepted: false, reason: "a relay was just applied" };
  const required = ["station", "latitude", "longitude", "pollutant_id", "avg_value", "last_update"];
  if (!records.every((r) => r && required.every((k) => k in r))) return { accepted: false, reason: "malformed records" };
  const stations = parseCpcbRecords(records);
  const valid = stations.filter((s) => s.aqi != null);
  if (valid.length < 300) return { accepted: false, reason: "too few valid stations" };
  if (valid.some((s) => s.aqi < 0 || s.aqi > 500)) return { accepted: false, reason: "AQI out of range" };
  const feed = stations.map((s) => s.lastUpdate).filter(Boolean).sort().pop();
  const ageH = (Date.now() - Date.parse(feed)) / 3.6e6;
  if (!feed || ageH < -0.25 || ageH > STALE_HOURS) return { accepted: false, reason: "feed time not current" };
  if (state.feedUpdatedAt && feed <= state.feedUpdatedAt && /data\.gov\.in/.test(state.sourceLabel || "")) return { accepted: false, reason: "not newer than current data", feedUpdatedAt: state.feedUpdatedAt };
  const known = state.knownStations;
  if (known && known.size > 100) {
    const matched = stations.filter((s) => { const k = known.get(s.station_id); return k && Math.abs(k.lat - s.lat) < 0.01 && Math.abs(k.lon - s.lon) < 0.01; }).length;
    if (matched / stations.length < 0.7) return { accepted: false, reason: "stations do not match the CPCB network" };
  }
  applySnapshot(stations, "live", new Date().toISOString());
  state.sourceLabel = "CPCB real-time feed (data.gov.in, relayed by browser)";
  state.error = null;
  lastRelayAt = Date.now();
  try { fs.writeFileSync(SNAPSHOT_FILE, JSON.stringify({ fetchedAt: state.fetchedAt, sourceLabel: state.sourceLabel, stations }, null, 0)); } catch (e) {}
  archiveSnapshot(stations, "");
  console.log(`[live] relayed official feed accepted: ${stations.length} stations, feed time ${state.feedUpdatedAt}`);
  return { accepted: true, feedUpdatedAt: state.feedUpdatedAt, stationsActive: state.active.length };
}

let started = false;
function start(dataDir) {
  if (started) return;
  started = true;
  DATA_DIR = path.join(dataDir, "live");
  ARCHIVE_DIR = path.join(DATA_DIR, "archive");
  SNAPSHOT_FILE = path.join(DATA_DIR, "latest_snapshot.json");
  fs.mkdirSync(ARCHIVE_DIR, { recursive: true });
  loadSnapshotFromDisk();          // instant start with the last real snapshot (if any)
  refresh();                       // then fetch live
  setInterval(refresh, REFRESH_MS).unref();
}

async function ensureReady(timeoutMs = 20000) {
  const t0 = Date.now();
  while (!state.active.length && Date.now() - t0 < timeoutMs) await new Promise((r) => setTimeout(r, 250));
  return state.active.length > 0;
}

function status() {
  return {
    source: state.source,
    sourceLabel: state.sourceLabel || null,
    stale: state.stale,
    error: state.error,
    fetchedAt: state.fetchedAt,
    feedUpdatedAt: state.feedUpdatedAt,
    stationsReported: state.stations.length,
    stationsActive: state.active.length,
    stationsStaleOrInvalid: state.stations.length - state.active.length,
    refreshMinutes: REFRESH_MS / 60000,
    staleAfterHours: STALE_HOURS,
    variogram: { ...VARIOGRAM, empirical: undefined },
    empiricalVariogram: VARIOGRAM.empirical || [],
    liveCrossValidation: state.cv,
    gridCells: state.grid.length,
    feed: `data.gov.in resource ${RESOURCE_ID} (CPCB real-time AQI)`,
  };
}

module.exports = {
  start, refresh, ensureReady, status, ingestRelayedRecords,
  getStations: () => state.active,
  getAllStations: () => state.stations,
  getGrid: () => state.grid,
  getCityMeans: () => state.cityMeans,
  getPreviousCityMeans: () => state.previousCityMeans,
  getVariogram: () => VARIOGRAM,
  sphericalGamma, krige, idwEstimate, fitVariogram, liveCrossValidation, parseCpcbRecords,
  subIndex, concFromSubIndex, BREAKPOINTS, haversine,
};
