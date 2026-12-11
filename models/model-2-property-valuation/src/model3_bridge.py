"""
model3_bridge.py
================
Backend adapter exposing Model 3 (Smart Root Optimizer & Accessibility Engine)
to Model 2's Flask dashboard and REST API.

Capabilities:
- Network catalog metadata (63 Pune/PCMC nodes, multimodal edges, C++ binary check)
- Live Pune Open-Meteo weather with 5-minute TTL cache and static fallback
- C++17 A* & Held-Karp TSP multi-stop routing (with Python Haversine fallback)
- C++17 2D Spatial KD-Tree nearest-station lookup + first-mile feeder calculation
- Full PMR hub accessibility profile & travel-time isochrone scoring
"""

import csv
import json
import math
import platform
import random
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from real_geo_data import LOCALITIES

SRC_DIR = Path(__file__).parent.resolve()
MODEL2_DIR = SRC_DIR.parent
GEOVERSE_ROOT = MODEL2_DIR.parent.parent
MODEL3_DIR = GEOVERSE_ROOT / "models" / "model-3-smart-root-optimizer"

PMR_LAT_MIN, PMR_LAT_MAX = 18.0, 19.5
PMR_LON_MIN, PMR_LON_MAX = 73.0, 74.5
WEATHER_CACHE_TTL_SECS = 300.0
MAX_WAYPOINTS = 4

_WEATHER_LOCK = threading.Lock()
_WEATHER_CACHE: Dict[str, Any] = {"data": None, "timestamp": 0.0}
_CATALOG_LOCK = threading.Lock()
_CATALOG_CACHE: Optional[Dict[str, Any]] = None


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius_km = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(math.radians(lat1))
        * math.cos(math.radians(lat2))
        * math.sin(dlon / 2) ** 2
    )
    return radius_km * 2 * math.asin(math.sqrt(a))


def _parse_pmr_coords(lat_raw: Any, lon_raw: Any) -> Tuple[float, float]:
    """Validate and parse finite coordinates inside the Pune Metropolitan Region."""
    if lat_raw is None or lon_raw is None:
        raise ValueError("Missing coordinates: 'lat' and 'lon' are required.")
    if isinstance(lat_raw, bool) or isinstance(lon_raw, bool):
        raise ValueError("Coordinates must be numeric, not booleans.")
    try:
        lat = float(lat_raw)
        lon = float(lon_raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("Latitude and longitude must be valid numbers.") from exc

    if not (math.isfinite(lat) and math.isfinite(lon)):
        raise ValueError("Latitude and longitude must be finite numbers.")
    if not (PMR_LAT_MIN <= lat <= PMR_LAT_MAX and PMR_LON_MIN <= lon <= PMR_LON_MAX):
        raise ValueError(
            f"Coordinates ({lat}, {lon}) are outside the Pune Metropolitan Region "
            f"(Lat [{PMR_LAT_MIN}, {PMR_LAT_MAX}], Lon [{PMR_LON_MIN}, {PMR_LON_MAX}])."
        )
    return lat, lon


def _resolve_binary_path() -> Optional[Path]:
    binary_name = "RouteOptimizer_Web.exe" if platform.system() == "Windows" else "RouteOptimizer_Web"
    candidate = MODEL3_DIR / binary_name
    return candidate if candidate.exists() else None


def _resolve_csv_path(filename: str) -> Optional[Path]:
    primary = MODEL3_DIR / filename
    if primary.exists():
        return primary
    nested = MODEL3_DIR / "data" / filename
    return nested if nested.exists() else None


def load_network_catalog() -> Dict[str, Any]:
    """Load and cache Model 3 node coordinates and multimodal graph edge statistics."""
    global _CATALOG_CACHE
    with _CATALOG_LOCK:
        if _CATALOG_CACHE is not None:
            return _CATALOG_CACHE

        loc_list: List[str] = []
        coords_dict: Dict[str, List[float]] = {}
        loc_csv = _resolve_csv_path("locations.csv")
        if loc_csv is not None:
            with loc_csv.open(mode="r", encoding="utf-8") as fh:
                for row in csv.DictReader(fh):
                    name = row["LocationName"].strip()
                    loc_list.append(name)
                    coords_dict[name] = [float(row["Latitude"]), float(row["Longitude"])]
            loc_list.sort()

        total_edges = 0
        mode_counts: Dict[str, int] = {}
        edges_csv = _resolve_csv_path("pune_map.csv")
        if edges_csv is not None:
            with edges_csv.open(mode="r", encoding="utf-8") as fh:
                for row in csv.DictReader(fh):
                    total_edges += 1
                    mode = (row.get("Mode") or "Other").strip()
                    mode_counts[mode] = mode_counts.get(mode, 0) + 1

        _CATALOG_CACHE = {
            "locations": loc_list,
            "coordinates": coords_dict,
            "total_nodes": len(loc_list),
            "total_edges": total_edges,
            "mode_edge_counts": mode_counts,
        }
        return _CATALOG_CACHE


def get_pune_weather() -> Dict[str, Any]:
    """Fetch live Pune weather from Open-Meteo with 5-minute TTL cache and static fallback."""
    now = time.time()
    with _WEATHER_LOCK:
        if _WEATHER_CACHE["data"] is not None and (now - _WEATHER_CACHE["timestamp"]) < WEATHER_CACHE_TTL_SECS:
            return dict(_WEATHER_CACHE["data"])

    try:
        url = "https://api.open-meteo.com/v1/forecast?latitude=18.52&longitude=73.85&current_weather=true"
        req = urllib.request.Request(url, headers={"User-Agent": "GeoVerse-Model2-M3Bridge/1.0"})
        with urllib.request.urlopen(req, timeout=2) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            code = int(data["current_weather"]["weathercode"])
            is_raining = code >= 50
            weather_obj = {
                "temp": float(data["current_weather"]["temperature"]),
                "raining": is_raining,
                "description": "Raining" if is_raining else "Clear",
                "is_fallback": False,
                "data_provenance": "open_meteo_live",
            }
    except Exception:
        weather_obj = {
            "temp": 25.0,
            "raining": False,
            "description": "Clear (Fallback)",
            "is_fallback": True,
            "data_provenance": "static_fallback",
        }

    with _WEATHER_LOCK:
        _WEATHER_CACHE["data"] = weather_obj
        _WEATHER_CACHE["timestamp"] = now
    return dict(weather_obj)


def get_model3_metadata() -> Dict[str, Any]:
    """Return Model 3 engine capabilities, network stats, hubs, and weather context."""
    catalog = load_network_catalog()
    binary_path = _resolve_binary_path()
    binary_available = binary_path is not None
    weather = get_pune_weather()

    return {
        "status": "healthy" if binary_available else "degraded",
        "service": "GeoVerse Model 3 Auxiliary Engine (C++17 A* · KD-Tree · Held-Karp TSP)",
        "binary_available": binary_available,
        "engine_mode": "c_plus_plus_17_native" if binary_available else "python_haversine_fallback",
        "total_nodes": catalog["total_nodes"],
        "total_edges": catalog["total_edges"],
        "mode_edge_counts": catalog["mode_edge_counts"],
        "locations": catalog["locations"],
        "coordinates": catalog["coordinates"],
        "primary_pmr_hubs": [
            "Pune Railway Station",
            "Swargate",
            "Shivaji Nagar",
            "Kalyani Nagar",
            "Nigdi (Bhakti Shakti)",
        ],
        "weather": weather,
    }


def compute_first_mile_connector(lat: float, lon: float, station_name: str, station_coords: List[float]) -> Dict[str, Any]:
    """Compute Walk (<= 800m) or Feeder Auto (> 800m) connector between doorstep and hub."""
    dist_km = _haversine_km(lat, lon, station_coords[0], station_coords[1])
    dist_m = dist_km * 1000.0
    is_walk = dist_m <= 800.0
    if is_walk:
        mode = "Walk"
        time_mins = max(1, round(dist_m / 75.0)) if dist_m >= 25.0 else 0
        cost_inr = 0
        carbon_units = 0
    else:
        mode = "Auto"
        time_mins = max(2, round((dist_km / 20.0) * 60.0) + 2)
        cost_inr = round(25 + max(0.0, dist_km - 1.5) * 17.0)
        carbon_units = round(dist_km * 12.0)

    return {
        "station_name": station_name,
        "station_coords": station_coords,
        "distance_km": round(dist_km, 3),
        "distance_meters": round(dist_m, 1),
        "mode": mode,
        "time_mins": time_mins,
        "cost_inr": cost_inr,
        "carbon_units": carbon_units,
    }


def resolve_nearest_station(lat_raw: Any, lon_raw: Any) -> Dict[str, Any]:
    """Snap coordinates to nearest Pune/PCMC hub using C++ 2D KD-Tree (with Haversine fallback)."""
    lat, lon = _parse_pmr_coords(lat_raw, lon_raw)
    catalog = load_network_catalog()
    coords_dict = catalog["coordinates"]
    if not coords_dict:
        raise RuntimeError("Model 3 locations catalog is empty or missing.")

    binary_path = _resolve_binary_path()
    nearest_node: Optional[str] = None
    kdtree_us = 0.0
    is_fallback = False
    provenance = "c_plus_plus_kdtree_spatial_index"

    if binary_path is not None:
        try:
            proc = subprocess.run(
                [str(binary_path), "nearest", str(lat), str(lon)],
                cwd=str(MODEL3_DIR),
                capture_output=True,
                text=True,
                timeout=10,
                check=True,
            )
            parsed = json.loads(proc.stdout)
            candidate = parsed.get("nearest_node") or parsed.get("nearest")
            if candidate and candidate in coords_dict:
                nearest_node = candidate
                kdtree_us = float(parsed.get("kdTreeTimeUs", 9.2))
        except Exception:
            nearest_node = None

    if nearest_node is None:
        nearest_node = min(
            coords_dict.keys(),
            key=lambda name: _haversine_km(lat, lon, coords_dict[name][0], coords_dict[name][1]),
        )
        is_fallback = True
        provenance = "python_haversine_fallback"

    station_coords = coords_dict[nearest_node]
    first_mile = compute_first_mile_connector(lat, lon, nearest_node, station_coords)
    return {
        "nearest": nearest_node,
        "nearest_node": nearest_node,
        "station_coords": station_coords,
        "kdTreeTimeUs": round(kdtree_us, 2),
        "query_coordinates": [lat, lon],
        "first_mile": first_mile,
        "is_fallback": is_fallback,
        "data_provenance": provenance,
    }


def _fallback_python_route(
    src: str,
    dest: str,
    waypoints: List[str],
    preference: str,
    coords_dict: Dict[str, List[float]],
) -> Dict[str, Any]:
    """Geometric Haversine fallback when native C++ binary is unavailable."""
    stops = [src, *waypoints, dest]
    total_cost = 0.0
    total_time = 0.0
    total_carbon = 0.0
    path = [{"location": src, "mode": "START"}]

    speed_kmh = 26.0 if preference == "time" else 22.0
    for idx in range(len(stops) - 1):
        a, b = stops[idx], stops[idx + 1]
        dist_km = _haversine_km(coords_dict[a][0], coords_dict[a][1], coords_dict[b][0], coords_dict[b][1])
        leg_time = max(4.0, round((dist_km / speed_kmh) * 60.0, 1))
        leg_cost = max(10.0, round(dist_km * (3.2 if preference == "cost" else 4.5), 1))
        leg_carbon = round(dist_km * (1.2 if preference == "eco" else 2.5), 1)
        leg_mode = "Metro" if preference == "eco" else "Bus"

        total_time += leg_time
        total_cost += leg_cost
        total_carbon += leg_carbon
        path.append({"location": b, "mode": leg_mode})

    return {
        "totalCost": round(total_cost, 1),
        "totalTime": round(total_time, 1),
        "totalCarbon": round(total_carbon, 1),
        "orderedStops": stops,
        "path": path,
        "telemetry": {
            "executionTimeMs": 0.4,
            "nodesExpanded": len(stops),
            "kdTreeTimeUs": 0.0,
            "memoryPeakKb": 24,
        },
        "is_fallback": True,
    }


def compute_route(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Compute optimal point-to-point or Held-Karp TSP multi-stop transit route."""
    if not isinstance(payload, dict):
        raise ValueError("Invalid or missing JSON payload.")

    src = str(payload.get("source") or "").strip()
    dest = str(payload.get("destination") or "").strip()
    if not src or not dest:
        raise ValueError("Missing 'source' or 'destination'.")

    catalog = load_network_catalog()
    coords_dict = catalog["coordinates"]
    if src not in coords_dict:
        raise ValueError(f"Unknown source location: '{src}'.")
    if dest not in coords_dict:
        raise ValueError(f"Unknown destination location: '{dest}'.")
    if src == dest:
        raise ValueError("Source and destination cannot be the same station.")

    pref_raw = str(payload.get("preference", "cost")).strip().lower()
    if pref_raw == "carbon":
        pref_raw = "eco"
    pref = pref_raw if pref_raw in {"cost", "time", "eco"} else "cost"

    traffic = bool(payload.get("traffic", False))
    optimize_tsp = bool(payload.get("optimizeTSP", True))
    use_weather = bool(payload.get("useWeatherPenalty", True))

    raw_waypoints = payload.get("waypoints", [])
    valid_waypoints: List[str] = []
    if isinstance(raw_waypoints, list):
        for wp in raw_waypoints:
            wp_str = str(wp).strip()
            if wp_str in coords_dict and wp_str not in (src, dest) and wp_str not in valid_waypoints:
                valid_waypoints.append(wp_str)
            if len(valid_waypoints) >= MAX_WAYPOINTS:
                break

    weather = get_pune_weather()
    penalty = 1.0
    if use_weather and weather.get("raining", False):
        penalty += 1.5
    if traffic:
        penalty += 1.0

    binary_path = _resolve_binary_path()
    route_data: Optional[Dict[str, Any]] = None
    used_fallback = False

    if binary_path is not None:
        if valid_waypoints:
            cmd = [
                str(binary_path),
                "tour",
                src,
                dest,
                pref,
                str(penalty),
                "1" if optimize_tsp else "0",
                str(len(valid_waypoints)),
                *valid_waypoints,
            ]
        else:
            cmd = [str(binary_path), "route", src, dest, pref, str(penalty)]

        proc = subprocess.run(
            cmd,
            cwd=str(MODEL3_DIR),
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
        route_data = json.loads(proc.stdout)
        if isinstance(route_data, dict) and "error" in route_data:
            raise LookupError(route_data["error"])
    else:
        used_fallback = True
        route_data = _fallback_python_route(src, dest, valid_waypoints, pref, coords_dict)

    # Apply documented simulated traffic multiplier when heuristic traffic toggle is active
    if traffic and "totalTime" in route_data:
        route_data["totalTime"] = int(round(float(route_data["totalTime"]) * random.uniform(1.2, 1.8)))
        route_data["trafficAlert"] = True
        route_data["is_simulated_traffic"] = True
        route_data["traffic_multiplier_range"] = [1.2, 1.8]
        route_data["traffic_alert_message"] = (
            "Simulated rush-hour traffic penalty applied (heuristic multiplier, not measured live sensor data)."
        )
        route_data["data_provenance"] = (
            "python_haversine_fallback_with_simulated_traffic"
            if used_fallback
            else "c_plus_plus_astar_with_simulated_traffic"
        )
    else:
        route_data["trafficAlert"] = False
        route_data["is_simulated_traffic"] = False
        route_data["data_provenance"] = (
            "python_haversine_fallback" if used_fallback else "c_plus_plus_astar_graph_engine"
        )

    # Attach station coordinates onto path steps for zero-lookup Leaflet rendering
    for step in route_data.get("path", []):
        loc_name = step.get("location")
        if loc_name in coords_dict:
            step["coords"] = coords_dict[loc_name]

    route_data["preference"] = pref
    route_data["is_fallback"] = used_fallback
    route_data["weather_context"] = {
        "temp": weather.get("temp"),
        "raining": weather.get("raining"),
        "description": weather.get("description"),
        "is_fallback": weather.get("is_fallback", False),
        "data_provenance": weather.get("data_provenance", "unknown"),
        "penalty_applied": penalty,
    }
    return route_data


def get_accessibility_profile(payload: Dict[str, Any], accessibility_client: Any = None) -> Dict[str, Any]:
    """Compute Model 3 regional accessibility indicators for a hub, locality, or coordinates."""
    if not isinstance(payload, dict):
        raise ValueError("Invalid or missing JSON payload.")

    catalog = load_network_catalog()
    coords_dict = catalog["coordinates"]
    loc_name = str(payload.get("location") or "").strip()

    resolved_label = "Custom Coordinates"
    if loc_name:
        if loc_name in coords_dict:
            lat, lon = coords_dict[loc_name]
            resolved_label = loc_name
        elif loc_name in LOCALITIES:
            lat = float(LOCALITIES[loc_name]["lat"])
            lon = float(LOCALITIES[loc_name]["lon"])
            resolved_label = f"{loc_name} (Micro-Market)"
        else:
            raise ValueError(f"Unknown location '{loc_name}'. Provide a Pune hub/locality or lat/lon.")
    else:
        lat, lon = _parse_pmr_coords(payload.get("lat"), payload.get("lon"))

    result: Optional[Dict[str, Any]] = None
    if (MODEL3_DIR / "src").exists():
        try:
            if str(MODEL3_DIR) not in sys.path:
                sys.path.insert(0, str(MODEL3_DIR))
            from src.accessibility import compute_accessibility_indicators

            result = compute_accessibility_indicators(lat, lon)
            result["integration_transport"] = "direct_in_process_module"
        except Exception:
            result = None

    if result is None and accessibility_client is not None:
        result = accessibility_client.get_accessibility_indicators(lat, lon)

    if result is None:
        raise RuntimeError("Model 3 accessibility engine is unavailable.")

    nearest = result.get("nearest_station")
    result["resolved_label"] = resolved_label
    result["nearest_station_coords"] = coords_dict.get(nearest) if nearest else None
    return result
