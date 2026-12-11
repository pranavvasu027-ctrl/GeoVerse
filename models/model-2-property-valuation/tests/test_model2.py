import pytest
import math
import sys
from pathlib import Path
import pandas as pd

# Add src to path
SRC_DIR = Path(__file__).parent.parent / "src"
sys.path.insert(0, str(SRC_DIR))

from real_geo_data import LOCALITIES, METRO_STATIONS, IT_HUBS, HIGHWAYS
from data_processing import haversine_km, nearest_distance, compute_infrastructure_score
from valuation_model import PropertyValuationModel, compute_normalized_infra_score
from api import app as model2_app
from accessibility_client import AccessibilityClient

DATA_DIR = Path(__file__).parent.parent / "data"


def test_haversine_properties():
    # Identical points
    assert haversine_km(18.5204, 73.8567, 18.5204, 73.8567) == 0.0
    # Symmetry
    d1 = haversine_km(18.5204, 73.8567, 18.5908, 73.7392)
    d2 = haversine_km(18.5908, 73.7392, 18.5204, 73.8567)
    assert abs(d1 - d2) < 1e-6
    # Plausible distance within Pune (~14-16 km between Swargate/Centre and Hinjawadi)
    assert 12.0 < d1 < 18.0


def test_geo_coordinate_bounds():
    # Pune latitude bounds: 18.3 to 18.8, longitude: 73.6 to 74.2
    for name, data in LOCALITIES.items():
        assert 18.0 <= data["lat"] <= 19.0, f"Invalid lat for {name}"
        assert 73.0 <= data["lon"] <= 74.5, f"Invalid lon for {name}"
        assert "zone" in data

    for name, data in METRO_STATIONS.items():
        assert 18.0 <= data["lat"] <= 19.0, f"Invalid lat for metro {name}"
        assert 73.0 <= data["lon"] <= 74.5, f"Invalid lon for metro {name}"

    for name, data in IT_HUBS.items():
        assert 18.0 <= data["lat"] <= 19.0, f"Invalid lat for IT hub {name}"
        assert 73.0 <= data["lon"] <= 74.5, f"Invalid lon for IT hub {name}"

    for name, data in HIGHWAYS.items():
        assert 18.0 <= data["lat"] <= 19.0, f"Invalid lat for highway {name}"
        assert 73.0 <= data["lon"] <= 74.5, f"Invalid lon for highway {name}"


def test_nearest_distance():
    # Nearest metro to Vanaz station coordinates should be Vanaz
    dist, name = nearest_distance(18.5023, 73.8080, METRO_STATIONS)
    assert name == "Vanaz"
    assert dist == 0.0


def test_infrastructure_score_calculation():
    sample_df = pd.DataFrame([{
        "locality_name": "TestLocality",
        "distance_to_metro_km": 1.0,
        "distance_to_highway_km": 2.0,
        "distance_to_it_hub_km": 3.0,
        "schools_nearby": 15,
        "hospitals_nearby": 8,
        "commercial_density": 25
    }])
    scores = compute_infrastructure_score(sample_df)
    assert len(scores) == 1
    score = scores.iloc[0]
    # Score is bounded between 0 and 100
    assert 0.0 <= score <= 100.0


def test_localities_real_csv_integrity():
    csv_path = DATA_DIR / "raw" / "localities_real.csv"
    assert csv_path.exists(), "localities_real.csv not found"
    df = pd.read_csv(csv_path)
    required_cols = [
        "locality_name", "latitude", "longitude", "zone",
        "distance_to_metro_km", "distance_to_highway_km", "distance_to_it_hub_km"
    ]
    for col in required_cols:
        assert col in df.columns, f"Missing required column {col}"
    assert len(df) >= 10, "Expected at least 10 localities"


def test_master_training_data_schema():
    csv_path = DATA_DIR / "processed" / "master_training_data.csv"
    assert csv_path.exists(), "master_training_data.csv not found"
    df = pd.read_csv(csv_path)
    assert len(df) > 0, "master_training_data.csv is empty"
    expected_cols = [
        "locality_name", "year_observed", "property_type", "area_sqft",
        "bedrooms", "price", "price_per_sqft", "future_price"
    ]
    for col in expected_cols:
        assert col in df.columns, f"Missing column {col} in master training data"


# =============================================================================
# Valuation Model ML, Scenario Impact & API Microservice Tests
# =============================================================================

@pytest.fixture
def m2_client():
    model2_app.config["TESTING"] = True
    with model2_app.test_client() as client:
        yield client


def test_property_valuation_model_training_and_metrics():
    """Verifies that the valuation pipeline trains with time-consistent split and reaches valid metrics."""
    model = PropertyValuationModel()
    assert model.pipeline is not None
    assert "r2_score" in model.metrics
    assert model.metrics["r2_score"] > 0.65
    assert model.metrics["evaluation_holdout_year"] == 2024
    assert model.metrics["train_samples"] > 0
    assert model.metrics["test_samples"] > 0


def test_property_valuation_prediction_and_provenance():
    """Verifies single property valuation, 95% prediction intervals, and synthetic data provenance labeling."""
    model = PropertyValuationModel()
    pred = model.predict({
        "locality_name": "Baner",
        "property_type": "Apartment",
        "area_sqft": 1000,
        "bedrooms": 2,
        "property_age_years": 5
    })
    assert pred["estimated_valuation_inr"] > 0
    assert pred["price_per_sqft_inr"] > 0
    assert pred["prediction_interval_95"]["lower_bound_inr"] < pred["estimated_valuation_inr"]
    assert pred["prediction_interval_95"]["upper_bound_inr"] > pred["estimated_valuation_inr"]
    assert pred["future_valuation_1yr_inr"] > pred["estimated_valuation_inr"]
    assert pred["model_metadata"]["is_synthetic_training_data"] is True
    assert pred["model_metadata"]["is_real_registry_transaction"] is False
    assert pred["model_metadata"]["data_provenance"] == "trained_on_documented_synthetic_dataset"


def test_property_valuation_input_validation():
    """Verifies that invalid property inputs raise informative ValueErrors."""
    model = PropertyValuationModel()
    # 1. Invalid negative or zero area
    with pytest.raises(ValueError) as exc:
        model.predict({"locality_name": "Baner", "area_sqft": -100})
    assert "area_sqft must be between" in str(exc.value)

    # 2. Invalid property type
    with pytest.raises(ValueError) as exc2:
        model.predict({"locality_name": "Baner", "area_sqft": 1000, "property_type": "Castle"})
    assert "property_type must be one of" in str(exc2.value)

    # 3. Invalid bedrooms
    with pytest.raises(ValueError) as exc3:
        model.predict({"locality_name": "Baner", "area_sqft": 1000, "bedrooms": 0})
    assert "bedrooms must be between" in str(exc3.value)


def test_scenario_comparison_what_if_analysis():
    """Verifies what-if scenario comparison across infrastructure, renovation, and area expansion."""
    model = PropertyValuationModel()
    base = {
        "locality_name": "Wakad",
        "property_type": "Apartment",
        "area_sqft": 1000,
        "bedrooms": 2,
        "property_age_years": 10,
        "distance_to_metro_km": 3.5
    }
    scenarios = [
        {"scenario_name": "Metro Extension Added", "modifications": {"distance_to_metro_km": 0.3}},
        {"scenario_name": "Renovation / Structural Reset", "modifications": {"property_age_years": 0}},
        {"scenario_name": "Area Expansion to 1400 sqft", "modifications": {"area_sqft": 1400, "bedrooms": 3}}
    ]
    res = model.compare_scenarios(base, scenarios)
    assert res["total_scenarios_evaluated"] == 3
    sc_list = res["scenarios"]

    # Renovation resets age -> valuation increases
    renov_sc = next(s for s in sc_list if s["scenario_name"] == "Renovation / Structural Reset")
    assert renov_sc["delta_inr"] > 0
    assert renov_sc["delta_pct"] > 0
    assert "renovation" in renov_sc["primary_driver"].lower()

    # Area expansion -> valuation increases substantially
    area_sc = next(s for s in sc_list if s["scenario_name"] == "Area Expansion to 1400 sqft")
    assert area_sc["delta_inr"] > 1000000
    assert area_sc["delta_pct"] > 25.0


def test_model2_api_endpoints(m2_client):
    """Verifies all REST API endpoints for Model 2 microservice."""
    # 1. Health
    res_h = m2_client.get("/api/v1/health")
    assert res_h.status_code == 200
    data_h = res_h.get_json()
    assert data_h["status"] == "healthy"
    assert data_h["is_model_loaded"] is True

    # 2. Localities
    res_loc = m2_client.get("/api/v1/localities")
    assert res_loc.status_code == 200
    data_loc = res_loc.get_json()
    assert data_loc["total_localities"] >= 10

    # 3. Predict endpoint
    res_p = m2_client.post("/api/v1/predict", json={
        "locality_name": "Hinjawadi",
        "property_type": "Apartment",
        "area_sqft": 950,
        "bedrooms": 2
    })
    assert res_p.status_code == 200
    data_p = res_p.get_json()
    assert "estimated_valuation_inr" in data_p

    # 4. Predict validation failure
    res_err = m2_client.post("/api/v1/predict", json={"locality_name": "Hinjawadi", "area_sqft": -50})
    assert res_err.status_code == 400
    assert "Input validation error" in res_err.get_json()["error"]

    # 5. Compare scenarios endpoint
    res_sc = m2_client.post("/api/v1/compare-scenarios", json={
        "base_property": {
            "locality_name": "Baner",
            "property_type": "Apartment",
            "area_sqft": 1000,
            "bedrooms": 2
        },
        "scenarios": [
            {"scenario_name": "Renovation", "modifications": {"property_age_years": 0}}
        ]
    })
    assert res_sc.status_code == 200
    data_sc = res_sc.get_json()
    assert data_sc["total_scenarios_evaluated"] == 1


def test_accessibility_client_integration():
    """Verifies that Model 2 successfully interfaces with Model 3 accessibility engine."""
    client = AccessibilityClient()
    res = client.get_accessibility_indicators(18.5204, 73.8567)
    assert "nearest_station" in res
    assert "accessibility_score" in res
    assert 0.0 <= res["accessibility_score"] <= 100.0
    assert "hub_travel_times_mins" in res
    assert res["integration_transport"] in ["direct_in_process_module", "rest_api", "offline_haversine_fallback"]


def test_accessibility_client_respects_env_var(monkeypatch):
    """Verifies AccessibilityClient reads MODEL3_SERVICE_URL when service_url is omitted."""
    monkeypatch.setenv("MODEL3_SERVICE_URL", "http://custom-model3:7777/")
    client = AccessibilityClient()
    assert client.service_url == "http://custom-model3:7777"


def test_upgraded_model_benchmark_and_explanations():
    """Verifies multi-model benchmark, strong 2024 holdout accuracy, transit wiring, and SHAP/drivers."""
    model = PropertyValuationModel()
    assert len(model.model_comparison) >= 3
    assert model.metrics["r2_score"] >= 0.90
    assert model.metrics["mape_pct"] <= 12.0
    assert len(model.feature_importances) > 0

    pred = model.predict({
        "locality_name": "Baner",
        "property_type": "Apartment",
        "area_sqft": 1100,
        "bedrooms": 2,
        "property_age_years": 4,
    })
    assert "accessibility_context" in pred
    assert 0.0 <= pred["accessibility_context"]["transit_accessibility_score"] <= 100.0
    assert "Nigdi (Bhakti Shakti)" in pred["accessibility_context"]["hub_travel_times_mins"] or "Pune Railway Station" in pred["accessibility_context"]["hub_travel_times_mins"]

    contrib = pred["feature_contributions"]
    assert len(contrib["top_drivers"]) > 0
    assert "impact_inr" in contrib["top_drivers"][0]

    projs = pred["future_projections"]
    assert len(projs) == 6  # Years 0..5
    assert projs[0]["estimated_valuation_inr"] == pred["estimated_valuation_inr"]
    assert projs[1]["estimated_valuation_inr"] == pred["future_valuation_1yr_inr"]
    assert projs[-1]["estimated_valuation_inr"] > projs[0]["estimated_valuation_inr"]
    assert (projs[-1]["upper_bound_inr"] - projs[-1]["lower_bound_inr"]) > (projs[0]["upper_bound_inr"] - projs[0]["lower_bound_inr"])


def test_hotspots_endpoint(m2_client):
    """Verifies /api/v1/hotspots ranks all 10 Pune micro-markets over a future horizon."""
    res = m2_client.get("/api/v1/hotspots?property_type=Apartment&area_sqft=1100&horizon_years=5")
    assert res.status_code == 200
    data = res.get_json()
    assert data["horizon_years"] == 5
    assert len(data["hotspots"]) == 10
    gains = [row["cumulative_gain_pct"] for row in data["hotspots"]]
    assert gains == sorted(gains, reverse=True)
    assert all(row["future_valuation_inr"] > row["current_valuation_inr"] for row in data["hotspots"])


def test_real_csv_ingestion_and_retrain_endpoint(m2_client, tmp_path):
    """Verifies real CSV ingestion helper and /api/v1/retrain + Web UI + benchmark endpoints."""
    import api as api_module
    from data_processing import ingest_real_property_csv

    csv_text = "\n".join([
        "locality_name,year,property_type,area_sqft,bedrooms,property_age_years,price",
        "Baner,2022,Apartment,1000,2,3,9800000",
        "Baner,2023,Apartment,1200,3,2,12600000",
        "Hinjawadi,2022,Apartment,950,2,4,7125000",
        "Hinjawadi,2023,Villa,2200,4,1,21560000",
        "Kharadi,2023,Row House,1600,3,5,15200000",
        "Wakad,2023,Apartment,1050,2,3,8400000",
        "Baner,2024,Apartment,1100,2,2,12320000",
        "Hinjawadi,2024,Apartment,1000,2,3,8500000",
        "Kharadi,2024,Apartment,1200,3,2,11640000",
        "Wakad,2024,Apartment,1100,2,2,9350000",
    ])
    csv_file = tmp_path / "real_sample.csv"
    csv_file.write_text(csv_text, encoding="utf-8")

    df_real = ingest_real_property_csv(csv_file)
    assert len(df_real) == 10
    assert (df_real["data_source"] == "real_user_csv").all()
    assert "transit_accessibility_score" in df_real.columns
    assert df_real["price_per_sqft"].notna().all()

    # Check Web UI and benchmark endpoint
    res_ui = m2_client.get("/")
    assert res_ui.status_code == 200
    assert b"GeoVerse" in res_ui.data

    res_bench = m2_client.get("/api/v1/benchmark")
    assert res_bench.status_code == 200
    assert len(res_bench.get_json()["model_comparison"]) >= 3

    # Test /api/v1/retrain with real CSV and restore default cleanly afterwards
    original_model = api_module.valuation_model
    temp_model = PropertyValuationModel(model_path=tmp_path / "temp_model.joblib")
    api_module.valuation_model = temp_model
    try:
        res_retrain = m2_client.post("/api/v1/retrain", json={"csv_text": csv_text})
        assert res_retrain.status_code == 200
        rdata = res_retrain.get_json()
        assert rdata["is_synthetic_training_data"] is False
        assert rdata["status"] == "retrained_real_csv"

        res_h = m2_client.get("/api/v1/health")
        assert res_h.get_json()["is_synthetic_training_data"] is False
        assert res_h.get_json()["is_real_registry_transaction"] is True
    finally:
        api_module.valuation_model = original_model
        custom_saved = DATA_DIR / "processed" / "custom_real_training_data.csv"
        if custom_saved.exists():
            custom_saved.unlink()


def test_policy_statutory_civic_features_and_localities_endpoint(m2_client):
    """Verifies Ready Reckoner, Ring Road, TOD, MahaRERA, Water, Amenities & RBI Repo metadata."""
    res_loc = m2_client.get("/api/v1/localities")
    assert res_loc.status_code == 200
    loc_data = res_loc.get_json()
    assert "ring_road_nodes" in loc_data
    assert "supported_govt_schemes" in loc_data
    assert "supported_water_supply_types" in loc_data
    assert "supported_amenities_tiers" in loc_data
    assert all(l["schools_nearby"] > 0 and l["hospitals_nearby"] > 0 and l["commercial_density"] > 0 for l in loc_data["localities"])
    assert all("distance_to_ring_road_km" in l and "tod_metro_zone" in l and "latest_avg_rr_psf_inr" in l for l in loc_data["localities"])

    res_pred = m2_client.post("/api/v1/predict", json={
        "locality_name": "Baner",
        "property_type": "Apartment",
        "area_sqft": 1100,
        "bedrooms": 2,
        "property_age_years": 3,
        "distance_to_metro_km": 0.35,
        "amenities_tier": "Premium_Gated",
        "rera_registered": 1,
    })
    assert res_pred.status_code == 200
    pred = res_pred.get_json()
    assert pred["tod_metro_zone"] is True
    assert pred["rera_registered"] is True
    assert pred["amenities_tier"] == "Premium_Gated"
    assert pred["ready_reckoner_psf_inr"] > 0
    assert pred["distance_to_ring_road_km"] >= 0
    assert 1.0 <= pred["rbi_repo_rate_pct"] <= 15.0


def test_policy_and_civic_scenario_impacts(m2_client):
    """Verifies directional realism for Govt schemes, MahaRERA, civic water, amenities & age."""
    res = m2_client.post("/api/v1/compare-scenarios", json={
        "base_property": {
            "locality_name": "Wakad",
            "property_type": "Apartment",
            "area_sqft": 1100,
            "bedrooms": 2,
            "property_age_years": 6,
            "amenities_tier": "Standard",
            "water_supply_type": "PMC_PCMC_Piped",
            "rera_registered": 1,
            "govt_scheme_benefit": "None",
        },
        "scenarios": [
            {"scenario_name": "Premium Gated", "modifications": {"amenities_tier": "Premium_Gated"}},
            {"scenario_name": "Smart City", "modifications": {"govt_scheme_benefit": "Smart_City_Zone"}},
            {"scenario_name": "Tanker Risk", "modifications": {"water_supply_type": "Tanker_Dependent"}},
            {"scenario_name": "Non-RERA", "modifications": {"rera_registered": 0}},
            {"scenario_name": "Renovation", "modifications": {"property_age_years": 0}},
        ],
    })
    assert res.status_code == 200
    by_name = {sc["scenario_name"]: sc for sc in res.get_json()["scenarios"]}
    assert by_name["Premium Gated"]["delta_inr"] > 0
    assert by_name["Smart City"]["delta_inr"] > 0
    assert by_name["Tanker Risk"]["delta_inr"] < 0
    assert by_name["Non-RERA"]["delta_inr"] < 0
    assert by_name["Renovation"]["delta_inr"] > 0


def test_input_validation_bounds_nan_and_security(m2_client, monkeypatch, tmp_path):
    """Verifies coordinate bounds, NaN/tiny area rejection, scenario cap, real growth & optional retrain auth."""
    # Area < 10 rejected
    res_tiny = m2_client.post("/api/v1/predict", json={
        "locality_name": "Baner", "property_type": "Apartment", "area_sqft": 5, "bedrooms": 2, "property_age_years": 2
    })
    assert res_tiny.status_code == 400

    # Non-finite string rejected
    res_nan = m2_client.post("/api/v1/predict", json={
        "locality_name": "Baner", "property_type": "Apartment", "area_sqft": "NaN", "bedrooms": 2, "property_age_years": 2
    })
    assert res_nan.status_code == 400

    # Out-of-Pune coordinates rejected
    res_oob = m2_client.post("/api/v1/predict", json={
        "property_type": "Apartment", "area_sqft": 1000, "bedrooms": 2, "property_age_years": 2,
        "latitude": 28.6139, "longitude": 77.2090,
    })
    assert res_oob.status_code == 400

    # Invalid civic category rejected
    res_cat = m2_client.post("/api/v1/predict", json={
        "locality_name": "Baner", "property_type": "Apartment", "area_sqft": 1000, "bedrooms": 2,
        "property_age_years": 2, "water_supply_type": "UnknownSource",
    })
    assert res_cat.status_code == 400

    # Too many scenarios capped at 25
    res_cap = m2_client.post("/api/v1/compare-scenarios", json={
        "base_property": {"locality_name": "Baner", "property_type": "Apartment", "area_sqft": 1000, "bedrooms": 2, "property_age_years": 2},
        "scenarios": [{"scenario_name": f"S{i}", "modifications": {"property_age_years": 0}} for i in range(26)],
    })
    assert res_cap.status_code == 400

    # Optional ADMIN_RETRAIN_TOKEN check
    monkeypatch.setenv("ADMIN_RETRAIN_TOKEN", "top-secret-token")
    res_unauth = m2_client.post("/api/v1/retrain", json={"reset_default": True})
    assert res_unauth.status_code == 401
    res_bad = m2_client.post("/api/v1/retrain", headers={"Authorization": "Bearer wrong"}, json={"reset_default": True})
    assert res_bad.status_code == 401

    # Verify learned year trend when training on a real CSV
    import io
    from data_processing import ingest_real_property_csv
    csv_text = "\n".join([
        "locality_name,year,property_type,area_sqft,bedrooms,property_age_years,price",
        "Baner,2021,Apartment,1000,2,2,8000000",
        "Hinjawadi,2021,Apartment,1000,2,2,6500000",
        "Baner,2022,Apartment,1000,2,2,8800000",
        "Hinjawadi,2022,Apartment,1000,2,2,7150000",
        "Baner,2023,Apartment,1000,2,2,9680000",
        "Hinjawadi,2023,Apartment,1000,2,2,7865000",
        "Baner,2024,Apartment,1000,2,2,10648000",
        "Hinjawadi,2024,Apartment,1000,2,2,8651500",
    ])
    df_real = ingest_real_property_csv(io.StringIO(csv_text))
    temp_model = PropertyValuationModel(model_path=tmp_path / "real_growth.joblib")
    temp_model.train(df_override=df_real, save_checkpoint=False)
    assert temp_model.data_source_type == "real_user_csv"
    assert temp_model.real_growth_rate is not None
    assert 0.04 <= temp_model.real_growth_rate <= 0.16


def test_dashboard_four_tab_structure_and_model3_tab(m2_client):
    """Verifies 4-tab layout: (1) Future Predictor + folded What-If Sim, (2) Hotspots, (3) Model 3 Auxiliary Engine, (4) Benchmarks & Data."""
    res = m2_client.get("/")
    assert res.status_code == 200
    html = res.data.decode("utf-8")

    # Verify exact 4 top nav tabs in order
    pos_predict = html.index('data-tab="predict"')
    pos_hotspots = html.index('data-tab="hotspots"')
    pos_model3 = html.index('data-tab="model3"')
    pos_benchmark = html.index('data-tab="benchmark"')
    assert pos_predict < pos_hotspots < pos_model3 < pos_benchmark
    assert 'data-tab="scenarios"' not in html

    assert "Model 3 Auxiliary Engine" in html
    assert "Benchmarks &amp; Data" in html

    # Verify What-If simulator is folded inside Tab 1 before Tab 2 starts
    pos_tab2_section = html.index('id="tab-hotspots"')
    pos_whatif = html.index('id="whatif-simulator-section"')
    assert html.index('id="tab-predict"') < pos_whatif < pos_tab2_section
    assert 'id="tab-model3"' in html


def test_model3_auxiliary_endpoints_and_fallback(m2_client, monkeypatch):
    """Verifies Model 3 auxiliary REST endpoints (/meta, /nearest, /route, /accessibility) and offline fallback."""
    import model3_bridge

    # 1. Benchmark includes Model 3 & Model 1 overview metadata
    res_bench = m2_client.get("/api/v1/benchmark")
    assert res_bench.status_code == 200
    bench = res_bench.get_json()
    assert bench["model3_network_summary"]["total_nodes"] == 63
    assert bench["model3_network_summary"]["total_edges"] > 0
    assert bench["model1_status"]["status"] == "frozen_reference_ready"

    # 2. Metadata endpoint
    res_meta = m2_client.get("/api/v1/model3/meta")
    assert res_meta.status_code == 200
    meta = res_meta.get_json()
    assert meta["total_nodes"] == 63
    assert len(meta["locations"]) == 63
    assert "Baner" in meta["coordinates"]
    assert "weather" in meta

    # 3. Nearest station lookup + validation
    res_near = m2_client.post("/api/v1/model3/nearest", json={"lat": 18.5590, "lon": 73.7868})
    assert res_near.status_code == 200
    near = res_near.get_json()
    assert near["nearest_node"] == "Baner"
    assert near["first_mile"]["mode"] in ("Walk", "Auto")

    res_near_oob = m2_client.post("/api/v1/model3/nearest", json={"lat": 28.6139, "lon": 77.2090})
    assert res_near_oob.status_code == 400

    # 4. Route calculation (eco preference + TSP multi-stop + simulated traffic)
    res_route = m2_client.post("/api/v1/model3/route", json={
        "source": "Baner",
        "destination": "Pune Railway Station",
        "preference": "eco",
        "waypoints": ["Shivaji Nagar", "Deccan Gymkhana"],
        "optimizeTSP": True,
        "traffic": True,
    })
    assert res_route.status_code == 200
    route = res_route.get_json()
    assert route["preference"] == "eco"
    assert route["is_simulated_traffic"] is True
    assert route["trafficAlert"] is True
    assert len(route["orderedStops"]) >= 4
    assert len(route["path"]) >= 2
    assert "coords" in route["path"][0]

    # Route validation error
    res_same = m2_client.post("/api/v1/model3/route", json={"source": "Baner", "destination": "Baner"})
    assert res_same.status_code == 400

    # 5. Accessibility profile lookup
    res_acc = m2_client.post("/api/v1/model3/accessibility", json={"location": "Baner"})
    assert res_acc.status_code == 200
    acc = res_acc.get_json()
    assert 0.0 <= acc["accessibility_score"] <= 100.0
    assert "Pune Railway Station" in acc["hub_travel_times_mins"]

    # 6. Graceful fallback when native binary is absent
    monkeypatch.setattr(model3_bridge, "_resolve_binary_path", lambda: None)
    res_fb_route = m2_client.post("/api/v1/model3/route", json={
        "source": "Baner",
        "destination": "Swargate",
        "preference": "time",
        "traffic": False,
    })
    assert res_fb_route.status_code == 200
    fb_route = res_fb_route.get_json()
    assert fb_route["is_fallback"] is True
    assert fb_route["data_provenance"] == "python_haversine_fallback"

    res_fb_near = m2_client.post("/api/v1/model3/nearest", json={"lat": 18.5204, "lon": 73.8567})
    assert res_fb_near.status_code == 200
    assert res_fb_near.get_json()["is_fallback"] is True


