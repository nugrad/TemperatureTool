"""
city_temperature_mapper.py
==========================
Processes every city in cities.csv in a single run.

Per-city pipeline:
  1. Read city name from CSV
  2. Geocode city name → latitude, longitude      (Nominatim / OpenStreetMap)
  3. Fetch current temperature at those coords    (Open-Meteo)
  4. Reverse geocode coords → find globally       (Nominatim reverse geocoding)
     nearest real city (not limited to CSV)
  5. If temperature fetch failed → fetch temp     (Open-Meteo, fallback coords)
     from nearest city's coordinates
  6. Append result row to output CSV

cities.csv format — single column, no coordinates:
    city
    Karachi
    Lahore
    Dhaka
    ...

Dependencies:
    pip install requests geopy pandas
"""

import math
import csv
import os
import time
from datetime import datetime

import pandas as pd
import requests
from geopy.geocoders import Nominatim
from geopy.exc import GeocoderTimedOut, GeocoderUnavailable


# ─────────────────────────────────────────────
# CONFIGURATION
# ─────────────────────────────────────────────

# Input CSV — one column: city (names only, no coordinates)
INPUT_CSV_PATH = "cities.csv"

# Output CSV — written fresh every run (overwrite mode)
OUTPUT_CSV_PATH = "temperature_results_v2_revgeoencod" ".csv"

# Nominatim requires a descriptive user-agent per OSM usage policy
NOMINATIM_USER_AGENT = "city_temp_mapper_v1"

# Open-Meteo — free weather API, no key needed
OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"

# Timeout for all external HTTP calls
REQUEST_TIMEOUT = 10

# Nominatim rate limit: max 1 request/second — enforced by OSM policy
# We use 1.1s to stay safely under the limit
GEOCODE_DELAY_SECONDS = 1.1


# ─────────────────────────────────────────────
# GEOCODING
# City name → (latitude, longitude)
# ─────────────────────────────────────────────

def geocode_city(city_name: str, geolocator: Nominatim) -> tuple[float, float] | None:
    """
    Forward geocode a city name to (latitude, longitude).

    Args:
        city_name:   plain city name e.g. "Karachi", "São Paulo"
        geolocator:  shared Nominatim instance (reused across calls)

    Returns:
        (latitude, longitude) as floats, or None on failure.
    """
    try:
        location = geolocator.geocode(city_name, timeout=REQUEST_TIMEOUT)
    except GeocoderTimedOut:
        print(f"    [!] Geocoding timed out for '{city_name}'")
        return None
    except GeocoderUnavailable:
        print(f"    [!] Geocoding service unavailable")
        return None

    if location is None:
        print(f"    [!] '{city_name}' not found by geocoder — skipping")
        return None

    return (location.latitude, location.longitude)


# ─────────────────────────────────────────────
# REVERSE GEOCODING
# (latitude, longitude) → nearest real city globally
# ─────────────────────────────────────────────

def find_nearest_city_globally(lat: float, lon: float,
                                geolocator: Nominatim) -> dict | None:
    """
    Reverse geocode a coordinate pair to find the nearest real city globally.

    Nominatim's reverse geocoding resolves lat/lon to the closest named
    place on Earth — this is not limited to any predefined list.
    We extract the city (or town/village if city is absent) from the result.

    Args:
        lat:         latitude of the query point
        lon:         longitude of the query point
        geolocator:  shared Nominatim instance

    Returns:
        Dict with keys: city, lat, lon
        or None if reverse geocoding fails.
    """
    try:
        # exactly_one=True returns the single best match
        location = geolocator.reverse(
            (lat, lon),
            exactly_one=True,
            timeout=REQUEST_TIMEOUT,
            language="en"           # return place names in English
        )
    except GeocoderTimedOut:
        print(f"    [!] Reverse geocoding timed out for ({lat}, {lon})")
        return None
    except GeocoderUnavailable:
        print(f"    [!] Reverse geocoding service unavailable")
        return None

    if location is None:
        print(f"    [!] No result from reverse geocoding for ({lat}, {lon})")
        return None

    # Nominatim returns a rich address dict — extract the best city-level name
    # Priority: city > town > village > county (fallback chain)
    address = location.raw.get("address", {})
    city_name = (
        address.get("city")
        or address.get("town")
        or address.get("village")
        or address.get("county")
        or address.get("state")
        or "Unknown"
    )

    return {
        "city": city_name,
        "lat":  location.latitude,
        "lon":  location.longitude,
    }


# ─────────────────────────────────────────────
# TEMPERATURE FETCH
# (latitude, longitude) → current temperature °C
# ─────────────────────────────────────────────

def fetch_temperature(lat: float, lon: float) -> float | None:
    """
    Fetch the CURRENT temperature (°C) for given coordinates from Open-Meteo.

    Uses the 'current' API parameter which returns a single real-time
    reading — not the 'hourly' list which mixes past and future forecasts.
    Taking hourly[-1] would return tonight's forecast, not the current temp.

    Args:
        lat: latitude in decimal degrees
        lon: longitude in decimal degrees

    Returns:
        Current temperature in °C as float, or None on failure.
    """
    params = {
        "latitude":  lat,
        "longitude": lon,
        "current":   "temperature_2m",  # real-time reading, not hourly forecast
        "timezone":  "auto",
    }

    try:
        response = requests.get(OPEN_METEO_URL, params=params, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
    except requests.RequestException as e:
        print(f"    [!] Weather API error: {e}")
        return None

    data        = response.json()
    current     = data.get("current", {})
    temperature = current.get("temperature_2m")

    if temperature is None:
        print(f"    [!] No current temperature data for ({lat}, {lon})")
        return None

    return float(temperature)


# ─────────────────────────────────────────────
# CSV LOADER
# Reads city names from input CSV
# ─────────────────────────────────────────────

def load_city_names(csv_path: str) -> list[str]:
    """
    Load city names from a single-column CSV file.

    Expected format:
        city
        Karachi
        Lahore
        ...

    Returns:
        List of city name strings, stripped and deduplicated.

    Raises:
        FileNotFoundError: if the CSV path does not exist.
        ValueError:        if the 'city' column is missing.
    """
    if not os.path.exists(csv_path):
        raise FileNotFoundError(
            f"Input CSV not found at '{csv_path}'.\n"
            f"Create a CSV with a single column: city"
        )

    df = pd.read_csv(csv_path)
    df.columns = df.columns.str.strip().str.lower()

    if "city" not in df.columns:
        raise ValueError(
            f"CSV must have a 'city' column. Found: {list(df.columns)}"
        )

    cities = df["city"].dropna().str.strip().tolist()
    cities = [c for c in cities if c]   # remove empty strings
    return cities


# ─────────────────────────────────────────────
# CSV WRITER
# Writes header + all result rows, overwrites each run
# ─────────────────────────────────────────────

def initialise_output_csv(output_path: str) -> None:
    """
    Create (or overwrite) the output CSV and write the header row.
    Called once before the city loop begins.
    """
    fieldnames = [
        "city",
        "latitude",
        "longitude",
        "temperature_c",
        "temp_source",                  # "direct" or "fallback: <nearest city>"
        "nearest_city",
        "nearest_city_lat",
        "nearest_city_lon",
        "timestamp",
    ]
    with open(output_path, mode="w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()


def append_result_row(row: dict, output_path: str) -> None:
    """
    Append a single result row to the output CSV.
    Header must already exist (call initialise_output_csv first).
    """
    fieldnames = [
        "city", "latitude", "longitude", "temperature_c",
        "temp_source", "nearest_city", "nearest_city_lat",
        "nearest_city_lon", "timestamp",
    ]
    with open(output_path, mode="a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writerow(row)


# ─────────────────────────────────────────────
# MAIN PIPELINE
# ─────────────────────────────────────────────

def run_pipeline():
    """
    Full pipeline — processes every city in cities.csv in one run.

    For each city:
      1. Geocode → lat/lon
      2. Fetch temperature
      3. Reverse geocode → globally nearest city
      4. If temperature missing → fallback to nearest city's temperature
      5. Print result + append to output CSV
    """

    print("=" * 60)
    print("   CITY TEMPERATURE MAPPER")
    print("=" * 60)

    # ── Load city names from CSV ─────────────────────────────
    print(f"\nLoading cities from '{INPUT_CSV_PATH}'...")
    try:
        city_names = load_city_names(INPUT_CSV_PATH)
    except (FileNotFoundError, ValueError) as e:
        print(f"[ERROR] {e}")
        return

    print(f"  Found {len(city_names)} cities to process\n")

    # ── Initialise output CSV (write header, clear old data) ─
    initialise_output_csv(OUTPUT_CSV_PATH)

    # ── Shared geolocator instance (reused across all calls) ─
    # Instantiating once avoids repeated setup overhead
    geolocator = Nominatim(user_agent=NOMINATIM_USER_AGENT)

    # ── Process each city ─────────────────────────────────────
    for index, city in enumerate(city_names, start=1):

        print(f"{'─' * 60}")
        print(f"[{index}/{len(city_names)}] {city}")
        print(f"{'─' * 60}")

        # ── 1. Geocode city → lat/lon ────────────────────────
        print(f"  Geocoding '{city}'...")
        coords = geocode_city(city, geolocator)
        time.sleep(GEOCODE_DELAY_SECONDS)   # respect Nominatim rate limit

        if coords is None:
            print(f"  [SKIP] Could not geocode '{city}'\n")
            continue

        lat, lon = coords
        print(f"  Latitude  : {lat}")
        print(f"  Longitude : {lon}")

        # ── 2. Fetch temperature ─────────────────────────────
        print(f"  Fetching temperature...")
        temperature = fetch_temperature(lat, lon)

        if temperature is not None:
            print(f"  Temperature : {temperature}°C  ✓ (direct)")
            temp_source = "direct"
        else:
            print(f"  Temperature : not found — will use fallback")
            temp_source = None

        # ── 3. Reverse geocode → nearest city globally ───────
        print(f"  Finding globally nearest city...")
        time.sleep(GEOCODE_DELAY_SECONDS)   # rate limit before reverse call
        nearest = find_nearest_city_globally(lat, lon, geolocator)

        if nearest:
            print(f"  Nearest city : {nearest['city']}")
            print(f"  Nearest lat  : {nearest['lat']}")
            print(f"  Nearest lon  : {nearest['lon']}")
        else:
            print(f"  Nearest city : could not determine")

        # ── 4. Fallback — use nearest city's temperature ─────
        if temperature is None and nearest is not None:
            print(f"  Fetching fallback temperature from '{nearest['city']}'...")
            temperature = fetch_temperature(nearest["lat"], nearest["lon"])

            if temperature is not None:
                print(f"  Fallback temperature : {temperature}°C  ✓")
                temp_source = f"fallback: {nearest['city']}"
            else:
                print(f"  [!] Fallback also failed. Temperature = None")
                temp_source = "unavailable"

        elif temperature is None and nearest is None:
            temp_source = "unavailable"

        # ── 5. Append to output CSV ──────────────────────────
        result_row = {
            "city":                 city,
            "latitude":             lat,
            "longitude":            lon,
            "temperature_c":        temperature,
            "temp_source":          temp_source,
            "nearest_city":         nearest["city"] if nearest else None,
            "nearest_city_lat":     nearest["lat"]  if nearest else None,
            "nearest_city_lon":     nearest["lon"]  if nearest else None,
            "timestamp":            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

        append_result_row(result_row, OUTPUT_CSV_PATH)
        print(f"  [✓] Row saved\n")

    # ── Done ──────────────────────────────────────────────────
    print("=" * 60)
    print(f"  DONE — results saved to '{OUTPUT_CSV_PATH}'")
    print("=" * 60)


# ─────────────────────────────────────────────
# ENTRY POINT
# ─────────────────────────────────────────────

if __name__ == "__main__":
    run_pipeline()
