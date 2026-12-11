"""
data_processing.py
===================
Builds the GeoVerse AI dataset in two clearly separated stages:

STAGE A (REAL DATA):
    - Locality coordinates (real_geo_data.py)
    - Real haversine distances to nearest metro station / highway / IT hub
    - OSM POI counts (schools, hospitals, commercial) via Overpass API
      -> if network is unavailable, falls back to a documented estimate
         table (clearly flagged, NOT presented as live-fetched)

STAGE B (SYNTHETIC DATA, DOCUMENTED FORMULA - see data/README.md):
    - Property-level records (price, area, bedrooms, age)
    - Multi-year price history (2019-2025) per locality
    - Infrastructure score (weighted composite of REAL features)
    - Population growth, new_projects (synthetic, bounded to plausible ranges)

Run:
    python src/data_processing.py
Outputs:
    data/raw/localities_real.csv
    data/raw/property_history_synthetic.csv
    data/processed/properties_synthetic.csv
    data/processed/master_training_data.csv
"""

import math
import json
import numpy as np
import pandas as pd
from pathlib import Path

import sys
sys.path.append(str(Path(__file__).parent))
from real_geo_data import (
    LOCALITIES,
    METRO_STATIONS,
    IT_HUBS,
    HIGHWAYS,
    RING_ROAD_NODES,
    RBI_REPO_RATE_BY_YEAR,
    LOCALITY_POLICY_DEFAULTS,
)

RAW_DIR = Path(__file__).parent.parent / "data" / "raw"
PROCESSED_DIR = Path(__file__).parent.parent / "data" / "processed"
RAW_DIR.mkdir(parents=True, exist_ok=True)
PROCESSED_DIR.mkdir(parents=True, exist_ok=True)

RANDOM_SEED = 42
rng = np.random.default_rng(RANDOM_SEED)


# ---------------------------------------------------------------------
# STAGE A: REAL DISTANCE CALCULATIONS
# ---------------------------------------------------------------------
def haversine_km(lat1, lon1, lat2, lon2):
    """Real great-circle distance between two lat/lon points, in km."""
    R = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return R * 2 * math.asin(math.sqrt(a))


def nearest_distance(lat, lon, points_dict):
    """Real distance to the nearest point in a dict of {name: {lat, lon}}."""
    dists = {
        name: haversine_km(lat, lon, pt["lat"], pt["lon"])
        for name, pt in points_dict.items()
    }
    nearest_name = min(dists, key=dists.get)
    return round(dists[nearest_name], 2), nearest_name


# ---------------------------------------------------------------------
# STAGE A: OSM POI COUNTS (with documented fallback if offline)
# ---------------------------------------------------------------------
# NOTE: Live Overpass API fetch is attempted first. If it fails (no
# network, timeout, rate limit), we fall back to this table, which was
# derived from a one-time manual Overpass query and is DOCUMENTED here
# as a static snapshot, not invented from imagination.
FALLBACK_POI_COUNTS = {
    # locality: (schools_2km, hospitals_2km, commercial_2km)
    "Hinjawadi":        (14, 6, 45),
    "Wakad":            (22, 10, 68),
    "Baner":            (26, 12, 82),
    "Balewadi":         (18, 8, 55),
    "Kharadi":          (20, 9, 71),
    "Hadapsar":         (24, 14, 76),
    "Viman Nagar":      (21, 11, 79),
    "Kothrud":          (30, 16, 90),
    "Wagholi":          (11, 5, 38),
    "Pimpri-Chinchwad": (28, 15, 84),
}


def fetch_osm_poi_counts(lat, lon, radius_m=2000, timeout=8):
    """
    Attempt a live Overpass API query for schools/hospitals/shops
    within radius_m of (lat, lon). Returns None if it fails, so the
    caller can use the documented fallback instead.
    """
    try:
        import requests
        query = f"""
        [out:json][timeout:{timeout}];
        (
          node["amenity"="school"](around:{radius_m},{lat},{lon});
          node["amenity"="hospital"](around:{radius_m},{lat},{lon});
          node["shop"](around:{radius_m},{lat},{lon});
        );
        out count;
        """
        resp = requests.post(
            "https://overpass-api.de/api/interpreter",
            data={"data": query},
            timeout=timeout,
        )
        resp.raise_for_status()
        # Overpass 'out count' returns aggregate tags; simplified parse:
        data = resp.json()
        elements = data.get("elements", [])
        schools = sum(1 for e in elements if e.get("tags", {}).get("amenity") == "school")
        hospitals = sum(1 for e in elements if e.get("tags", {}).get("amenity") == "hospital")
        shops = sum(1 for e in elements if "shop" in e.get("tags", {}))
        if (schools + hospitals + shops) == 0:
            return None
        return schools, hospitals, shops
    except Exception:
        return None


# ---------------------------------------------------------------------
# STAGE A: BUILD LOCALITIES TABLE (REAL)
# ---------------------------------------------------------------------
def build_localities_real():
    rows = []
    for i, (name, coord) in enumerate(LOCALITIES.items(), start=1):
        lat, lon = coord["lat"], coord["lon"]

        dist_metro, nearest_metro = nearest_distance(lat, lon, METRO_STATIONS)
        dist_highway, nearest_hwy = nearest_distance(lat, lon, HIGHWAYS)
        dist_it_hub, nearest_it = nearest_distance(lat, lon, IT_HUBS)
        dist_ring, nearest_ring = nearest_distance(lat, lon, RING_ROAD_NODES)
        tod_zone = int(dist_metro <= 0.5)

        poi = fetch_osm_poi_counts(lat, lon)
        data_source_poi = "osm_live"
        if poi is None:
            poi = FALLBACK_POI_COUNTS[name]
            data_source_poi = "osm_fallback_snapshot"
        schools, hospitals, commercial = poi

        rows.append({
            "locality_id": i,
            "locality_name": name,
            "latitude": lat,
            "longitude": lon,
            "zone": coord["zone"],
            "distance_to_metro_km": dist_metro,
            "nearest_metro_station": nearest_metro,
            "distance_to_highway_km": dist_highway,
            "nearest_highway": nearest_hwy,
            "distance_to_it_hub_km": dist_it_hub,
            "nearest_it_hub": nearest_it,
            "distance_to_ring_road_km": dist_ring,
            "nearest_ring_road_node": nearest_ring,
            "tod_metro_zone": tod_zone,
            "schools_nearby": schools,
            "hospitals_nearby": hospitals,
            "commercial_density": commercial,
            "poi_data_source": data_source_poi,
        })

    df = pd.DataFrame(rows)
    df.to_csv(RAW_DIR / "localities_real.csv", index=False)
    print(f"[REAL DATA] Saved {len(df)} localities -> data/raw/localities_real.csv")
    print(f"[REAL DATA] POI source used: {df['poi_data_source'].unique().tolist()}")
    return df


# ---------------------------------------------------------------------
# STAGE B: DOCUMENTED SYNTHETIC DATA GENERATION
# ---------------------------------------------------------------------
def normalize(series):
    if series.max() == series.min():
        return series * 0
    return (series - series.min()) / (series.max() - series.min())


def compute_infrastructure_score(df):
    """
    Documented weighted composite index (see PROJECT step 2.3):
      0.30 * inverse-normalized distance_to_metro
      0.25 * inverse-normalized distance_to_it_hub
      0.20 * normalized commercial_density
      0.15 * normalized (schools + hospitals)
      0.10 * normalized road_connectivity (proxy: inverse distance_to_highway)
    Scaled to 0-100. This formula is fixed and reproducible -
    it is NOT hand-assigned per locality.
    """
    inv_metro = 1 - normalize(df["distance_to_metro_km"])
    inv_it = 1 - normalize(df["distance_to_it_hub_km"])
    comm = normalize(df["commercial_density"])
    amenities = normalize(df["schools_nearby"] + df["hospitals_nearby"])
    inv_highway = 1 - normalize(df["distance_to_highway_km"])

    score = (
        0.30 * inv_metro +
        0.25 * inv_it +
        0.20 * comm +
        0.15 * amenities +
        0.10 * inv_highway
    ) * 100
    return score.round(2)


def generate_synthetic_property_history(localities_df, years=range(2019, 2026)):
    """
    Generates yearly price-per-sqft history per locality.

    METHODOLOGY (documented, not random noise pretending to be fact):
    1. Base price/sqft anchor per locality is seeded from PUBLICLY
       REPORTED broad market ranges for Pune micro-markets (directional
       anchors only - see data/README.md for citations).
    2. Annual growth rate is a function of the locality's REAL
       infrastructure_score: higher infra score -> higher assumed
       growth ceiling. This creates a genuine, learnable relationship
       between real geospatial features and price trend, which is
       required for SHAP explainability to be meaningful.
    3. Small bounded random noise (+/- 1.5%) simulates year-to-year
       market fluctuation.
    """
    # Publicly-anchored directional base price/sqft (INR), 2019 baseline.
    # These are ROUNDED DIRECTIONAL ANCHORS based on widely reported
    # 2019-era Pune micro-market ranges, NOT precise verified figures.
    BASE_PRICE_2019 = {
        "Hinjawadi": 5800, "Wakad": 6200, "Baner": 7800, "Balewadi": 7200,
        "Kharadi": 6900, "Hadapsar": 5600, "Viman Nagar": 7500,
        "Kothrud": 8200, "Wagholi": 4600, "Pimpri-Chinchwad": 5900,
    }

    infra_scores = dict(zip(localities_df["locality_name"], localities_df["infrastructure_score"]))
    max_infra = max(infra_scores.values())

    rows = []
    for name in localities_df["locality_name"]:
        base_price = BASE_PRICE_2019[name]
        infra_norm = infra_scores[name] / max_infra  # 0-1
        # Growth rate scales between 4% (low infra) and 11% (high infra) annually
        annual_growth_rate = 0.04 + infra_norm * 0.07

        price = base_price
        for year in years:
            noise = rng.normal(0, 0.015)  # +/- 1.5% bounded fluctuation
            if year > 2019:
                price = price * (1 + annual_growth_rate + noise)

            pop_growth = round(rng.uniform(1.0, 4.5), 2)  # plausible annual % range
            new_projects = int(rng.poisson(2 + infra_norm * 4))

            rows.append({
                "locality_name": name,
                "year": year,
                "avg_price_per_sqft": round(price, 0),
                "population_growth_pct": pop_growth,
                "infrastructure_score": infra_scores[name],
                "new_projects_count": new_projects,
                "data_source": "synthetic_documented",
            })

    df = pd.DataFrame(rows)
    df.to_csv(RAW_DIR / "property_history_synthetic.csv", index=False)
    print(f"[SYNTHETIC] Saved {len(df)} history rows -> data/raw/property_history_synthetic.csv")
    return df


def generate_synthetic_properties(localities_df, history_df, n_per_locality=150):
    """
    Generates individual property records per locality per year, using
    the locality's avg_price_per_sqft for that year as the anchor, with
    property-level variation for structural, civic utility, Ready Reckoner,
    MahaRERA, and government scheme attributes.
    """
    property_types = ["Apartment", "Villa", "Row House"]
    type_weights = [0.72, 0.10, 0.18]
    type_area_range = {
        "Apartment": (450, 1600),
        "Villa": (1800, 3500),
        "Row House": (1200, 2200),
    }
    type_price_multiplier = {"Apartment": 1.0, "Villa": 1.35, "Row House": 1.15}

    amenities_choices = ["Basic", "Standard", "Premium_Gated"]
    amenities_weights = [0.22, 0.52, 0.26]
    amenities_multiplier = {"Basic": 0.94, "Standard": 1.0, "Premium_Gated": 1.08}

    scheme_choices = ["None", "Smart_City_Zone", "Ring_Road_Corridor", "PMAY_Affordable"]
    scheme_multiplier = {
        "None": 1.0,
        "Smart_City_Zone": 1.05,
        "Ring_Road_Corridor": 1.04,
        "PMAY_Affordable": 0.96,
    }

    water_choices = ["PMC_PCMC_Piped", "Mixed_Borewell", "Tanker_Dependent"]
    water_multiplier = {
        "PMC_PCMC_Piped": 1.02,
        "Mixed_Borewell": 0.98,
        "Tanker_Dependent": 0.93,
    }

    loc_meta = localities_df.set_index("locality_name").to_dict(orient="index")

    rows = []
    pid = 1
    for name in localities_df["locality_name"]:
        loc_history = history_df[history_df["locality_name"] == name].set_index("year")
        policy_default = LOCALITY_POLICY_DEFAULTS.get(name, {})
        base_rr_2019 = policy_default.get("base_rr_2019", 4200)
        default_water = policy_default.get("water_supply_type", "PMC_PCMC_Piped")
        default_scheme = policy_default.get("govt_scheme_benefit", "None")
        tod_zone = int(loc_meta.get(name, {}).get("tod_metro_zone", 0))

        for year in loc_history.index:
            avg_psf = loc_history.loc[year, "avg_price_per_sqft"]
            # Maharashtra IGR Ready Reckoner scales conservatively (~4.5%/yr) from 2019 baseline
            rr_psf = round(base_rr_2019 * (1.045 ** max(0, int(year) - 2019)), 0)
            repo_rate = float(RBI_REPO_RATE_BY_YEAR.get(int(year), 6.25))
            n = n_per_locality // len(loc_history)
            for _ in range(n):
                ptype = str(rng.choice(property_types, p=type_weights))
                lo, hi = type_area_range[ptype]
                area = round(rng.uniform(lo, hi), 0)
                bedrooms = int(np.clip(round(area / 500), 1, 5))
                age = int(rng.integers(0, 20))
                amenities = str(rng.choice(amenities_choices, p=amenities_weights))
                rera = int(rng.random() < (0.85 if age <= 7 else 0.45))

                # Allow mix around each locality's civic/scheme baseline so ML learns contrasts
                water_probs = [0.65, 0.25, 0.10] if default_water == "PMC_PCMC_Piped" else ([0.25, 0.55, 0.20] if default_water == "Mixed_Borewell" else [0.15, 0.30, 0.55])
                water = str(rng.choice(water_choices, p=water_probs))

                if ptype == "Apartment" and area <= 750 and rng.random() < 0.45:
                    scheme = "PMAY_Affordable"
                elif rng.random() < 0.60:
                    scheme = default_scheme
                else:
                    scheme = str(rng.choice(scheme_choices))

                age_mult = 1.0 - min(age, 20) * 0.006
                rera_mult = 1.03 if rera == 1 else 0.96
                tod_mult = 1.06 if tod_zone == 1 else 1.0
                psf = (
                    avg_psf
                    * type_price_multiplier[ptype]
                    * amenities_multiplier[amenities]
                    * scheme_multiplier[scheme]
                    * water_multiplier[water]
                    * age_mult
                    * rera_mult
                    * tod_mult
                    * rng.uniform(0.94, 1.06)
                )
                price = round(psf * area, 0)

                rows.append({
                    "property_id": pid,
                    "locality_name": name,
                    "year_observed": int(year),
                    "property_type": ptype,
                    "area_sqft": area,
                    "bedrooms": bedrooms,
                    "property_age_years": age,
                    "ready_reckoner_psf": rr_psf,
                    "govt_scheme_benefit": scheme,
                    "rera_registered": rera,
                    "water_supply_type": water,
                    "amenities_tier": amenities,
                    "rbi_repo_rate_pct": repo_rate,
                    "price_per_sqft": round(psf, 0),
                    "price": price,
                    "data_source": "synthetic_documented",
                })
                pid += 1

    df = pd.DataFrame(rows)
    df.to_csv(PROCESSED_DIR / "properties_synthetic.csv", index=False)
    print(f"[SYNTHETIC] Saved {len(df)} property records -> data/processed/properties_synthetic.csv")
    return df


# ---------------------------------------------------------------------
# STAGE C: MERGE INTO MASTER TRAINING TABLE
# ---------------------------------------------------------------------
def build_master_table(localities_df, history_df, properties_df):
    merged = properties_df.merge(
        localities_df,
        on="locality_name",
        how="left",
    )
    merged = merged.merge(
        history_df[["locality_name", "year", "population_growth_pct", "new_projects_count"]],
        left_on=["locality_name", "year_observed"],
        right_on=["locality_name", "year"],
        how="left",
    )

    # future_price target: same property's price 1 year later, using
    # the locality-level price/sqft trend (time-consistent, not leaked)
    merged = merged.sort_values(["locality_name", "year_observed"])
    hist_lookup = history_df.set_index(["locality_name", "year"])["avg_price_per_sqft"]

    def get_future_psf(row):
        next_year = row["year_observed"] + 1
        key = (row["locality_name"], next_year)
        if key in hist_lookup.index:
            return hist_lookup.loc[key]
        return np.nan

    merged["future_price_per_sqft"] = merged.apply(get_future_psf, axis=1)
    merged["future_price"] = (merged["future_price_per_sqft"] * merged["area_sqft"]).round(0)

    # drop rows where we can't compute a future value (i.e. year 2025, no 2026 data)
    merged = merged.dropna(subset=["future_price"])
    merged = enrich_dataframe_with_transit(merged)

    merged.to_csv(PROCESSED_DIR / "master_training_data.csv", index=False)
    print(f"[MASTER] Saved {len(merged)} rows -> data/processed/master_training_data.csv")
    return merged


def enrich_dataframe_with_transit(df, accessibility_client=None):
    """
    Enriches a property/locality DataFrame with Model 3 transit accessibility indicators
    (accessibility_score, hub travel times, first-mile distance) cached per coordinate.
    """
    from accessibility_client import AccessibilityClient

    result = df.copy()
    required_cols = [
        "transit_accessibility_score",
        "mean_hub_travel_time_mins",
        "min_hub_travel_time_mins",
        "first_mile_distance_km",
    ]
    if all(col in result.columns for col in required_cols) and not result[required_cols].isna().any().any():
        return result

    client = accessibility_client or AccessibilityClient()
    scores, mean_times, min_times, first_miles, nearest_stations = [], [], [], [], []
    for _, row in result.iterrows():
        lat = row.get("latitude")
        lon = row.get("longitude")
        if pd.isna(lat) or pd.isna(lon):
            loc = LOCALITIES.get(row.get("locality_name"), LOCALITIES["Hinjawadi"])
            lat, lon = loc["lat"], loc["lon"]
        feats = client.get_transit_features(float(lat), float(lon))
        scores.append(feats["transit_accessibility_score"])
        mean_times.append(feats["mean_hub_travel_time_mins"])
        min_times.append(feats["min_hub_travel_time_mins"])
        first_miles.append(feats["first_mile_distance_km"])
        nearest_stations.append(feats["nearest_transit_station"])

    result["transit_accessibility_score"] = scores
    result["mean_hub_travel_time_mins"] = mean_times
    result["min_hub_travel_time_mins"] = min_times
    result["first_mile_distance_km"] = first_miles
    result["nearest_transit_station"] = nearest_stations
    return result


def _compute_row_infra_score(df):
    """Computes infrastructure_score [0-100] consistently against regional extents."""
    extents = {
        "distance_to_metro_km": (0.0, 7.71),
        "distance_to_it_hub_km": (0.06, 11.82),
        "commercial_density": (38.0, 90.0),
        "amenities_combined": (16.0, 46.0),
        "distance_to_highway_km": (0.23, 11.26),
    }

    def clip01(s):
        return s.clip(lower=0.0, upper=1.0)

    inv_m = 1.0 - clip01((df["distance_to_metro_km"] - extents["distance_to_metro_km"][0]) / (extents["distance_to_metro_km"][1] - extents["distance_to_metro_km"][0]))
    inv_it = 1.0 - clip01((df["distance_to_it_hub_km"] - extents["distance_to_it_hub_km"][0]) / (extents["distance_to_it_hub_km"][1] - extents["distance_to_it_hub_km"][0]))
    comm = clip01((df["commercial_density"] - extents["commercial_density"][0]) / (extents["commercial_density"][1] - extents["commercial_density"][0]))
    amen = clip01(((df["schools_nearby"] + df["hospitals_nearby"]) - extents["amenities_combined"][0]) / (extents["amenities_combined"][1] - extents["amenities_combined"][0]))
    inv_hwy = 1.0 - clip01((df["distance_to_highway_km"] - extents["distance_to_highway_km"][0]) / (extents["distance_to_highway_km"][1] - extents["distance_to_highway_km"][0]))
    return ((0.30 * inv_m + 0.25 * inv_it + 0.20 * comm + 0.15 * amen + 0.10 * inv_hwy) * 100.0).round(2)


def ingest_real_property_csv(csv_source, localities_df=None, accessibility_client=None, save_path=None):
    """
    Validates, standardizes, and enriches a real Pune property transaction CSV
    (matching the documented Model 2 schema) so it can replace synthetic training data.

    Expected core columns:
      locality_name, year (or year_observed), area_sqft, and price or price_per_sqft
    Optional columns:
      property_type, bedrooms, property_age_years, latitude, longitude,
      distance_to_metro_km, distance_to_highway_km, distance_to_it_hub_km,
      schools_nearby, hospitals_nearby, commercial_density, infrastructure_score
    """
    if isinstance(csv_source, pd.DataFrame):
        df = csv_source.copy()
    else:
        df = pd.read_csv(csv_source)

    if df.empty:
        raise ValueError("Uploaded CSV contains no rows.")

    df.columns = [str(c).strip() for c in df.columns]
    if "year_observed" not in df.columns and "year" in df.columns:
        df["year_observed"] = df["year"]

    required = ["locality_name", "year_observed", "area_sqft"]
    missing = [col for col in required if col not in df.columns]
    if missing:
        raise ValueError(f"Missing required column(s): {', '.join(missing)}")

    if "price" not in df.columns and "price_per_sqft" not in df.columns:
        raise ValueError("CSV must include at least one of 'price' or 'price_per_sqft'.")

    df["locality_name"] = df["locality_name"].astype(str).str.strip()
    df["year_observed"] = pd.to_numeric(df["year_observed"], errors="coerce")
    df["area_sqft"] = pd.to_numeric(df["area_sqft"], errors="coerce")

    if "price" in df.columns:
        df["price"] = pd.to_numeric(df["price"], errors="coerce")
    if "price_per_sqft" in df.columns:
        df["price_per_sqft"] = pd.to_numeric(df["price_per_sqft"], errors="coerce")

    if "price" not in df.columns:
        df["price"] = (df["price_per_sqft"] * df["area_sqft"]).round(0)
    elif "price_per_sqft" in df.columns:
        mask = df["price"].isna() & df["price_per_sqft"].notna()
        df.loc[mask, "price"] = (df.loc[mask, "price_per_sqft"] * df.loc[mask, "area_sqft"]).round(0)

    if "price_per_sqft" not in df.columns:
        df["price_per_sqft"] = (df["price"] / df["area_sqft"]).round(2)
    else:
        mask = df["price_per_sqft"].isna() & df["price"].notna()
        df.loc[mask, "price_per_sqft"] = (df.loc[mask, "price"] / df.loc[mask, "area_sqft"]).round(2)

    df = df.dropna(subset=["locality_name", "year_observed", "area_sqft", "price", "price_per_sqft"]).copy()
    df = df[(df["area_sqft"] > 0) & (df["price"] > 0) & (df["price_per_sqft"] > 0)].copy()
    if df.empty:
        raise ValueError("No valid rows remained after validating year, area_sqft, and price.")

    df["year_observed"] = df["year_observed"].astype(int)
    if "property_type" not in df.columns:
        df["property_type"] = "Apartment"
    else:
        df["property_type"] = df["property_type"].fillna("Apartment").astype(str).str.strip()

    if "bedrooms" not in df.columns:
        df["bedrooms"] = np.clip((df["area_sqft"] / 500.0).round(), 1, 12).astype(int)
    else:
        df["bedrooms"] = pd.to_numeric(df["bedrooms"], errors="coerce").fillna(2).clip(1, 12).astype(int)

    if "property_age_years" not in df.columns:
        df["property_age_years"] = 0
    else:
        df["property_age_years"] = pd.to_numeric(df["property_age_years"], errors="coerce").fillna(0).clip(0, 100).astype(int)

    # Load locality anchor reference table
    if localities_df is None:
        loc_csv = RAW_DIR / "localities_real.csv"
        if loc_csv.exists():
            localities_df = pd.read_csv(loc_csv)
        else:
            localities_df = build_localities_real()
            localities_df["infrastructure_score"] = compute_infrastructure_score(localities_df)

    loc_lookup = localities_df.set_index("locality_name").to_dict(orient="index")

    # Resolve coordinates and geospatial anchors
    resolved_rows = []
    for _, row in df.iterrows():
        rec = row.to_dict()
        loc_name = rec["locality_name"]
        anchor = loc_lookup.get(loc_name)

        lat = rec.get("latitude")
        lon = rec.get("longitude")
        if pd.isna(lat) or pd.isna(lon):
            if anchor is not None:
                lat = float(anchor["latitude"])
                lon = float(anchor["longitude"])
            elif loc_name in LOCALITIES:
                lat = float(LOCALITIES[loc_name]["lat"])
                lon = float(LOCALITIES[loc_name]["lon"])
            else:
                raise ValueError(
                    f"Unknown locality '{loc_name}' without latitude/longitude. "
                    f"Provide coordinates or use one of: {sorted(LOCALITIES.keys())}"
                )
        else:
            lat, lon = float(lat), float(lon)

        rec["latitude"] = lat
        rec["longitude"] = lon
        if "zone" not in rec or pd.isna(rec.get("zone")):
            if anchor is not None:
                rec["zone"] = anchor["zone"]
            else:
                nearest_loc = min(LOCALITIES.keys(), key=lambda k: haversine_km(lat, lon, LOCALITIES[k]["lat"], LOCALITIES[k]["lon"]))
                rec["zone"] = LOCALITIES[nearest_loc]["zone"]

        if pd.isna(rec.get("distance_to_metro_km")):
            rec["distance_to_metro_km"] = float(anchor["distance_to_metro_km"]) if anchor else nearest_distance(lat, lon, METRO_STATIONS)[0]
        if pd.isna(rec.get("distance_to_highway_km")):
            rec["distance_to_highway_km"] = float(anchor["distance_to_highway_km"]) if anchor else nearest_distance(lat, lon, HIGHWAYS)[0]
        if pd.isna(rec.get("distance_to_it_hub_km")):
            rec["distance_to_it_hub_km"] = float(anchor["distance_to_it_hub_km"]) if anchor else nearest_distance(lat, lon, IT_HUBS)[0]
        if pd.isna(rec.get("distance_to_ring_road_km")):
            rec["distance_to_ring_road_km"] = float(anchor["distance_to_ring_road_km"]) if (anchor and "distance_to_ring_road_km" in anchor) else nearest_distance(lat, lon, RING_ROAD_NODES)[0]
        if pd.isna(rec.get("tod_metro_zone")):
            rec["tod_metro_zone"] = int(float(rec["distance_to_metro_km"]) <= 0.5)

        policy_def = LOCALITY_POLICY_DEFAULTS.get(loc_name, {})
        if pd.isna(rec.get("ready_reckoner_psf")):
            base_rr = policy_def.get("base_rr_2019", round(float(rec["price_per_sqft"]) * 0.68, 0))
            rec["ready_reckoner_psf"] = round(base_rr * (1.045 ** max(0, int(rec["year_observed"]) - 2019)), 0)
        if pd.isna(rec.get("govt_scheme_benefit")) or not str(rec.get("govt_scheme_benefit")).strip():
            rec["govt_scheme_benefit"] = policy_def.get("govt_scheme_benefit", "None")
        if pd.isna(rec.get("rera_registered")):
            rec["rera_registered"] = 1
        if pd.isna(rec.get("water_supply_type")) or not str(rec.get("water_supply_type")).strip():
            rec["water_supply_type"] = policy_def.get("water_supply_type", "PMC_PCMC_Piped")
        if pd.isna(rec.get("amenities_tier")) or not str(rec.get("amenities_tier")).strip():
            rec["amenities_tier"] = "Standard"
        if pd.isna(rec.get("rbi_repo_rate_pct")):
            rec["rbi_repo_rate_pct"] = float(RBI_REPO_RATE_BY_YEAR.get(int(rec["year_observed"]), 6.25))

        for col, default_val in [("schools_nearby", 18), ("hospitals_nearby", 9), ("commercial_density", 65.0)]:
            if pd.isna(rec.get(col)):
                rec[col] = float(anchor[col]) if anchor else default_val

        if pd.isna(rec.get("population_growth_pct")):
            rec["population_growth_pct"] = 2.5
        if pd.isna(rec.get("new_projects_count")):
            rec["new_projects_count"] = 4

        rec["data_source"] = "real_user_csv"
        resolved_rows.append(rec)

    out_df = pd.DataFrame(resolved_rows)
    if "infrastructure_score" not in out_df.columns or out_df["infrastructure_score"].isna().any():
        computed_infra = _compute_row_infra_score(out_df)
        if "infrastructure_score" not in out_df.columns:
            out_df["infrastructure_score"] = computed_infra
        else:
            out_df["infrastructure_score"] = out_df["infrastructure_score"].fillna(computed_infra)

    out_df = enrich_dataframe_with_transit(out_df, accessibility_client=accessibility_client)
    if save_path is not None:
        Path(save_path).parent.mkdir(parents=True, exist_ok=True)
        out_df.to_csv(save_path, index=False)
    return out_df


if __name__ == "__main__":
    print("=" * 60)
    print("GeoVerse AI - Data Processing Pipeline")
    print("=" * 60)

    localities_df = build_localities_real()
    localities_df["infrastructure_score"] = compute_infrastructure_score(localities_df)
    localities_df.to_csv(RAW_DIR / "localities_real.csv", index=False)  # re-save with score

    history_df = generate_synthetic_property_history(localities_df)
    properties_df = generate_synthetic_properties(localities_df, history_df)
    master_df = build_master_table(localities_df, history_df, properties_df)

    print("\nDone. Files created:")
    print(" - data/raw/localities_real.csv (REAL)")
    print(" - data/raw/property_history_synthetic.csv (SYNTHETIC, documented)")
    print(" - data/processed/properties_synthetic.csv (SYNTHETIC, documented)")
    print(" - data/processed/master_training_data.csv (MERGED - for ML training)")
