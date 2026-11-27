# Data Sources and Attribution

| Source | Used for | Notes |
|---|---|---|
| **CPCB — Real Time Air Quality Index from various locations** (data.gov.in, resource `3b01bcb8-0b14-4abf-b6f2-c1bfd384ba69`) | Primary live station data (≈ 560 stations, hourly) | Reports the 24-hour average / min / max CPCB **sub-index** per pollutant, station coordinates and update time. Government Open Data License – India. |
| **OpenAQ** (https://openaq.org) | Relay of the same CPCB stations when data.gov.in is unreachable from the server | Hourly concentrations; the platform averages them the CPCB way (24 h; 8 h for O₃ and CO). |
| **CAMS** (Copernicus Atmosphere Monitoring Service) via **Open-Meteo** | Model air quality away from stations; 72-h forecast trajectory | Converted to CPCB AQI from trailing 24-h means. |
| **Open-Meteo weather** | Temperature, humidity, wind, boundary-layer height | Used for weather adjustments and display. |
| **OpenStreetMap / OSRM** | Road routes and turn-by-turn directions | © OpenStreetMap contributors. |
| **Global Energy Monitor** trackers | 826 industrial sources (coal, cement, steel, oil & gas) | Used for the industrial-influence layer. |
| **NASA FIRMS (VIIRS)** | Active fire detections | Display layer. |
| **TomTom Traffic Flow** | Road congestion | Context layer. |
| **WAQI / AQICN** | Nearest-station cross-check | US-EPA scale; shown only, never blended. |
| **CPCB hourly data 2015–2020** (Kaggle compilation, Rao 2020) | Forecast benchmarks only | Real historical observations. |

**Reference standards:** CPCB National Air Quality Index (2014); WHO Global Air Quality
Guidelines (2021); US-EPA Exposure Factors Handbook (2011).
