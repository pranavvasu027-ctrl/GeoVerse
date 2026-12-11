"""
accessibility_client.py
========================
Client Bridge between Model 2 (Property Valuation) and Model 3 (Accessibility & Routing).
Allows Model 2 property valuation to ingest multimodal transit travel times from Model 3.
"""

import os
import sys
import json
import math
import urllib.request
import urllib.error
from pathlib import Path
from typing import Dict, Any, Optional, Tuple

SRC_DIR = Path(__file__).parent.resolve()
MODEL2_DIR = SRC_DIR.parent
GEOVERSE_ROOT = MODEL2_DIR.parent.parent
MODEL3_DIR = GEOVERSE_ROOT / "models" / "model-3-smart-root-optimizer"


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(math.radians(lat1))
        * math.cos(math.radians(lat2))
        * math.sin(dlon / 2) ** 2
    )
    return r * 2 * math.asin(math.sqrt(a))


class AccessibilityClient:
    """
    Client for querying transit accessibility indicators from Model 3.
    Supports HTTP REST API if Model 3 microservice is running,
    direct in-process Python module import if local,
    and graceful Haversine fallback if Model 3 is offline.
    """

    def __init__(self, service_url: Optional[str] = None):
        env_url = os.environ.get("MODEL3_SERVICE_URL", "").strip()
        resolved = service_url if service_url is not None else (env_url or "http://127.0.0.1:5000")
        self.service_url = resolved.rstrip("/")
        self._cache: Dict[Tuple[float, float], Dict[str, Any]] = {}

    def get_accessibility_indicators(self, lat: float, lon: float) -> Dict[str, Any]:
        """
        Fetches accessibility indicators for coordinates (lat, lon).
        Caches results per coordinate pair (4 decimal places) on this client instance.
        """
        cache_key = (round(float(lat), 4), round(float(lon), 4))
        if cache_key in self._cache:
            return dict(self._cache[cache_key])

        # Strategy 1: Attempt HTTP REST API query to Model 3
        try:
            url = f"{self.service_url}/api/accessibility"
            payload = json.dumps({"lat": lat, "lon": lon}).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=payload,
                headers={"Content-Type": "application/json", "User-Agent": "GeoVerse-Model2/1.0"}
            )
            with urllib.request.urlopen(req, timeout=2) as resp:
                if resp.status == 200:
                    data = json.loads(resp.read().decode("utf-8"))
                    data["integration_transport"] = "rest_api"
                    self._cache[cache_key] = data
                    return dict(data)
        except Exception:
            pass

        # Strategy 2: Direct in-process invocation of Model 3 accessibility module
        model3_src = MODEL3_DIR / "src"
        if model3_src.exists():
            try:
                if str(MODEL3_DIR) not in sys.path:
                    sys.path.insert(0, str(MODEL3_DIR))
                from src.accessibility import compute_accessibility_indicators
                data = compute_accessibility_indicators(lat, lon)
                data["integration_transport"] = "direct_in_process_module"
                self._cache[cache_key] = data
                return dict(data)
            except Exception:
                pass

        # Strategy 3: Graceful geometric fallback using central Pune hub distances
        hub_coords = {
            "Pune Railway Station": (18.5284, 73.8738),
            "Swargate": (18.5018, 73.8636),
            "Shivaji Nagar": (18.5314, 73.8446),
        }
        hub_times = {
            name: round(max(8.0, (_haversine_km(lat, lon, hlat, hlon) / 22.0) * 60.0 + 4.0), 1)
            for name, (hlat, hlon) in hub_coords.items()
        }
        mean_time = round(sum(hub_times.values()) / len(hub_times), 1)
        raw_score = 100.0 - max(0.0, (mean_time - 15.0) / 75.0 * 100.0)
        acc_score = round(max(0.0, min(100.0, raw_score)), 1)

        data = {
            "origin_coordinates": [lat, lon],
            "nearest_station": "Local Transit Anchor",
            "first_mile_distance_km": 1.5,
            "first_mile_time_mins": 10.0,
            "hub_travel_times_mins": hub_times,
            "mean_travel_time_mins": mean_time,
            "min_travel_time_mins": min(hub_times.values()),
            "accessibility_score": acc_score,
            "isochrone_tier": "20-35 min (Medium-High Transit Access)" if mean_time <= 35 else "35-50 min (Moderate Regional Access)",
            "is_mocked": True,
            "integration_transport": "offline_haversine_fallback",
            "data_provenance": "offline_geometric_estimate"
        }
        self._cache[cache_key] = data
        return dict(data)

    def get_transit_features(self, lat: float, lon: float) -> Dict[str, Any]:
        """Returns normalized numeric and contextual transit features for valuation models."""
        acc = self.get_accessibility_indicators(lat, lon)
        hub_times = acc.get("hub_travel_times_mins", {})
        min_hub = acc.get("min_travel_time_mins")
        if min_hub is None and hub_times:
            min_hub = min(float(v) for v in hub_times.values())
        return {
            "transit_accessibility_score": float(acc.get("accessibility_score", 65.0)),
            "mean_hub_travel_time_mins": float(acc.get("mean_travel_time_mins", 35.0)),
            "min_hub_travel_time_mins": float(min_hub if min_hub is not None else 25.0),
            "first_mile_distance_km": float(acc.get("first_mile_distance_km", 1.5)),
            "nearest_transit_station": str(acc.get("nearest_station", "Local Transit Anchor")),
            "isochrone_tier": str(acc.get("isochrone_tier", "Unknown")),
            "integration_transport": str(acc.get("integration_transport", "unknown")),
            "hub_travel_times_mins": hub_times,
            "is_mocked": bool(acc.get("is_mocked", False)),
            "data_provenance": str(acc.get("data_provenance", "unknown")),
        }
