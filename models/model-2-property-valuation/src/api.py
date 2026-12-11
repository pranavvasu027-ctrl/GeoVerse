"""
api.py
======
REST API Microservice & Web UI Host for GeoVerse Model 2 — Property Valuation & Scenario Analysis.

Endpoints:
- GET  /                          Interactive Pune Property Valuation Web Dashboard
- GET  /api/v1/health             Health-check, Provenance & Model Evaluation Metrics
- GET  /api/v1/localities         List verified Pune micro-markets, anchors & Model 3 transit scores
- GET  /api/v1/benchmark          Chronological holdout benchmarks, feature importances & market trends
- POST /api/v1/predict            Single property price valuation, 95% PI, Model 3 transit & SHAP drivers
- POST /api/v1/compare-scenarios  What-if scenario impact & infrastructure delta analysis
- POST /api/v1/retrain            Swap in a real Pune transaction CSV (or reset to built-in dataset)
"""

import hmac
import io
import os
import sys
import threading
from pathlib import Path
import pandas as pd
from flask import Flask, request, jsonify, render_template

try:
    from flask_cors import CORS
    HAS_CORS = True
except ImportError:
    CORS = None
    HAS_CORS = False

SRC_DIR = Path(__file__).parent.resolve()
MODEL2_DIR = SRC_DIR.parent
DATA_DIR = MODEL2_DIR / "data"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from real_geo_data import (
    LOCALITIES,
    METRO_STATIONS,
    IT_HUBS,
    HIGHWAYS,
    RING_ROAD_NODES,
    RBI_REPO_RATE_BY_YEAR,
    LOCALITY_POLICY_DEFAULTS,
)
from data_processing import haversine_km, nearest_distance, ingest_real_property_csv
from valuation_model import (
    PropertyValuationModel,
    VALID_PROPERTY_TYPES,
    VALID_GOVT_SCHEMES,
    VALID_WATER_SUPPLY_TYPES,
    VALID_AMENITIES_TIERS,
    compute_normalized_infra_score,
)

app = Flask(
    __name__,
    template_folder=str(MODEL2_DIR / "templates"),
    static_folder=str(MODEL2_DIR / "static"),
)
app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024  # 10 MB CSV upload cap
MAX_SCENARIOS_PER_REQUEST = 25

if HAS_CORS:
    raw_origins = os.environ.get("ALLOWED_ORIGINS", "*").strip()
    origins = [o.strip() for o in raw_origins.split(",") if o.strip()] if raw_origins != "*" else "*"
    CORS(app, resources={r"/api/*": {"origins": origins}})

# Initialize model pipeline once at startup with reentrant thread lock for concurrent requests/retraining
model_lock = threading.RLock()
valuation_model = PropertyValuationModel()


def _authorize_admin_retrain() -> bool:
    """Enforce optional ADMIN_RETRAIN_TOKEN bearer/header check when configured."""
    expected = os.environ.get("ADMIN_RETRAIN_TOKEN", "").strip()
    if not expected:
        return True
    auth_header = request.headers.get("Authorization", "").strip()
    token = ""
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
    elif request.headers.get("X-Admin-Token"):
        token = request.headers.get("X-Admin-Token", "").strip()
    return bool(token) and hmac.compare_digest(token, expected)


def _active_training_csv() -> Path:
    custom_csv = DATA_DIR / "processed" / "custom_real_training_data.csv"
    with model_lock:
        is_custom = valuation_model.data_source_type == "real_user_csv"
    if is_custom and custom_csv.exists():
        return custom_csv
    return DATA_DIR / "processed" / "master_training_data.csv"


def _load_locality_metrics_map() -> dict:
    loc_csv = DATA_DIR / "raw" / "localities_real.csv"
    if loc_csv.exists():
        df = pd.read_csv(loc_csv)
        return df.set_index("locality_name").to_dict(orient="index")
    return {}


@app.route("/", methods=["GET"])
def index():
    return render_template("index.html")


@app.route("/api/v1/health", methods=["GET"])
def health():
    with model_lock:
        is_synthetic = valuation_model.data_source_type != "real_user_csv"
        payload = {
            "status": "healthy",
            "service": "GeoVerse — Pune Property Price Prediction & Transit Analytics",
            "model_version": valuation_model.version,
            "active_model_name": valuation_model.active_model_name,
            "is_model_loaded": valuation_model.pipeline is not None,
            "evaluation_metrics": valuation_model.metrics,
            "model_comparison": valuation_model.model_comparison,
            "feature_importances": valuation_model.feature_importances,
            "dataset_summary": valuation_model.dataset_summary,
            "localities_count": len(LOCALITIES),
            "model1_service_url": valuation_model.lulc_client.service_url,
            "model3_service_url": valuation_model.accessibility_client.service_url,
            "model_integration_status": {
                "model1_lulc": "pilot_exploratory_connected",
                "model2_valuation": "active",
                "model3_transit": "connected",
            },
            "data_provenance": (
                "trained_on_documented_synthetic_dataset"
                if is_synthetic
                else "trained_on_uploaded_real_dataset"
            ),
            "is_synthetic_training_data": is_synthetic,
            "is_real_registry_transaction": not is_synthetic,
        }
    return jsonify(payload), 200


@app.route("/api/v1/localities", methods=["GET"])
def get_localities():
    loc_metrics = _load_locality_metrics_map()
    active_csv = _active_training_csv()
    latest_psf_by_loc = {}
    latest_rr_by_loc = {}
    if active_csv.exists():
        try:
            df_active = pd.read_csv(active_csv)
            latest_yr = int(df_active["year_observed"].max())
            latest_df = df_active[df_active["year_observed"] == latest_yr]
            latest_psf_by_loc = latest_df.groupby("locality_name")["price_per_sqft"].mean().round(0).to_dict()
            if "ready_reckoner_psf" in latest_df.columns:
                latest_rr_by_loc = latest_df.groupby("locality_name")["ready_reckoner_psf"].mean().round(0).to_dict()
        except Exception:
            latest_psf_by_loc = {}
            latest_rr_by_loc = {}

    localities_list = []
    for name, data in LOCALITIES.items():
        lat, lon = data["lat"], data["lon"]
        anchor = loc_metrics.get(name, {})
        dist_m = anchor.get("distance_to_metro_km")
        near_m = anchor.get("nearest_metro_station")
        if dist_m is None:
            dist_m, near_m = nearest_distance(lat, lon, METRO_STATIONS)

        dist_it = anchor.get("distance_to_it_hub_km")
        near_it = anchor.get("nearest_it_hub")
        if dist_it is None:
            dist_it, near_it = nearest_distance(lat, lon, IT_HUBS)

        dist_hwy = anchor.get("distance_to_highway_km")
        if dist_hwy is None:
            dist_hwy, _ = nearest_distance(lat, lon, HIGHWAYS)

        dist_rr = anchor.get("distance_to_ring_road_km")
        near_rr = anchor.get("nearest_ring_road_node")
        if dist_rr is None or not near_rr:
            dist_rr, near_rr = nearest_distance(lat, lon, RING_ROAD_NODES)

        tod_zone = anchor.get("tod_metro_zone")
        tod_bool = bool(int(tod_zone)) if tod_zone is not None else (float(dist_m) <= 0.5)

        policy_def = LOCALITY_POLICY_DEFAULTS.get(name, {})
        default_rr = round(float(policy_def.get("base_rr_2019", 4500)) * (1.045 ** 5), 0)

        schools = int(anchor.get("schools_nearby", 18))
        hospitals = int(anchor.get("hospitals_nearby", 9))
        commercial = float(anchor.get("commercial_density", 65))
        infra = anchor.get("infrastructure_score")
        if infra is None:
            infra = compute_normalized_infra_score(dist_m, dist_it, commercial, schools, hospitals, dist_hwy)

        transit_ctx = valuation_model.accessibility_client.get_transit_features(lat, lon)
        lulc_ctx = valuation_model.lulc_client.get_lulc_indicators(lat, lon)

        localities_list.append({
            "locality_name": name,
            "latitude": lat,
            "longitude": lon,
            "zone": data["zone"],
            "distance_to_metro_km": round(float(dist_m), 2),
            "nearest_metro_station": near_m,
            "distance_to_it_hub_km": round(float(dist_it), 2),
            "nearest_it_hub": near_it,
            "distance_to_highway_km": round(float(dist_hwy), 2),
            "distance_to_ring_road_km": round(float(dist_rr), 2),
            "nearest_ring_road_node": near_rr,
            "tod_metro_zone": tod_bool,
            "govt_scheme_benefit": policy_def.get("govt_scheme_benefit", "None"),
            "water_supply_type": policy_def.get("water_supply_type", "PMC_PCMC_Piped"),
            "schools_nearby": schools,
            "hospitals_nearby": hospitals,
            "commercial_density": commercial,
            "infrastructure_score": round(float(infra), 2),
            "transit_accessibility_score": round(float(transit_ctx["transit_accessibility_score"]), 1),
            "mean_hub_travel_time_mins": round(float(transit_ctx["mean_hub_travel_time_mins"]), 1),
            "nearest_transit_station": transit_ctx["nearest_transit_station"],
            "isochrone_tier": transit_ctx["isochrone_tier"],
            "integration_transport": transit_ctx["integration_transport"],
            "dominant_lulc_2020": lulc_ctx.get("dominant_lulc_2020"),
            "dominant_lulc_2030": lulc_ctx.get("dominant_lulc_2030"),
            "urban_growth_prob_2020": lulc_ctx.get("urban_growth_prob_2020"),
            "urban_growth_prob_2025": lulc_ctx.get("urban_growth_prob_2025"),
            "urban_growth_prob_2030": lulc_ctx.get("urban_growth_prob_2030"),
            "urban_expansion_delta_1990_2020": lulc_ctx.get("urban_expansion_delta_1990_2020"),
            "projected_expansion_delta_2020_2030": lulc_ctx.get("projected_expansion_delta_2020_2030"),
            "mean_ndvi_2020": lulc_ctx.get("mean_ndvi_2020"),
            "elevation_m": lulc_ctx.get("elevation_m"),
            "lulc_integration_transport": lulc_ctx.get("integration_transport"),
            "latest_avg_psf_inr": latest_psf_by_loc.get(name),
            "latest_avg_rr_psf_inr": latest_rr_by_loc.get(name, default_rr),
        })

    return jsonify({
        "total_localities": len(localities_list),
        "localities": localities_list,
        "supported_property_types": VALID_PROPERTY_TYPES,
        "supported_govt_schemes": VALID_GOVT_SCHEMES,
        "supported_water_supply_types": VALID_WATER_SUPPLY_TYPES,
        "supported_amenities_tiers": VALID_AMENITIES_TIERS,
        "metro_stations": METRO_STATIONS,
        "it_hubs": IT_HUBS,
        "highways": HIGHWAYS,
        "ring_road_nodes": RING_ROAD_NODES,
        "rbi_repo_rate_by_year": RBI_REPO_RATE_BY_YEAR,
    }), 200


@app.route("/api/v1/benchmark", methods=["GET"])
def get_benchmark():
    active_csv = _active_training_csv()
    yearly_trends = []
    if active_csv.exists():
        try:
            df = pd.read_csv(active_csv)
            grp = (
                df.groupby(["year_observed", "locality_name"])["price_per_sqft"]
                .mean()
                .round(0)
                .reset_index()
            )
            yearly_trends = grp.to_dict(orient="records")
        except Exception:
            yearly_trends = []

    with model_lock:
        is_synthetic = valuation_model.data_source_type != "real_user_csv"
        payload = {
            "active_model_name": valuation_model.active_model_name,
            "evaluation_metrics": valuation_model.metrics,
            "model_comparison": valuation_model.model_comparison,
            "feature_importances": valuation_model.feature_importances,
            "dataset_summary": valuation_model.dataset_summary,
            "is_synthetic_training_data": is_synthetic,
            "yearly_trends": yearly_trends,
        }
    return jsonify(payload), 200


@app.route("/api/v1/hotspots", methods=["GET"])
def get_hotspots():
    """Returns future property appreciation forecasts ranked across all Pune micro-markets."""
    try:
        property_type = request.args.get("property_type", "Apartment")
        area_sqft = float(request.args.get("area_sqft", 1100))
        bedrooms = int(request.args.get("bedrooms", 2))
        age = int(request.args.get("property_age_years", 3))
        horizon = int(request.args.get("horizon_years", 5))
        year_obs = request.args.get("year_observed")
        year_val = int(year_obs) if year_obs else None

        with model_lock:
            hotspots = valuation_model.forecast_all_localities(
                property_type=property_type,
                area_sqft=area_sqft,
                bedrooms=bedrooms,
                property_age_years=age,
                horizon_years=horizon,
                year_observed=year_val,
            )
            is_synthetic = valuation_model.data_source_type != "real_user_csv"
        return jsonify({
            "horizon_years": max(1, min(10, horizon)),
            "property_type": property_type,
            "area_sqft": area_sqft,
            "hotspots": hotspots,
            "is_synthetic_training_data": is_synthetic,
        }), 200
    except ValueError as e:
        return jsonify({"error": "Invalid hotspot parameters", "details": str(e)}), 400
    except Exception:
        app.logger.exception("Failed to compute hotspots")
        return jsonify({"error": "Failed to compute hotspots"}), 500


@app.route("/api/v1/predict", methods=["POST"])
def predict():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Invalid or missing JSON payload"}), 400

    try:
        with model_lock:
            result = valuation_model.predict(payload)
        return jsonify(result), 200
    except ValueError as e:
        return jsonify({"error": "Input validation error", "details": str(e)}), 400
    except Exception:
        app.logger.exception("Valuation prediction failed")
        return jsonify({"error": "Valuation prediction failed"}), 500


@app.route("/api/v1/compare-scenarios", methods=["POST"])
def compare_scenarios():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Invalid or missing JSON payload"}), 400

    base_prop = payload.get("base_property")
    scenarios = payload.get("scenarios")

    if not isinstance(base_prop, dict):
        return jsonify({"error": "Missing or invalid 'base_property' dictionary"}), 400
    if not isinstance(scenarios, list) or len(scenarios) == 0:
        return jsonify({"error": "Missing or empty 'scenarios' list"}), 400
    if len(scenarios) > MAX_SCENARIOS_PER_REQUEST:
        return jsonify({"error": f"Too many scenarios; at most {MAX_SCENARIOS_PER_REQUEST} allowed per request"}), 400

    try:
        with model_lock:
            comparison_res = valuation_model.compare_scenarios(base_prop, scenarios)
        return jsonify(comparison_res), 200
    except ValueError as e:
        return jsonify({"error": "Scenario validation error", "details": str(e)}), 400
    except Exception:
        app.logger.exception("Scenario comparison failed")
        return jsonify({"error": "Scenario comparison failed"}), 500


@app.route("/api/v1/retrain", methods=["POST"])
def retrain():
    """
    Allows swapping in a real Pune property transaction CSV (via multipart file upload
    or JSON 'csv_text') or resetting back to the built-in dataset ('reset_default': true).
    """
    if not _authorize_admin_retrain():
        return jsonify({"error": "Unauthorized: invalid or missing admin retrain token."}), 401

    if request.is_json:
        payload = request.get_json(silent=True) or {}
        if payload.get("reset_default"):
            default_csv = DATA_DIR / "processed" / "master_training_data.csv"
            with model_lock:
                metrics = valuation_model.train(data_path=default_csv, save_checkpoint=True)
                resp_payload = {
                    "status": "retrained_default",
                    "active_model_name": valuation_model.active_model_name,
                    "evaluation_metrics": metrics,
                    "model_comparison": valuation_model.model_comparison,
                    "dataset_summary": valuation_model.dataset_summary,
                    "is_synthetic_training_data": True,
                }
            return jsonify(resp_payload), 200
        csv_text = payload.get("csv_text")
        if not csv_text or not isinstance(csv_text, str):
            return jsonify({"error": "Provide multipart CSV 'file', JSON 'csv_text', or 'reset_default': true."}), 400
        csv_source = io.StringIO(csv_text)
    elif "file" in request.files:
        upload = request.files["file"]
        if not upload or not upload.filename:
            return jsonify({"error": "No CSV file uploaded."}), 400
        if not upload.filename.lower().endswith(".csv"):
            return jsonify({"error": "Only .csv files are supported."}), 400
        raw_bytes = upload.read()
        csv_source = io.StringIO(raw_bytes.decode("utf-8-sig"))
    else:
        return jsonify({"error": "Unsupported request format. Upload a .csv file or JSON payload."}), 400

    try:
        custom_path = DATA_DIR / "processed" / "custom_real_training_data.csv"
        with model_lock:
            df_real = ingest_real_property_csv(
                csv_source,
                accessibility_client=valuation_model.accessibility_client,
                save_path=custom_path,
            )
            metrics = valuation_model.train(df_override=df_real, save_checkpoint=True)
            resp_payload = {
                "status": "retrained_real_csv",
                "active_model_name": valuation_model.active_model_name,
                "evaluation_metrics": metrics,
                "model_comparison": valuation_model.model_comparison,
                "dataset_summary": valuation_model.dataset_summary,
                "is_synthetic_training_data": False,
            }
        return jsonify(resp_payload), 200
    except ValueError as e:
        return jsonify({"error": "Invalid CSV dataset", "details": str(e)}), 400
    except Exception:
        app.logger.exception("Retraining failed")
        return jsonify({"error": "Retraining failed"}), 500


@app.route("/api/v1/lulc/summary", methods=["GET"])
def lulc_summary():
    """Returns Model 1 LULC summary, epoch shares, and readiness status."""
    with model_lock:
        data = valuation_model.lulc_client.get_summary()
    return jsonify(data), 200


@app.route("/api/v1/lulc/surface", methods=["GET"])
def lulc_surface():
    """Returns Model 1 spatial surface points for the requested epoch."""
    try:
        epoch = int(request.args.get("epoch", 2020))
        limit = int(request.args.get("limit", 1340))
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid epoch or limit parameter"}), 400
    with model_lock:
        data = valuation_model.lulc_client.get_surface_points(epoch=epoch, limit=limit)
    return jsonify(data), 200


@app.route("/api/v1/lulc/query", methods=["POST"])
def lulc_query():
    """Queries Model 1 LULC & 1990->2020 urban expansion context for (lat, lon)."""
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Invalid or missing JSON payload"}), 400
    try:
        lat = float(payload.get("lat"))
        lon = float(payload.get("lon"))
    except (TypeError, ValueError):
        return jsonify({"error": "Valid numeric 'lat' and 'lon' are required"}), 400
    if not (17.8 <= lat <= 19.5 and 73.0 <= lon <= 75.3):
        return jsonify({"error": f"Coordinates ({lat}, {lon}) outside Pune District envelope"}), 400
    with model_lock:
        data = valuation_model.lulc_client.get_lulc_indicators(lat, lon)
    return jsonify(data), 200


@app.route("/api/v1/m3/locations", methods=["GET"])
def m3_locations():
    """Returns Model 3 63-node transit graph locations, coordinates & weather."""
    from model3_proxy import fetch_model3_locations
    data, code = fetch_model3_locations()
    return jsonify(data), code


@app.route("/api/v1/m3/route", methods=["POST"])
def m3_route():
    """Executes Model 3 C++ A*/TSP routing with optional Model 1 growth friction."""
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Invalid or missing JSON payload"}), 400
    from model3_proxy import compute_model3_route
    data, code = compute_model3_route(payload)
    return jsonify(data), code


@app.route("/api/v1/m3/nearest", methods=["POST"])
def m3_nearest():
    """Finds nearest Pune/PCMC transit node using Model 3 C++ KD-Tree."""
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Invalid or missing JSON payload"}), 400
    from model3_proxy import compute_model3_nearest
    data, code = compute_model3_nearest(payload)
    return jsonify(data), code


@app.route("/api/v1/m3/accessibility", methods=["POST"])
def m3_accessibility():
    """Computes Model 3 regional hub travel times and composite accessibility score."""
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Invalid or missing JSON payload"}), 400
    from model3_proxy import compute_model3_accessibility
    data, code = compute_model3_accessibility(payload)
    return jsonify(data), code


@app.route("/api/v1/m3/health", methods=["GET"])
def m3_health():
    """Returns Model 3 C++ binary availability and node count."""
    from model3_proxy import fetch_model3_health
    data, code = fetch_model3_health()
    return jsonify(data), code


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5001))
    debug_mode = os.environ.get("FLASK_DEBUG", "False").lower() == "true"
    app.run(host="0.0.0.0", port=port, debug=debug_mode)
