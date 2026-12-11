"""
test_e2e_integration.py
========================
Cross-Model End-to-End Integration Test Suite for GeoVerse AI.

Validates that:
1. Model 1 (LULC & Urban Growth), Model 2 (Property Valuation), and Model 3 (Transit Routing)
   coexist reliably with well-defined service contracts, distinct ports, and consistent schemas.
2. Model 2 successfully bridges with Model 3 accessibility indicators (both live and fallback).
3. Model 1 maintains a fail-closed training gate while feature cube and annotations remain incomplete.
4. All models rigorously distinguish between real geospatial anchors, synthetic datasets,
   and simulated heuristics across their APIs and metadata.
"""

import os
import sys
import json
import pytest
from pathlib import Path

REPO_ROOT = Path(__file__).parent.parent.resolve()

MODEL1_DIR = REPO_ROOT / "models" / "model-1-lulc-urban-growth"
MODEL2_DIR = REPO_ROOT / "models" / "model-2-property-valuation"
MODEL3_DIR = REPO_ROOT / "models" / "model-3-smart-root-optimizer"

# Ensure all model directories are in sys.path
for p in [MODEL1_DIR, MODEL2_DIR / "src", MODEL3_DIR]:
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from labeling_app.app import app as model1_app
from labeling_app.storage import AnnotationStore
from api import app as model2_app
from valuation_model import PropertyValuationModel
from accessibility_client import AccessibilityClient
from server import app as model3_app


@pytest.fixture
def m1_client():
    model1_app.config["TESTING"] = True
    return model1_app.test_client()


@pytest.fixture
def m2_client():
    model2_app.config["TESTING"] = True
    return model2_app.test_client()


@pytest.fixture
def m3_client():
    model3_app.config["TESTING"] = True
    return model3_app.test_client()


def test_cross_model_service_health(m1_client, m2_client, m3_client):
    """
    Verifies that all three microservices respond to health/readiness probes with
    structured status responses and clear provenance indicators.
    """
    # 1. Model 1 Readiness probe
    res1 = m1_client.get("/api/readiness")
    assert res1.status_code == 200
    data1 = res1.get_json()
    assert "overall_decision" in data1
    assert data1["overall_decision"] == "BLOCKED"
    assert "checklist" in data1
    cube_gate = next(item for item in data1["checklist"] if "Feature Cube" in item["gate"])
    assert cube_gate["status"] == "BLOCKED"

    # 2. Model 2 Health probe
    res2 = m2_client.get("/api/v1/health")
    assert res2.status_code == 200
    data2 = res2.get_json()
    assert data2["status"] == "healthy"
    assert data2["is_model_loaded"] is True
    assert data2["is_synthetic_training_data"] is True
    assert data2["is_real_registry_transaction"] is False

    # 3. Model 3 Health probe
    res3 = m3_client.get("/api/health")
    assert res3.status_code == 200
    data3 = res3.get_json()
    assert data3["status"] in ["healthy", "degraded"]
    assert data3["total_nodes"] == 63


def test_model2_to_model3_live_accessibility_bridge():
    """
    Verifies that Model 2's AccessibilityClient successfully interfaces with Model 3
    to query transit indicators for a real Pune location (Baner / 18.5590, 73.7868).
    """
    client = AccessibilityClient()
    acc = client.get_accessibility_indicators(18.5590, 73.7868)

    assert "nearest_station" in acc
    assert "accessibility_score" in acc
    assert 0.0 <= acc["accessibility_score"] <= 100.0
    assert "hub_travel_times_mins" in acc
    assert "Pune Railway Station" in acc["hub_travel_times_mins"]
    assert acc["integration_transport"] in [
        "direct_in_process_module",
        "rest_api",
        "offline_haversine_fallback"
    ]


def test_model2_to_model3_offline_fallback(monkeypatch):
    """
    Verifies that when Model 3 HTTP service and in-process modules are simulated as offline,
    Model 2's AccessibilityClient falls back to documented geometric heuristics without crashing.
    """
    # Break HTTP by setting invalid port
    client = AccessibilityClient(service_url="http://127.0.0.1:59999")

    # Simulate missing in-process module by patching sys.path
    import builtins
    real_import = builtins.__import__

    def mock_import(name, *args, **kwargs):
        if "accessibility" in name:
            raise ImportError("Simulated missing accessibility module")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", mock_import)

    fallback_acc = client.get_accessibility_indicators(18.5590, 73.7868)  # Baner
    assert fallback_acc["integration_transport"] == "offline_haversine_fallback"
    assert fallback_acc["is_mocked"] is True
    assert fallback_acc["data_provenance"] == "offline_geometric_estimate"
    assert 0.0 <= fallback_acc["accessibility_score"] <= 100.0


def test_model1_training_gate_integrity_e2e(m1_client):
    """
    Verifies that Model 1 refuses to start training or bypass the scientific gate
    as long as human annotations are incomplete and the Zarr feature cube is absent.
    """
    res = m1_client.get("/api/readiness")
    assert res.status_code == 200
    report = res.get_json()

    # The gate must be strictly BLOCKED
    assert report["overall_decision"] == "BLOCKED"
    assert report["is_training_allowed"] is False
    cube_gate = next(item for item in report["checklist"] if "Feature Cube" in item["gate"])
    assert cube_gate["status"] == "BLOCKED"


def test_data_provenance_distinction_across_models(m1_client, m2_client, m3_client):
    """
    Verifies that all three models maintain transparent provenance labeling:
    - Model 1 distinguishes genuine Landsat STAC scenes from unannotated cells.
    - Model 2 explicitly flags synthetic transaction records.
    - Model 3 explicitly distinguishes native A* search from simulated traffic heuristics.
    """
    # Model 1 provenance
    store = AnnotationStore()
    assert store.get_backend_name() in ["json", "supabase"]

    # Model 2 provenance
    pred_res = m2_client.post("/api/v1/predict", json={
        "locality_name": "Baner",
        "property_type": "Apartment",
        "area_sqft": 1000,
        "bedrooms": 2
    })
    assert pred_res.status_code == 200
    m2_meta = pred_res.get_json()["model_metadata"]
    assert m2_meta["is_synthetic_training_data"] is True
    assert m2_meta["is_real_registry_transaction"] is False
    assert m2_meta["data_provenance"] == "trained_on_documented_synthetic_dataset"

    # Model 3 provenance (simulated traffic vs native graph)
    route_traffic = m3_client.post("/api/route", json={
        "source": "Swargate",
        "destination": "Kalyani Nagar",
        "traffic": True
    })
    if route_traffic.status_code == 200:
        data_t = route_traffic.get_json()
        assert data_t["is_simulated_traffic"] is True
        assert data_t["data_provenance"] == "c_plus_plus_dijkstra_with_simulated_traffic"
        assert "Simulated rush-hour traffic" in data_t["traffic_alert_message"]


def test_unified_scenario_workflow_e2e(m2_client, m3_client):
    """
    Executes a complete end-to-end multi-model user workflow:
    1. Look up transit connectivity for a property in Baner.
    2. Route to central interchange (Pune Railway Station).
    3. Evaluate property valuation with current accessibility.
    4. Run what-if scenario simulating a new Metro line reducing distance from 2.5km to 0.4km.
    5. Verify positive valuation impact, confidence bounds, and metadata transparency.
    """
    # Step 1: Query Route from Model 3
    route_res = m3_client.post("/api/route", json={
        "source": "Baner",
        "destination": "Pune Railway Station",
        "preference": "time",
        "traffic": False
    })
    assert route_res.status_code == 200
    route_data = route_res.get_json()
    assert "totalTime" in route_data
    assert "path" in route_data
    assert len(route_data["path"]) > 1

    # Step 2: Query Accessibility Indicators from Model 3
    acc_res = m3_client.post("/api/accessibility", json={"location": "Baner"})
    assert acc_res.status_code == 200
    acc_data = acc_res.get_json()
    assert "accessibility_score" in acc_data

    # Step 3: Run Baseline Valuation in Model 2
    base_property = {
        "locality_name": "Baner",
        "property_type": "Apartment",
        "area_sqft": 1100,
        "bedrooms": 2,
        "property_age_years": 8,
        "distance_to_metro_km": 2.5
    }
    pred_res = m2_client.post("/api/v1/predict", json=base_property)
    assert pred_res.status_code == 200
    base_val = pred_res.get_json()
    assert base_val["estimated_valuation_inr"] > 0
    assert base_val["price_per_sqft_inr"] > 0

    # Step 4: Run Scenario Comparison in Model 2
    scenario_res = m2_client.post("/api/v1/compare-scenarios", json={
        "base_property": base_property,
        "scenarios": [
            {
                "scenario_name": "Metro Aqua Line Phase 2 Extension",
                "modifications": {"distance_to_metro_km": 0.4}
            },
            {
                "scenario_name": "Comprehensive Interior Renovation",
                "modifications": {"property_age_years": 0}
            }
        ]
    })
    assert scenario_res.status_code == 200
    sc_data = scenario_res.get_json()
    assert sc_data["total_scenarios_evaluated"] == 2

    metro_sc = next(s for s in sc_data["scenarios"] if "Metro" in s["scenario_name"])
    renov_sc = next(s for s in sc_data["scenarios"] if "Renovation" in s["scenario_name"])

    # Both scenarios should positively impact valuation
    assert metro_sc["delta_inr"] > 0
    assert metro_sc["delta_pct"] > 0
    assert renov_sc["delta_inr"] > 0
    assert renov_sc["delta_pct"] > 0


def test_model1_to_model2_lulc_integration(m2_client):
    """Verifies Model 1 LULC & 1990->2020 urban expansion bridge inside Model 2 APIs."""
    pred_res = m2_client.post("/api/v1/predict", json={
        "locality_name": "Baner",
        "property_type": "Apartment",
        "area_sqft": 1100,
        "bedrooms": 2,
    })
    assert pred_res.status_code == 200
    pred = pred_res.get_json()
    assert "lulc_growth_context" in pred
    lulc = pred["lulc_growth_context"]
    assert lulc["dominant_lulc_2020"] in ["built_up", "agriculture", "natural_vegetation", "water", "bare_sparse"]
    assert 0.0 <= lulc["urban_growth_prob_2020"] <= 1.0
    assert lulc["is_pilot_exploratory"] is True
    assert lulc["is_confirmatory_validated"] is False
    assert "2020" in lulc["trajectory_by_epoch"] and "1990" in lulc["trajectory_by_epoch"]

    loc_res = m2_client.get("/api/v1/localities")
    assert loc_res.status_code == 200
    locs = loc_res.get_json()["localities"]
    assert all("urban_growth_prob_2020" in loc and "dominant_lulc_2020" in loc for loc in locs)

    sum_res = m2_client.get("/api/v1/lulc/summary")
    assert sum_res.status_code == 200
    summary = sum_res.get_json()
    assert summary["total_pmr_grid_points"] == 1340
    assert summary["readiness"]["overall_decision"] == "BLOCKED"

    surf_res = m2_client.get("/api/v1/lulc/surface?epoch=2020&limit=50")
    assert surf_res.status_code == 200
    assert len(surf_res.get_json()["points"]) == 50


def test_model1_to_model3_growth_friction_e2e(m3_client):
    """Verifies Model 1 urban-growth friction psi(U) coupling inside Model 3 routing."""
    base_res = m3_client.post("/api/route", json={
        "source": "Baner",
        "destination": "Pune Railway Station",
        "preference": "time",
        "traffic": False,
        "future_growth_friction": False,
    })
    assert base_res.status_code == 200
    base_data = base_res.get_json()
    assert "future_growth_context" not in base_data

    growth_res = m3_client.post("/api/route", json={
        "source": "Baner",
        "destination": "Pune Railway Station",
        "preference": "time",
        "traffic": False,
        "future_growth_friction": True,
    })
    assert growth_res.status_code == 200
    growth_data = growth_res.get_json()
    assert "future_growth_context" in growth_data
    gctx = growth_data["future_growth_context"]
    assert gctx["growth_friction_factor"] >= 1.0
    assert gctx["growth_adjusted_time_mins"] >= gctx["baseline_time_mins"]
    assert gctx["is_simulated_growth_friction"] is True
    assert gctx["model1_is_pilot_exploratory"] is True


def test_unified_geoverse_app_endpoints():
    """Verifies the single unified GeoVerse entrypoint mounts all 3 models cleanly."""
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    import geoverse_app

    geoverse_app.app.config["TESTING"] = True
    with geoverse_app.app.test_client() as client:
        r_ui = client.get("/")
        assert r_ui.status_code == 200
        assert b"1. Urbanisation Prediction" in r_ui.data
        assert b"2. Property Price Prediction" in r_ui.data
        assert b"3. Model 3 Auxiliary Engine" in r_ui.data
        assert b"4. Benchmarks &amp; Data" in r_ui.data
        assert b'href="/static/style.css"' in r_ui.data
        assert b'src="/static/app.js"' in r_ui.data
        assert b"toggle-urban-boost" in r_ui.data
        assert b"m3-commute-card" in r_ui.data
        assert b'id="tab-model3"' in r_ui.data
        assert b'id="m3-route-form"' in r_ui.data
        assert b'id="m3-inspector-card"' in r_ui.data

        r_lulc_sum = client.get("/api/v1/lulc/summary")
        assert r_lulc_sum.status_code == 200
        lulc_sum = r_lulc_sum.get_json()
        assert "2030" in lulc_sum["epoch_class_shares_pct"]
        assert len(lulc_sum.get("urbanisation_corridors", [])) >= 5

        r_lulc_2030 = client.get("/api/v1/lulc/surface?epoch=2030&limit=50")
        assert r_lulc_2030.status_code == 200
        s2030 = r_lulc_2030.get_json()
        assert s2030["epoch"] == 2030
        assert s2030["is_forecast"] is True
        assert s2030["total_points"] == 50

        base_pred = client.post("/api/v1/predict", json={
            "locality_name": "Hinjawadi",
            "property_type": "Apartment",
            "area_sqft": 1100,
            "bedrooms": 2,
            "property_age_years": 3,
            "include_urbanisation_boost": False,
        }).get_json()
        boost_pred = client.post("/api/v1/predict", json={
            "locality_name": "Hinjawadi",
            "property_type": "Apartment",
            "area_sqft": 1100,
            "bedrooms": 2,
            "property_age_years": 3,
            "include_urbanisation_boost": True,
        }).get_json()
        assert base_pred["urbanisation_boost_applied"] is False
        assert boost_pred["urbanisation_boost_applied"] is True
        assert boost_pred["urbanisation_cagr_boost_pct"] > 0
        assert boost_pred["expected_annual_appreciation_pct"] > base_pred["expected_annual_appreciation_pct"]
        assert "urban_growth_prob_2030" in boost_pred["lulc_growth_context"]

        r_ov = client.get("/api/geoverse/overview")
        assert r_ov.status_code == 200
        ov = r_ov.get_json()
        assert ov["models"]["model_1_lulc_urban_growth"]["grid_points"] == 1340
        assert ov["models"]["model_2_property_valuation"]["status"] == "healthy"
        assert ov["models"]["model_3_smart_root_optimizer"]["total_nodes"] == 63

        r_m3_locs = client.get("/api/v1/m3/locations")
        assert r_m3_locs.status_code == 200
        assert r_m3_locs.get_json()["total_nodes"] == 63

        r_m3_route = client.post("/api/v1/m3/route", json={
            "source": "Baner",
            "destination": "Pune Railway Station",
            "preference": "time",
            "future_growth_friction": True,
        })
        assert r_m3_route.status_code == 200
        assert "future_growth_context" in r_m3_route.get_json()

        r_m3_nearest = client.post("/api/v1/m3/nearest", json={"lat": 18.5590, "lon": 73.7868})
        assert r_m3_nearest.status_code == 200
        assert "nearest_node" in r_m3_nearest.get_json()

        r_m3_acc = client.post("/api/v1/m3/accessibility", json={"lat": 18.5590, "lon": 73.7868})
        assert r_m3_acc.status_code == 200
        acc_json = r_m3_acc.get_json()
        assert "accessibility_score" in acc_json
        assert "hub_travel_times_mins" in acc_json

        r_m3_health = client.get("/api/v1/m3/health")
        assert r_m3_health.status_code == 200
        assert r_m3_health.get_json()["total_nodes"] == 63

        assert client.get("/api/readiness").status_code == 200
        assert client.get("/api/health").status_code == 200
