"""Bridge exposing Model 3 C++ routing & weather endpoints to the unified GeoVerse portal."""

from __future__ import annotations

import importlib.util
import json
import os
import threading
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

SRC_DIR = Path(__file__).resolve().parent
MODEL2_DIR = SRC_DIR.parent
GEOVERSE_ROOT = MODEL2_DIR.parent.parent
MODEL3_DIR = GEOVERSE_ROOT / "models" / "model-3-smart-root-optimizer"

_M3_LOCK = threading.Lock()
_M3_MODULE: Optional[Any] = None


def _load_model3_server() -> Optional[Any]:
    global _M3_MODULE
    with _M3_LOCK:
        if _M3_MODULE is not None:
            return _M3_MODULE
        server_py = MODEL3_DIR / "server.py"
        if not server_py.exists():
            return None
        spec = importlib.util.spec_from_file_location("geoverse_model3_server", str(server_py))
        if spec is None or spec.loader is None:
            return None
        import sys
        if str(MODEL3_DIR) not in sys.path:
            sys.path.insert(0, str(MODEL3_DIR))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _M3_MODULE = mod
        return mod


def _service_url() -> str:
    return (os.environ.get("MODEL3_SERVICE_URL", "").strip() or "http://127.0.0.1:5000").rstrip("/")


def fetch_model3_locations() -> Tuple[Dict[str, Any], int]:
    """Return Model 3 63-node Pune/PCMC locations, coordinates, and live weather."""
    mod = _load_model3_server()
    if mod is not None:
        locs, coords = mod.get_locations_data()
        weather = mod.get_pune_weather()
        return {"total_nodes": len(locs), "locations": locs, "coordinates": coords, "weather": weather}, 200
    try:
        with urllib.request.urlopen(f"{_service_url()}/api/locations", timeout=2) as resp:
            return json.loads(resp.read().decode("utf-8")), resp.status
    except Exception as exc:
        return {"error": "Model 3 locations unavailable", "details": str(exc)}, 503


def _proxy_model3_request(
    method: str,
    endpoint: str,
    payload: Optional[Dict[str, Any]] = None,
    timeout: float = 3.0,
    unavailable_msg: str = "Model 3 engine unavailable",
) -> Tuple[Dict[str, Any], int]:
    """Call Model 3 via explicit MODEL3_SERVICE_URL, in-process Flask client, or localhost fallback."""
    explicit_url = os.environ.get("MODEL3_SERVICE_URL", "").strip()
    if explicit_url:
        try:
            body = json.dumps(payload).encode("utf-8") if payload is not None else None
            headers = {"User-Agent": "GeoVerse-Unified/1.0"}
            if body is not None:
                headers["Content-Type"] = "application/json"
            req = urllib.request.Request(
                f"{explicit_url.rstrip('/')}{endpoint}",
                data=body,
                headers=headers,
                method=method,
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8")), resp.status
        except Exception:
            pass

    mod = _load_model3_server()
    if mod is not None:
        mod.app.config["TESTING"] = True
        with mod.app.test_client() as client:
            if method == "GET":
                resp = client.get(endpoint)
            else:
                resp = client.post(endpoint, json=payload)
            return resp.get_json() or {"error": "Empty Model 3 response"}, resp.status_code

    try:
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"User-Agent": "GeoVerse-Unified/1.0"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(
            f"{_service_url()}{endpoint}",
            data=body,
            headers=headers,
            method=method,
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8")), resp.status
    except Exception as exc:
        return {"error": unavailable_msg, "details": str(exc)}, 503


def compute_model3_route(payload: Dict[str, Any]) -> Tuple[Dict[str, Any], int]:
    """Invoke Model 3 routing (explicit MODEL3_SERVICE_URL -> in-process Model 3 -> localhost fallback)."""
    return _proxy_model3_request(
        "POST",
        "/api/route",
        payload=payload,
        unavailable_msg="Model 3 routing engine unavailable",
    )


def compute_model3_nearest(payload: Dict[str, Any]) -> Tuple[Dict[str, Any], int]:
    """Invoke Model 3 KD-Tree nearest station lookup."""
    return _proxy_model3_request(
        "POST",
        "/api/nearest",
        payload=payload,
        unavailable_msg="Model 3 KD-Tree nearest lookup unavailable",
    )


def compute_model3_accessibility(payload: Dict[str, Any]) -> Tuple[Dict[str, Any], int]:
    """Invoke Model 3 regional PMR hub accessibility scan."""
    return _proxy_model3_request(
        "POST",
        "/api/accessibility",
        payload=payload,
        timeout=5.0,
        unavailable_msg="Model 3 accessibility scanner unavailable",
    )


def fetch_model3_health() -> Tuple[Dict[str, Any], int]:
    """Return Model 3 C++ engine binary and node health metadata."""
    return _proxy_model3_request(
        "GET",
        "/api/health",
        payload=None,
        unavailable_msg="Model 3 health endpoint unavailable",
    )
