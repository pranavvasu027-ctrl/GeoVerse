"""
lulc_client.py
==============
Client Bridge between Model 1 (LULC & Urban Growth) and Model 2 / Model 3.
Allows Model 2 property valuation and Model 3 future-aware routing to consume
Model 1 land-cover probabilities, 1990->2020 urban expansion deltas, and terrain
context via HTTP REST API, direct in-process Python module import, or documented
regional fallback.
"""

import json
import os
import sys
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

SRC_DIR = Path(__file__).parent.resolve()
MODEL2_DIR = SRC_DIR.parent
GEOVERSE_ROOT = MODEL2_DIR.parent.parent
MODEL1_DIR = GEOVERSE_ROOT / "models" / "model-1-lulc-urban-growth"


class LULCClient:
    """
    Client for querying Model 1 LULC & 1990->2020 urban expansion context.
    Supports:
    1. HTTP REST API when Model 1 service is running (or MODEL1_SERVICE_URL set)
    2. Direct in-process invocation of Model 1's ml.lulc_bridge module
    3. Graceful regional fallback when Model 1 artifacts are unavailable
    """

    def __init__(self, service_url: Optional[str] = None) -> None:
        env_url = os.environ.get("MODEL1_SERVICE_URL", "").strip()
        resolved = service_url if service_url is not None else (env_url or "http://127.0.0.1:5050")
        self.service_url = resolved.rstrip("/")
        self._cache: Dict[Tuple[float, float], Dict[str, Any]] = {}

    def get_lulc_indicators(self, lat: float, lon: float) -> Dict[str, Any]:
        """Fetch Model 1 LULC & urban-growth context around (lat, lon) with caching."""
        cache_key = (round(float(lat), 4), round(float(lon), 4))
        if cache_key in self._cache:
            return dict(self._cache[cache_key])

        # Strategy 1: Attempt HTTP REST API query to Model 1 if running
        try:
            url = f"{self.service_url}/api/lulc/query"
            payload = json.dumps({"lat": float(lat), "lon": float(lon)}).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=payload,
                headers={"Content-Type": "application/json", "User-Agent": "GeoVerse-Model2/1.0"},
            )
            with urllib.request.urlopen(req, timeout=1.5) as resp:
                if resp.status == 200:
                    data = json.loads(resp.read().decode("utf-8"))
                    data["integration_transport"] = "rest_api"
                    self._cache[cache_key] = data
                    return dict(data)
        except Exception:
            pass

        # Strategy 2: Direct in-process invocation of Model 1 ml.lulc_bridge
        if (MODEL1_DIR / "ml" / "lulc_bridge.py").exists():
            try:
                if str(MODEL1_DIR) not in sys.path:
                    sys.path.insert(0, str(MODEL1_DIR))
                from ml.lulc_bridge import query_lulc_context

                data = query_lulc_context(float(lat), float(lon))
                data["integration_transport"] = "direct_in_process_module"
                self._cache[cache_key] = data
                return dict(data)
            except Exception:
                pass

        # Strategy 3: Documented regional fallback if Model 1 artifacts are absent
        fallback = {
            "query_coordinates": [round(float(lat), 6), round(float(lon), 6)],
            "dominant_lulc_2020": "built_up",
            "dominant_lulc_2025": "built_up",
            "dominant_lulc_2030": "built_up",
            "class_probabilities_2020": {
                "built_up": 0.48,
                "agriculture": 0.28,
                "natural_vegetation": 0.12,
                "water": 0.04,
                "bare_sparse": 0.08,
            },
            "urban_growth_prob_2020": 0.48,
            "urban_growth_prob_1990": 0.22,
            "urban_growth_prob_2025": 0.54,
            "urban_growth_prob_2030": 0.60,
            "urban_expansion_delta_1990_2020": 0.26,
            "projected_expansion_delta_2020_2030": 0.12,
            "urban_growth_pressure_tier": "Active Peri-Urban Transition",
            "mean_ndvi_2020": 0.24,
            "mean_ndbi_2020": 0.05,
            "mean_mndwi_2020": -0.22,
            "elevation_m": 565.0,
            "slope_deg": 2.4,
            "nearest_grid_point": None,
            "grid_points_within_5km": 0,
            "grid_points_within_10km": 0,
            "k_interpolated": 0,
            "trajectory_by_epoch": {},
            "integration_transport": "offline_regional_fallback",
            "model1_mode": "pilot_exploratory",
            "is_pilot_exploratory": True,
            "is_exploratory_forecast": True,
            "is_confirmatory_validated": False,
            "is_mocked": True,
            "data_provenance": "offline_pmr_lulc_estimate",
        }
        self._cache[cache_key] = fallback
        return dict(fallback)

    def get_surface_points(self, epoch: int = 2020, limit: int = 1340) -> Dict[str, Any]:
        """Return Model 1 spatial surface points for UI visualization."""
        if (MODEL1_DIR / "ml" / "lulc_bridge.py").exists():
            if str(MODEL1_DIR) not in sys.path:
                sys.path.insert(0, str(MODEL1_DIR))
            from ml.lulc_bridge import get_lulc_engine

            return get_lulc_engine().get_surface_points(epoch=epoch, limit=limit)
        return {"epoch": epoch, "total_points": 0, "points": [], "is_pilot_exploratory": True}

    def get_summary(self) -> Dict[str, Any]:
        """Return Model 1 summary, pilot metrics, and readiness gates."""
        if (MODEL1_DIR / "ml" / "lulc_bridge.py").exists():
            if str(MODEL1_DIR) not in sys.path:
                sys.path.insert(0, str(MODEL1_DIR))
            from ml.lulc_bridge import get_lulc_engine

            return get_lulc_engine().get_summary()
        return {
            "model1_mode": "unavailable",
            "is_pilot_exploratory": True,
            "is_confirmatory_validated": False,
            "total_pmr_grid_points": 0,
            "epoch_class_shares_pct": {},
            "pilot_training": {},
            "readiness": {"overall_decision": "BLOCKED", "is_training_allowed": False, "checklist": []},
        }
