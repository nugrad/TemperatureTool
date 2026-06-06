# City Temperature Mapper

Maps every city in a CSV file to its current real-time temperature. If a city's temperature cannot be fetched, it automatically falls back to the nearest city's temperature.

---

## Project Files

| File | Description |
|---|---|
| `cities.csv` | Input file — list of city names, one per row |
| `city_temperature_mapper.py` | Approach 1 — nearest city via reverse geocoding API |
| `city_temperature_mapper_haversine.py` | Approach 2 — nearest city via Haversine formula |
| `temperature_results.csv` | Output of Approach 1 (auto-generated on run) |
| `temperature_results_haversine.csv` | Output of Approach 2 (auto-generated on run) |

---

## Setup

Install dependencies once:

```bash
pip install requests geopy pandas
```

---

## How to Run

**Approach 1 — Reverse Geocoding:**
```bash
python city_temperature_mapper.py
```

**Approach 2 — Haversine (recommended):**
```bash
python city_temperature_mapper_haversine.py
```

---

## How to Add Cities

Open `cities.csv` and add city names — one per line. No coordinates needed. Everything is fetched automatically.

```
city
Karachi
Lahore
Tokyo
London
```

---

## How It Works

```
cities.csv
    ↓
Geocoding (Nominatim)        — city name → latitude, longitude
    ↓
Temperature fetch (Open-Meteo) — coordinates → current temperature °C
    ↓
Nearest city search           — Haversine distance or reverse geocoding
    ↓
Fallback if temp missing      — use nearest city's temperature
    ↓
temperature_results.csv
```

---

## Output CSV Columns

| Column | Description |
|---|---|
| `city` | City name from input |
| `latitude` | Fetched latitude |
| `longitude` | Fetched longitude |
| `temperature_c` | Current temperature in °C |
| `temp_source` | `direct` or `fallback: <city name>` |
| `nearest_city` | Closest city found |
| `nearest_city_lat` | Nearest city latitude |
| `nearest_city_lon` | Nearest city longitude |
| `nearest_city_distance_km` | Distance to nearest city in km (Haversine only) |
| `timestamp` | When the row was recorded |

---

## APIs Used

| API | Purpose | Cost |
|---|---|---|
| [Nominatim (OpenStreetMap)](https://nominatim.org/) | Geocoding city names → coordinates | Free |
| [Open-Meteo](https://open-meteo.com/) | Fetching real-time temperature | Free |

> **Note:** Nominatim enforces a limit of 1 request per second. With many cities the script will take some time — this is expected behaviour.

---

## Difference Between the Two Approaches

| | Approach 1 (Reverse Geocoding) | Approach 2 (Haversine) |
|---|---|---|
| Nearest city pool | Global — anywhere on Earth | Within your CSV only |
| How nearest is found | API call to Nominatim | Pure math, no API call |
| Extra API calls | Yes — one per city | No |
| Speed | Slower | Faster after geocoding |
| Recommended for | Exploring globally | Defined city sets |