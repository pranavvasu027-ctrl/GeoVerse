"""
geoverse_app.py
===============
Unified GeoVerse AI Platform Entrypoint integrating:
- Model 1: Pune LULC & Urban Growth (1990-2020 pilot surface + readiness & QC)
- Model 2: Pune Property Valuation & What-If Scenario Simulator
- Model 3: C++17 Multimodal Smart Route Optimizer + Future Urban Growth Friction

Serves the unified web dashboard and all cross-model REST endpoints on one port
(default http://127.0.0.1:8000, or $PORT when hosted).
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path
from typing import Any

from flask import Flask, jsonify

REPO_ROOT = Path(__file__).resolve().parent
MODEL1_DIR = REPO_ROOT / "models" / "model-1-lulc-urban-growth"
MODEL2_DIR = REPO_ROOT / "models" / "model-2-property-valuation"
MODEL2_SRC = MODEL2_DIR / "src"
MODEL3_DIR = REPO_ROOT / "models" / "model-3-smart-root-optimizer"

for p in (MODEL2_SRC, MODEL1_DIR, MODEL3_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import api as model2_api  # noqa: E402
from labeling_app import app as model1_app_module  # noqa: E402


def _load_model3_module() -> Any:
    spec = importlib.util.spec_from_file_location(
        "geoverse_unified_model3", str(MODEL3_DIR / "server.py")
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


_model3_mod = _load_model3_module()


def create_unified_app() -> Flask:
    """Create a fresh unified Flask app mounting Model 1, Model 2, and Model 3 routes."""
    unified = Flask(
        "geoverse_unified",
        template_folder=str(MODEL2_DIR / "templates"),
        static_folder=str(MODEL2_DIR / "static"),
    )
    unified.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024

    if getattr(model2_api, "HAS_CORS", False) and model2_api.CORS is not None:
        raw_origins = os.environ.get("ALLOWED_ORIGINS", "*").strip()
        origins = [o.strip() for o in raw_origins.split(",") if o.strip()] if raw_origins != "*" else "*"
        model2_api.CORS(unified, resources={r"/api/*": {"origins": origins}})

    registered_paths = set()

    # Copy all Model 2 UI + /api/v1/* routes onto the fresh unified app
    for rule in model2_api.app.url_map.iter_rules():
        if rule.endpoint == "static":
            continue
        view_fn = model2_api.app.view_functions[rule.endpoint]
        methods = [m for m in (rule.methods or set()) if m not in {"HEAD", "OPTIONS"}]
        unified.add_url_rule(
            rule.rule,
            endpoint=f"m2_{rule.endpoint}",
            view_func=view_fn,
            methods=methods or ["GET"],
        )
        registered_paths.add(rule.rule)

    # Mount Model 1 endpoints
    m1_routes = [
        ("/api/readiness", "m1_readiness", model1_app_module.get_readiness, ["GET"]),
        ("/api/qc", "m1_qc", model1_app_module.get_qc, ["GET"]),
        ("/api/lulc/summary", "m1_lulc_summary", model1_app_module.get_lulc_summary, ["GET"]),
        ("/api/lulc/surface", "m1_lulc_surface", model1_app_module.get_lulc_surface, ["GET"]),
        ("/api/lulc/query", "m1_lulc_query", model1_app_module.query_lulc_point, ["POST"]),
    ]
    for path, ep_name, view_fn, methods in m1_routes:
        if path not in registered_paths:
            unified.add_url_rule(path, endpoint=ep_name, view_func=view_fn, methods=methods)
            registered_paths.add(path)

    # Mount Model 3 endpoints
    m3_routes = [
        ("/api/locations", "m3_locations", _model3_mod.get_locations_api, ["GET"]),
        ("/api/route", "m3_route", _model3_mod.get_route, ["POST"]),
        ("/api/nearest", "m3_nearest", _model3_mod.get_nearest, ["POST"]),
        ("/api/accessibility", "m3_accessibility", _model3_mod.get_accessibility, ["POST"]),
        ("/api/health", "m3_health", _model3_mod.health, ["GET"]),
    ]
    for path, ep_name, view_fn, methods in m3_routes:
        if path not in registered_paths:
            unified.add_url_rule(path, endpoint=ep_name, view_func=view_fn, methods=methods)
            registered_paths.add(path)

    @unified.route("/api/geoverse/overview", methods=["GET"])
    def geoverse_overview():
        """Unified health, cross-model integration, and scientific provenance overview."""
        m1_summary = model2_api.valuation_model.lulc_client.get_summary()
        m3_health_resp, _ = _model3_mod.health()
        m3_health = m3_health_resp.get_json() if hasattr(m3_health_resp, "get_json") else {}

        with model2_api.model_lock:
            vm = model2_api.valuation_model
            m2_info = {
                "status": "healthy" if vm.pipeline is not None else "degraded",
                "active_model_name": vm.active_model_name,
                "evaluation_metrics": vm.metrics,
                "is_synthetic_training_data": vm.data_source_type != "real_user_csv",
            }

        return jsonify({
            "platform": "GeoVerse AI Unified Platform",
            "models": {
                "model_1_lulc_urban_growth": {
                    "mode": m1_summary.get("model1_mode", "pilot_exploratory"),
                    "is_pilot_exploratory": m1_summary.get("is_pilot_exploratory", True),
                    "is_confirmatory_validated": m1_summary.get("is_confirmatory_validated", False),
                    "readiness_decision": m1_summary.get("readiness", {}).get("overall_decision", "BLOCKED"),
                    "grid_points": m1_summary.get("total_pmr_grid_points", 0),
                    "pilot_training": m1_summary.get("pilot_training", {}),
                },
                "model_2_property_valuation": m2_info,
                "model_3_smart_root_optimizer": m3_health,
            },
            "cross_model_bridges": {
                "model1_to_model2": "LULCClient (IDW 1990-2020 LULC & urban expansion context)",
                "model3_to_model2": "AccessibilityClient (C++ transit accessibility & hub travel times)",
                "model1_to_model3": "Future urban growth friction psi(U_tilde) on multimodal routes",
            },
        }), 200

    return unified


app = create_unified_app()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", os.environ.get("GEOVERSE_PORT", "8000")))
    debug_mode = os.environ.get("FLASK_DEBUG", "False").lower() == "true"
    print(f"Starting GeoVerse Unified Platform on http://127.0.0.1:{port} ...")
    app.run(host="0.0.0.0", port=port, debug=debug_mode)
