"""
city_temperature_mapper_haversine.py
=====================================
Processes every city in cities.csv in a single run.

Per-city pipeline:
  1. Read all city names from CSV
  2. Geocode every city → latitude, longitude      (Nominatim / OpenStreetMap)
  3. Fetch current temperature for every city      (Open-Meteo)
  4. For each city → find nearest city using       (Haversine formula)
     Haversine distance against all other cities
     in the same pool (no external API needed)
  5. If a city's temperature is missing →
     use the nearest city's temperature as fallback
  6. Save all results to output CSV

Key difference from reverse-geocoding approach:
  - Nearest city is determined MATHEMATICALLY using the Haversine
    formula — no extra API call needed per city
  - Nearest city is always another city from your defined CSV pool
  - Fully deterministic and offline after geocoding is done

cities.csv format — single column, no coordinates:
    city
    Karachi
    Lahore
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

INPUT_CSV_PATH  = "cities_v2.csv"
OUTPUT_CSV_PATH = "temperature_results_haversine.csv"

NOMINATIM_USER_AGENT  = "city_temp_mapper_haversine_v1"
OPEN_METEO_URL        = "https://api.open-meteo.com/v1/forecast"
REQUEST_TIMEOUT       = 10
GEOCODE_DELAY_SECONDS = 1.1     # OSM rate limit: max 1 request/second


# ─────────────────────────────────────────────
# GEOCODING
# City name → (latitude, longitude)
# ─────────────────────────────────────────────

def geocode_city(city_name: str, geolocator: Nominatim) -> tuple[float, float] | None:
    """
    Forward geocode a city name to (latitude, longitude) via Nominatim.

    Args:
        city_name:   e.g. "Karachi", "São Paulo", "Tokyo"
        geolocator:  shared Nominatim instance reused across all calls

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
        print(f"    [!] '{city_name}' not found — skipping")
        return None

    return (location.latitude, location.longitude)


# ─────────────────────────────────────────────
# HAVERSINE DISTANCE
# Straight-line distance between two lat/lon points on Earth
# ─────────────────────────────────────────────

def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """
    Calculate great-circle distance (km) between two points on Earth.

    The Haversine formula accounts for Earth's spherical shape and gives
    accurate straight-line ("as the crow flies") distances from lat/lon pairs.
    Used by GPS systems, mapping tools, and spatial databases worldwide.

    Formula:
        a = sin²(Δlat/2) + cos(lat1) × cos(lat2) × sin²(Δlon/2)
        c = 2 × atan2(√a, √(1−a))
        d = R × c       where R = 6371 km (Earth's mean radius)

    Args:
        lat1, lon1: coordinates of point A (decimal degrees)
        lat2, lon2: coordinates of point B (decimal degrees)

    Returns:
        Distance in kilometres as float.
    """
    R = 6371.0  # Earth's mean radius in kilometres

    # Convert degrees → radians (required by Python's math trig functions)
    lat1_r    = math.radians(lat1)
    lat2_r    = math.radians(lat2)
    delta_lat = math.radians(lat2 - lat1)
    delta_lon = math.radians(lon2 - lon1)

    # Haversine core
    a = (math.sin(delta_lat / 2) ** 2
         + math.cos(lat1_r) * math.cos(lat2_r)
         * math.sin(delta_lon / 2) ** 2)

    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))

    return R * c


# ─────────────────────────────────────────────
# NEAREST CITY FINDER
# Pure Haversine scan — no API call needed
# ─────────────────────────────────────────────

def find_nearest_city(target_city: str, target_lat: float, target_lon: float,
                      all_cities: list[dict]) -> dict | None:
    """
    Find the nearest city to a target point using Haversine distance.

    Scans every city in the pool, computes distance from the target,
    and returns the closest one — excluding the target city itself.

    This is entirely offline after geocoding — no API call needed.

    Args:
        target_city: name of the city we're finding the nearest FOR
                     (excluded from results so a city isn't its own nearest)
        target_lat:  latitude of the target city
        target_lon:  longitude of the target city
        all_cities:  list of dicts with keys: city, lat, lon
                     (the full geocoded pool)

    Returns:
        Dict with keys: city, lat, lon, distance_km
        or None if pool has no other cities.
    """
    nearest      = None
    min_distance = float("inf")   # start at infinity so any real distance wins

    for candidate in all_cities:

        # Skip the city itself — we want the nearest OTHER city
        if candidate["city"].lower() == target_city.lower():
            continue

        distance = haversine_km(
            target_lat,      target_lon,
            candidate["lat"], candidate["lon"]
        )

        if distance < min_distance:
            min_distance = distance
            nearest      = candidate

    if nearest is None:
        return None

    # Return a copy with the computed distance attached
    result = dict(nearest)
    result["distance_km"] = round(min_distance, 2)
    return result


# ─────────────────────────────────────────────
# TEMPERATURE FETCH
# (latitude, longitude) → current temperature °C
# ─────────────────────────────────────────────

def fetch_temperature(lat: float, lon: float) -> float | None:
    """
    Fetch the CURRENT temperature (°C) for a coordinate pair from Open-Meteo.

    WHY THIS MATTERS:
        Open-Meteo returns 24 hourly values for today — a mix of past
        observations and future forecasts. Taking the last value (index -1)
        gives the temperature forecasted for 11 PM tonight, NOT now.
        Taking index 0 gives midnight. Neither is "current temperature".

    CORRECT APPROACH:
        Open-Meteo also returns a 'current' block with the real-time
        temperature observed at the actual current moment for that location.
        We request that block explicitly via the 'current' parameter instead
        of 'hourly' — this is always the most accurate reading.

    Args:
        lat: latitude in decimal degrees
        lon: longitude in decimal degrees

    Returns:
        Current temperature in °C as float, or None on failure.
    """
    params = {
        "latitude":  lat,
        "longitude": lon,
        "current":   "temperature_2m",  # real-time current temp, not hourly forecast
        "timezone":  "auto",            # infer timezone from coordinates
    }

    try:
        response = requests.get(OPEN_METEO_URL, params=params, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
    except requests.RequestException as e:
        print(f"    [!] Weather API error: {e}")
        return None

    data = response.json()

    # 'current' block contains a single real-time reading — not a list
    # Structure: {"current": {"time": "...", "temperature_2m": 34.1}}
    current_block = data.get("current", {})
    temperature   = current_block.get("temperature_2m")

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
    Load city names from a single-column CSV.

    Expected format:
        city
        Karachi
        Lahore
        ...

    Returns:
        List of stripped city name strings.

    Raises:
        FileNotFoundError: if CSV does not exist.
        ValueError:        if 'city' column is missing.
    """
    if not os.path.exists(csv_path):
        raise FileNotFoundError(
            f"Input CSV not found at '{csv_path}'.\n"
            f"Create a CSV with a single column: city"
        )

    df = pd.read_csv(csv_path)
    df.columns = df.columns.str.strip().str.lower()

    if "city" not in df.columns:
        raise ValueError(f"CSV must have a 'city' column. Found: {list(df.columns)}")

    cities = df["city"].dropna().str.strip().tolist()
    return [c for c in cities if c]


# ─────────────────────────────────────────────
# CSV WRITER
# Overwrites output file, then appends per city
# ─────────────────────────────────────────────

FIELDNAMES = [
    "city",
    "latitude",
    "longitude",
    "temperature_c",
    "temp_source",              # "direct" or "fallback: <nearest city name>"
    "nearest_city",
    "nearest_city_lat",
    "nearest_city_lon",
    "nearest_city_distance_km",
    "timestamp",
]

def initialise_output_csv(output_path: str) -> None:
    """Overwrite output CSV and write header. Called once before the loop."""
    with open(output_path, mode="w", newline="", encoding="utf-8") as f:
        csv.DictWriter(f, fieldnames=FIELDNAMES).writeheader()


def append_result_row(row: dict, output_path: str) -> None:
    """Append one result row to the output CSV."""
    with open(output_path, mode="a", newline="", encoding="utf-8") as f:
        csv.DictWriter(f, fieldnames=FIELDNAMES).writerow(row)


# ─────────────────────────────────────────────
# PHASE 1 — GEOCODE ALL CITIES
# Build the full coordinate pool before any
# Haversine or temperature work begins.
# This way every city has coords available when
# we later search for nearest neighbours.
# ─────────────────────────────────────────────

def geocode_all_cities(city_names: list[str],
                       geolocator: Nominatim) -> list[dict]:
    """
    Geocode every city name and return a pool of dicts.

    Each successful geocode produces:
        {"city": "Karachi", "lat": 24.86, "lon": 67.0}

    Cities that fail geocoding are silently dropped with a warning.
    A 1.1s delay is inserted between calls to respect Nominatim's rate limit.

    Args:
        city_names:  list of city name strings from the CSV
        geolocator:  shared Nominatim instance

    Returns:
        List of geocoded city dicts (only successful results).
    """
    print(f"\n{'═' * 60}")
    print(f"  PHASE 1 — Geocoding {len(city_names)} cities")
    print(f"{'═' * 60}")

    pool = []

    for i, city in enumerate(city_names, start=1):
        print(f"  [{i}/{len(city_names)}] {city}...", end=" ", flush=True)
        coords = geocode_city(city, geolocator)
        time.sleep(GEOCODE_DELAY_SECONDS)

        if coords is None:
            print("FAILED — skipped")
            continue

        lat, lon = coords
        print(f"→ ({lat:.4f}, {lon:.4f})")
        pool.append({"city": city, "lat": lat, "lon": lon})

    print(f"\n  [✓] {len(pool)}/{len(city_names)} cities geocoded successfully")
    return pool


# ─────────────────────────────────────────────
# PHASE 2 — FETCH TEMPERATURES FOR ALL CITIES
# Done separately so we have the full coordinate
# pool ready before Haversine nearest search runs
# ─────────────────────────────────────────────

def fetch_all_temperatures(pool: list[dict]) -> list[dict]:
    """
    Fetch current temperature for every geocoded city.

    Adds a 'temperature' key to each city dict (float or None).
    Open-Meteo has no strict rate limit but we add a small delay
    to be a good API citizen.

    Args:
        pool: list of dicts with city, lat, lon

    Returns:
        Same list with 'temperature' key added to each dict.
    """
    print(f"\n{'═' * 60}")
    print(f"  PHASE 2 — Fetching temperatures for {len(pool)} cities")
    print(f"{'═' * 60}")

    for i, city_data in enumerate(pool, start=1):
        city = city_data["city"]
        print(f"  [{i}/{len(pool)}] {city}...", end=" ", flush=True)

        temp = fetch_temperature(city_data["lat"], city_data["lon"])
        city_data["temperature"] = temp

        if temp is not None:
            print(f"→ {temp}°C")
        else:
            print("→ NOT FOUND (fallback will apply)")

        time.sleep(0.3)   # polite delay for Open-Meteo

    found    = sum(1 for c in pool if c["temperature"] is not None)
    missing  = len(pool) - found
    print(f"\n  [✓] {found} temperatures fetched | {missing} missing (will use fallback)")
    return pool


# ─────────────────────────────────────────────
# PHASE 3 — HAVERSINE NEAREST + FALLBACK + SAVE
# ─────────────────────────────────────────────

def process_nearest_and_save(pool: list[dict]) -> None:
    """
    For every city in the pool:
      - Find nearest city using Haversine (always printed)
      - Apply temperature fallback if city's temp is missing
      - Append result row to output CSV

    Args:
        pool: fully geocoded + temperature-fetched list of city dicts
    """
    print(f"\n{'═' * 60}")
    print(f"  PHASE 3 — Haversine nearest city + saving results")
    print(f"{'═' * 60}")

    for i, city_data in enumerate(pool, start=1):

        city        = city_data["city"]
        lat         = city_data["lat"]
        lon         = city_data["lon"]
        temperature = city_data["temperature"]

        print(f"\n  [{i}/{len(pool)}] {city}")
        print(f"    Lat / Lon    : {lat:.4f}, {lon:.4f}")
        print(f"    Temperature  : {temperature}°C" if temperature is not None
              else f"    Temperature  : missing")

        # ── Find nearest city via Haversine ──────────────────
        # Pure math — scans all other cities in pool, zero API calls
        nearest = find_nearest_city(city, lat, lon, pool)

        if nearest:
            print(f"    Nearest city : {nearest['city']} "
                  f"({nearest['distance_km']} km away)")
            print(f"    Nearest lat  : {nearest['lat']:.4f}")
            print(f"    Nearest lon  : {nearest['lon']:.4f}")
        else:
            print(f"    Nearest city : could not determine (pool too small)")

        # ── Fallback: use nearest city's temperature if missing ──
        temp_source = "direct"

        if temperature is None and nearest is not None:
            # Nearest city's temperature was already fetched in Phase 2
            fallback_temp = nearest.get("temperature")

            if fallback_temp is not None:
                temperature = fallback_temp
                temp_source = f"fallback: {nearest['city']}"
                print(f"    Fallback temp: {temperature}°C (from {nearest['city']})")
            else:
                # Nearest city also has no temperature — truly unavailable
                temp_source = "unavailable"
                print(f"    Fallback temp: also missing — marked unavailable")

        elif temperature is None:
            temp_source = "unavailable"

        # ── Append to CSV ─────────────────────────────────────
        row = {
            "city":                     city,
            "latitude":                 lat,
            "longitude":                lon,
            "temperature_c":            temperature,
            "temp_source":              temp_source,
            "nearest_city":             nearest["city"]         if nearest else None,
            "nearest_city_lat":         nearest["lat"]          if nearest else None,
            "nearest_city_lon":         nearest["lon"]          if nearest else None,
            "nearest_city_distance_km": nearest["distance_km"]  if nearest else None,
            "timestamp":                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        append_result_row(row, OUTPUT_CSV_PATH)
        print(f"    [✓] Saved")


# ─────────────────────────────────────────────
# MAIN PIPELINE
# ─────────────────────────────────────────────

def run_pipeline():
    """
    Orchestrates the full three-phase pipeline:

      Phase 1 — Geocode all cities (builds the coordinate pool)
      Phase 2 — Fetch temperatures for all cities
      Phase 3 — Haversine nearest city + fallback + save to CSV

    Separating into phases is intentional:
      - Phase 1 must complete fully so Phase 3 Haversine search
        has ALL city coordinates available to compare against
      - Phase 2 must complete fully so Phase 3 fallback can reuse
        already-fetched temperatures without extra API calls
    """

    print("=" * 60)
    print("   CITY TEMPERATURE MAPPER — HAVERSINE APPROACH")
    print("=" * 60)

    # ── Load city names ──────────────────────────────────────
    print(f"\nReading cities from '{INPUT_CSV_PATH}'...")
    try:
        city_names = load_city_names(INPUT_CSV_PATH)
    except (FileNotFoundError, ValueError) as e:
        print(f"[ERROR] {e}")
        return

    if len(city_names) < 2:
        print("[ERROR] Need at least 2 cities for Haversine nearest-city search.")
        return

    print(f"  {len(city_names)} cities loaded")

    # ── Initialise output CSV ────────────────────────────────
    initialise_output_csv(OUTPUT_CSV_PATH)

    # ── Shared geolocator (one instance across all calls) ────
    geolocator = Nominatim(user_agent=NOMINATIM_USER_AGENT)

    # ── Phase 1: Geocode all cities ──────────────────────────
    pool = geocode_all_cities(city_names, geolocator)

    if len(pool) < 2:
        print("[ERROR] Too few cities geocoded successfully. Exiting.")
        return

    # ── Phase 2: Fetch all temperatures ─────────────────────
    pool = fetch_all_temperatures(pool)

    # ── Phase 3: Haversine + fallback + save ─────────────────
    process_nearest_and_save(pool)

    # ── Summary ───────────────────────────────────────────────
    print(f"\n{'=' * 60}")
    print(f"  COMPLETE — results saved to '{OUTPUT_CSV_PATH}'")
    print(f"{'=' * 60}\n")


# ─────────────────────────────────────────────
# ENTRY POINT
# ─────────────────────────────────────────────

if __name__ == "__main__":
    run_pipeline()
