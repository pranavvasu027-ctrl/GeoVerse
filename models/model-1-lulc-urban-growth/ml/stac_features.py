"""Resilient Planetary Computer STAC + COG feature extraction for Model 1.

Extracts multi-seasonal (post-monsoon & dry pre-monsoon) Landsat Collection 2 L2
surface reflectance, thermal brightness temperature, 3x3/5x5 neighborhood context,
and Copernicus GLO-30 DEM terrain features directly from Cloud-Optimized GeoTIFFs.
"""

from __future__ import annotations

import json
import math
import struct
import threading
import time
import zlib
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd
import rasterio
from pyproj import Transformer
from rasterio.windows import Window
import requests
from requests.adapters import HTTPAdapter
from shapely.geometry import Point, shape
from urllib3.util.retry import Retry

from labeling_app.imagery import VERIFIED_LANDSAT_SCENES

STAC_SEARCH_URL = "https://planetarycomputer.microsoft.com/api/stac/v1/search"
STAC_ITEM_URL = "https://planetarycomputer.microsoft.com/api/stac/v1/collections/{collection}/items/{item_id}"
SAS_TOKEN_URL = "https://planetarycomputer.microsoft.com/api/sas/v1/token/{collection}"

EPOCHS: Tuple[int, ...] = (1990, 2000, 2010, 2020)

EPOCH_DATE_WINDOWS: Dict[int, Tuple[str, str]] = {
    1990: ("1988-01-01T00:00:00Z", "1992-12-31T23:59:59Z"),
    2000: ("1998-01-01T00:00:00Z", "2002-12-31T23:59:59Z"),
    2010: ("2008-01-01T00:00:00Z", "2012-12-31T23:59:59Z"),
    2020: ("2018-01-01T00:00:00Z", "2022-12-31T23:59:59Z"),
}

SEASON_MONTH_PRIORITY: Dict[str, Dict[int, int]] = {
    "post": {12: 0, 11: 1, 10: 2, 1: 3},
    "dry": {3: 0, 4: 1, 5: 2, 2: 3},
}

SR_BANDS: Tuple[str, ...] = ("blue", "green", "red", "nir08", "swir16", "swir22")
GDAL_COG_ENV: Dict[str, str] = {
    "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
    "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif,.TIF",
    "VSI_CACHE": "TRUE",
    "VSI_CACHE_SIZE": "67108864",
    "GDAL_HTTP_MULTIRANGE": "NO",
    "GDAL_HTTP_MAX_RETRY": "6",
    "GDAL_HTTP_RETRY_DELAY": "1",
    "GDAL_HTTP_TIMEOUT": "30",
    "GDAL_HTTP_USERAGENT": "GeoVerse-Model1/1.0",
}

LANDSAT_SR_SCALE = 2.75e-05
LANDSAT_SR_OFFSET = -0.2
LANDSAT_ST_SCALE = 0.00341802
LANDSAT_ST_OFFSET = 149.0
QA_BAD_BITS_MASK = 0b00111111  # fill, dilated cloud, cirrus, cloud, shadow, snow


class PlanetaryComputerClient:
    """Thread-safe STAC & SAS token client with retries and local token refresh."""

    def __init__(self, user_agent: str = "GeoVerse-Model1/1.0") -> None:
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": user_agent})
        retry = Retry(
            total=5,
            backoff_factor=0.6,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=frozenset(["GET", "POST"]),
        )
        adapter = HTTPAdapter(max_retries=retry, pool_connections=32, pool_maxsize=32)
        self.session.mount("https://", adapter)
        self._tokens: Dict[str, Tuple[str, float]] = {}
        self._token_lock = threading.Lock()

    def get_sas_token(self, collection: str, max_age_sec: float = 480.0) -> str:
        with self._token_lock:
            cached = self._tokens.get(collection)
            now = time.time()
            if cached and (now - cached[1]) < max_age_sec:
                return cached[0]
            resp = self.session.get(SAS_TOKEN_URL.format(collection=collection), timeout=20)
            resp.raise_for_status()
            token = resp.json()["token"]
            self._tokens[collection] = (token, now)
            return token

    def sign_href(self, href: str, collection: str) -> str:
        token = self.get_sas_token(collection)
        sep = "&" if "?" in href else "?"
        return f"{href}{sep}{token}"

    def search(self, body: Dict[str, Any]) -> List[Dict[str, Any]]:
        features: List[Dict[str, Any]] = []
        resp = self.session.post(STAC_SEARCH_URL, json=body, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        features.extend(data.get("features", []))
        return features

    def get_item(self, collection: str, item_id: str) -> Dict[str, Any]:
        resp = self.session.get(
            STAC_ITEM_URL.format(collection=collection, item_id=item_id), timeout=20
        )
        resp.raise_for_status()
        return resp.json()


def _scene_sensor_rank(epoch: int, feature: Dict[str, Any]) -> int:
    """Prefer SLC-on sensors (LT05/LE07<=2002/LC08/LC09) over SLC-off LE07."""
    props = feature.get("properties", {})
    platform = str(props.get("platform", "")).lower()
    dt = str(props.get("datetime", ""))[:10]
    if epoch == 2020:
        if platform in ("landsat-9", "landsat-8"):
            return 0
        if platform == "landsat-5":
            return 1
        return 3
    if epoch == 2010:
        if platform == "landsat-5":
            return 0
        return 1  # LE07 SLC-off fallback/gap-fill
    if epoch == 2000:
        if platform in ("landsat-5", "landsat-7") and dt <= "2003-05-30":
            return 0
        return 1
    return 0


def _score_scene(epoch: int, season: str, feature: Dict[str, Any], preferred_id: str) -> Tuple:
    props = feature.get("properties", {})
    fid = feature.get("id", "")
    dt = str(props.get("datetime", ""))[:10]
    month = int(dt[5:7])
    year = int(dt[:4])
    cloud = float(props.get("eo:cloud_cover", 100.0))
    wrs_p = str(props.get("landsat:wrs_path", ""))
    wrs_r = str(props.get("landsat:wrs_row", ""))

    # For primary post-monsoon, put exact labeling_app scene first (except 2020 OLI is already rank 0)
    is_exact_ui_scene = 0 if (season == "post" and fid == preferred_id) else 1
    sensor_rank = _scene_sensor_rank(epoch, feature)
    is_primary_pr = 0 if (wrs_p == "147" and wrs_r == "047") else 1
    cloud_bucket = 0 if cloud <= 2.0 else (1 if cloud <= 5.0 else 2)
    month_prio = SEASON_MONTH_PRIORITY[season].get(month, 9)
    year_diff = abs(year - (epoch + 1 if epoch < 2020 else 2021))
    return (sensor_rank, is_exact_ui_scene, is_primary_pr, cloud_bucket, month_prio, round(cloud, 2), year_diff, fid)


def discover_epoch_seasonal_scenes(
    client: PlanetaryComputerClient,
    bbox: Sequence[float],
    cache_path: Optional[Path] = None,
) -> Dict[int, Dict[str, List[Dict[str, Any]]]]:
    """Query or load cached STAC scenes per epoch and season covering study bbox."""
    if cache_path and cache_path.exists():
        raw = json.loads(cache_path.read_text(encoding="utf-8"))
        return {int(k): v for k, v in raw.items()}

    catalog: Dict[int, Dict[str, List[Dict[str, Any]]]] = {}
    for epoch in EPOCHS:
        t0, t1 = EPOCH_DATE_WINDOWS[epoch]
        body = {
            "collections": ["landsat-c2-l2"],
            "bbox": list(bbox),
            "datetime": f"{t0}/{t1}",
            "query": {
                "eo:cloud_cover": {"lt": 18},
                "landsat:collection_category": {"eq": "T1"},
            },
            "limit": 250,
        }
        feats = client.search(body)
        # Keep only Tier-1 L2SP items (L2SP guarantees both SR and ST thermal assets)
        feats = [f for f in feats if "_L2SP_" in f.get("id", "")]
        preferred_id = VERIFIED_LANDSAT_SCENES[epoch]["scene_id"]
        if not any(f.get("id") == preferred_id for f in feats):
            try:
                feats.append(client.get_item("landsat-c2-l2", preferred_id))
            except Exception:
                pass

        # In 2010 explicitly query LT05 if limit=250 missed older scenes
        if epoch == 2010:
            body_l5 = {
                "collections": ["landsat-c2-l2"],
                "bbox": list(bbox),
                "datetime": "2008-10-01T00:00:00Z/2011-11-30T23:59:59Z",
                "query": {
                    "eo:cloud_cover": {"lt": 18},
                    "landsat:collection_category": {"eq": "T1"},
                    "platform": {"eq": "landsat-5"},
                },
                "limit": 100,
            }
            seen_ids = {f["id"] for f in feats}
            for f in client.search(body_l5):
                if "_L2SP_" in f.get("id", "") and f["id"] not in seen_ids:
                    feats.append(f)
                    seen_ids.add(f["id"])

        season_map: Dict[str, List[Dict[str, Any]]] = {"post": [], "dry": []}
        for season, allowed_months in SEASON_MONTH_PRIORITY.items():
            cand = [
                f for f in feats
                if int(str(f["properties"]["datetime"])[5:7]) in allowed_months
                and not (epoch == 2020 and str(f["properties"].get("platform", "")).lower() == "landsat-7")
            ]
            cand.sort(key=lambda f: _score_scene(epoch, season, f, preferred_id))
            # Pick diverse scenes per (path, row): keep top 3 per path/row so SLC-off & clouds get gap-filled
            kept: List[Dict[str, Any]] = []
            pr_counts: Dict[Tuple[str, str], int] = {}
            for f in cand:
                pr = (
                    str(f["properties"].get("landsat:wrs_path", "")),
                    str(f["properties"].get("landsat:wrs_row", "")),
                )
                cnt = pr_counts.get(pr, 0)
                max_for_pr = 5 if (epoch == 2010 or pr == ("147", "047")) else 3
                if cnt < max_for_pr:
                    kept.append(f)
                    pr_counts[pr] = cnt + 1
            season_map[season] = kept

        catalog[epoch] = season_map

    if cache_path:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(catalog), encoding="utf-8")
    return catalog


def _point_in_scene(lon: float, lat: float, scene: Dict[str, Any]) -> bool:
    bbox = scene.get("bbox", [-180, -90, 180, 90])
    if not (bbox[0] <= lon <= bbox[2] and bbox[1] <= lat <= bbox[3]):
        return False
    geom = scene.get("geometry")
    if geom:
        try:
            return bool(shape(geom).buffer(0.002).contains(Point(lon, lat)))
        except Exception:
            pass
    return True


_TIFF_TYPE_SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8}
_TIFF_TYPE_FMTS = {1: "B", 3: "H", 4: "I", 8: "h", 9: "i", 11: "f", 12: "d"}


def _fetch_range_bytes(client: PlanetaryComputerClient, url: str, start: int, end: int, retries: int = 4) -> bytes:
    last_err: Optional[Exception] = None
    for attempt in range(retries):
        try:
            resp = client.session.get(url, headers={"Range": f"bytes={start}-{end}"}, timeout=25)
            if resp.status_code in (200, 206):
                return resp.content
            resp.raise_for_status()
        except Exception as exc:
            last_err = exc
            time.sleep(0.4 * (attempt + 1))
    raise RuntimeError(f"Range fetch failed bytes={start}-{end}: {last_err}")


def _parse_cog_header(client: PlanetaryComputerClient, url: str) -> Dict[str, Any]:
    hdr = _fetch_range_bytes(client, url, 0, 131071)
    endian = "<" if hdr[:2] == b"II" else ">"
    magic, ifd_off = struct.unpack(endian + "HI", hdr[2:8])
    if magic != 42:
        raise ValueError(f"Unsupported TIFF magic={magic}")
    num = struct.unpack(endian + "H", hdr[ifd_off : ifd_off + 2])[0]
    tags: Dict[int, Tuple[Any, ...]] = {}
    pos = ifd_off + 2
    for _ in range(num):
        tag, dtype, cnt, val_off = struct.unpack(endian + "HHII", hdr[pos : pos + 12])
        raw_inline = hdr[pos + 8 : pos + 12]
        pos += 12
        sz = _TIFF_TYPE_SIZES.get(dtype, 1) * cnt
        if sz <= 4:
            buf = raw_inline[:sz]
        elif val_off + sz <= len(hdr):
            buf = hdr[val_off : val_off + sz]
        else:
            buf = _fetch_range_bytes(client, url, val_off, val_off + sz - 1)
        fmt = _TIFF_TYPE_FMTS.get(dtype)
        if fmt and len(buf) == sz:
            tags[tag] = struct.unpack(endian + str(cnt) + fmt, buf)

    return {
        "endian": endian,
        "w": int(tags[256][0]),
        "h": int(tags[257][0]),
        "bits": int(tags[258][0]),
        "comp": int(tags.get(259, (1,))[0]),
        "pred": int(tags.get(317, (1,))[0]),
        "tw": int(tags[322][0]),
        "th": int(tags[323][0]),
        "offsets": tags[324],
        "counts": tags[325],
        "sf": int(tags.get(339, (1,))[0]),
    }


def _decode_cog_tile(raw_bytes: bytes, meta: Dict[str, Any], fill_value: float) -> np.ndarray:
    tw, th = meta["tw"], meta["th"]
    comp, pred, bits, sf = meta["comp"], meta["pred"], meta["bits"], meta["sf"]
    endian = meta["endian"]
    if not raw_bytes:
        dtype = np.float32 if (sf == 3 and bits == 32) else (np.uint16 if bits == 16 else np.uint8)
        return np.full((th, tw), fill_value, dtype=dtype)

    decompressed = zlib.decompress(raw_bytes) if comp == 8 else raw_bytes
    if sf == 3 and bits == 32:
        if pred == 3:
            b = np.frombuffer(decompressed, dtype=np.uint8).reshape(th, 4 * tw)
            b = np.cumsum(b, axis=1, dtype=np.uint8)
            return np.ascontiguousarray(b.reshape(th, 4, tw).transpose(0, 2, 1)).view(">f4").reshape(th, tw).astype(np.float32)
        return np.frombuffer(decompressed, dtype=np.dtype(endian + "f4")).reshape(th, tw).astype(np.float32)

    dt = np.dtype(endian + ("u2" if bits == 16 else "u1"))
    arr = np.frombuffer(decompressed, dtype=dt).reshape(th, tw)
    if pred == 2:
        arr = np.cumsum(arr, axis=1, dtype=dt)
    return arr


def _read_asset_windows(
    signed_url: str,
    lon_lats: List[Tuple[float, float]],
    win_size: int = 5,
    fill_value: float = 0.0,
    retries: int = 3,
    client: Optional[PlanetaryComputerClient] = None,
    epsg: Optional[int] = None,
    transform: Optional[Sequence[float]] = None,
) -> Tuple[List[Optional[np.ndarray]], Any, Tuple[float, float]]:
    """Extract aligned (win_size x win_size) windows via deduplicated parallel HTTP Range COG reads."""
    half = win_size // 2
    if client is not None and epsg is not None and transform is not None and len(transform) >= 6:
        try:
            meta = _parse_cog_header(client, signed_url)
            if meta["comp"] in (1, 8) and meta["bits"] in (8, 16, 32):
                w, h, tw, th = meta["w"], meta["h"], meta["tw"], meta["th"]
                tiles_x = math.ceil(w / tw)
                a, _, c0, _, e, f0 = [float(v) for v in transform[:6]]
                if int(epsg) == 4326:
                    xs = [p[0] for p in lon_lats]
                    ys = [p[1] for p in lon_lats]
                else:
                    tf = Transformer.from_crs("EPSG:4326", f"EPSG:{int(epsg)}", always_xy=True)
                    xs, ys = tf.transform([p[0] for p in lon_lats], [p[1] for p in lon_lats])

                pix_coords: List[Optional[Tuple[int, int]]] = []
                needed_tiles = set()
                for x, y in zip(xs, ys):
                    col = int(math.floor((x - c0) / a))
                    row = int(math.floor((y - f0) / e))
                    if row < -half or col < -half or row >= h + half or col >= w + half:
                        pix_coords.append(None)
                        continue
                    pix_coords.append((row, col))
                    r0 = max(0, row - half)
                    r1 = min(h - 1, row + half)
                    c_0 = max(0, col - half)
                    c_1 = min(w - 1, col + half)
                    for tr in range(r0 // th, r1 // th + 1):
                        for tc in range(c_0 // tw, c_1 // tw + 1):
                            needed_tiles.add((tr, tc))

                decoded_tiles: Dict[Tuple[int, int], np.ndarray] = {}
                dtype = np.float32 if (meta["sf"] == 3 and meta["bits"] == 32) else (np.uint16 if meta["bits"] == 16 else np.uint8)

                def _fetch_one(tr_tc: Tuple[int, int]) -> Tuple[Tuple[int, int], np.ndarray]:
                    tr, tc = tr_tc
                    t_idx = tr * tiles_x + tc
                    off = meta["offsets"][t_idx]
                    cnt = meta["counts"][t_idx]
                    if cnt == 0:
                        return tr_tc, np.full((th, tw), fill_value, dtype=dtype)
                    raw_b = _fetch_range_bytes(client, signed_url, off, off + cnt - 1, retries=retries)
                    return tr_tc, _decode_cog_tile(raw_b, meta, fill_value)

                if needed_tiles:
                    with ThreadPoolExecutor(max_workers=min(10, len(needed_tiles))) as pool:
                        for tr_tc, tile_arr in pool.map(_fetch_one, sorted(needed_tiles)):
                            decoded_tiles[tr_tc] = tile_arr

                patches: List[Optional[np.ndarray]] = [None] * len(lon_lats)
                for idx, rc in enumerate(pix_coords):
                    if rc is None:
                        continue
                    row, col = rc
                    patch = np.full((win_size, win_size), fill_value, dtype=dtype)
                    for dr in range(-half, half + 1):
                        rr = row + dr
                        if rr < 0 or rr >= h:
                            continue
                        tr, lr = divmod(rr, th)
                        for dc in range(-half, half + 1):
                            cc = col + dc
                            if cc < 0 or cc >= w:
                                continue
                            tc, lc = divmod(cc, tw)
                            patch[dr + half, dc + half] = decoded_tiles[(tr, tc)][lr, lc]
                    patches[idx] = patch
                return patches, f"EPSG:{int(epsg)}", (abs(a), abs(e))
        except Exception as fast_exc:
            print(f"[FastCOG warning] {fast_exc}", flush=True)
            raise

    last_err: Optional[Exception] = None
    for attempt in range(retries):
        try:
            patches = [None] * len(lon_lats)
            with rasterio.Env(**GDAL_COG_ENV):
                with rasterio.open(signed_url) as src:
                    tf = Transformer.from_crs("EPSG:4326", src.crs, always_xy=True)
                    xs, ys = tf.transform([p[0] for p in lon_lats], [p[1] for p in lon_lats])
                    for idx, (x, y) in enumerate(zip(xs, ys)):
                        row, col = src.index(x, y)
                        if row < -half or col < -half or row >= src.height + half or col >= src.width + half:
                            continue
                        arr = src.read(
                            1,
                            window=Window(col - half, row - half, win_size, win_size),
                            boundless=True,
                            fill_value=fill_value,
                        )
                        patches[idx] = arr
                    return patches, src.crs, src.res
        except Exception as exc:
            last_err = exc
            time.sleep(0.5 * (attempt + 1))
    raise RuntimeError(f"Failed reading COG windows from {signed_url[:80]}: {last_err}")


def _extract_scene_for_points(
    client: PlanetaryComputerClient,
    scene: Dict[str, Any],
    points_df: pd.DataFrame,
    pending_mask: np.ndarray,
    max_workers: int = 6,
) -> Dict[int, Dict[str, float]]:
    """Extract QA-cleared 3x3 & 5x5 surface reflectance and thermal features for pending points."""
    cand_indices: List[int] = []
    cand_coords: List[Tuple[float, float]] = []
    for idx in np.where(pending_mask)[0]:
        lon = float(points_df.iloc[idx]["lon"])
        lat = float(points_df.iloc[idx]["lat"])
        if _point_in_scene(lon, lat, scene):
            cand_indices.append(idx)
            cand_coords.append((lon, lat))

    if not cand_indices:
        return {}

    assets = scene.get("assets", {})
    if "qa_pixel" not in assets:
        return {}

    scene_epsg = scene.get("properties", {}).get("proj:epsg") or assets["qa_pixel"].get("proj:epsg")
    scene_tf = assets["qa_pixel"].get("proj:transform") or scene.get("properties", {}).get("proj:transform")
    qa_url = client.sign_href(assets["qa_pixel"]["href"], "landsat-c2-l2")
    qa_patches, _, _ = _read_asset_windows(
        qa_url, cand_coords, win_size=5, fill_value=0, client=client, epsg=scene_epsg, transform=scene_tf
    )

    valid_sub_positions: List[int] = []
    valid_global_indices: List[int] = []
    valid_coords: List[Tuple[float, float]] = []
    valid_qa_masks: List[np.ndarray] = []

    for sub_i, qa_arr in enumerate(qa_patches):
        if qa_arr is None or qa_arr.shape != (5, 5):
            continue
        clear_mask = (qa_arr != 0) & ((qa_arr & QA_BAD_BITS_MASK) == 0)
        # Center pixel must be clear & unmasked so target 30m pixel is authentic
        if not bool(clear_mask[2, 2]):
            continue
        valid_sub_positions.append(sub_i)
        valid_global_indices.append(cand_indices[sub_i])
        valid_coords.append(cand_coords[sub_i])
        valid_qa_masks.append(clear_mask)

    if not valid_global_indices:
        return {}

    thermal_asset = "lwir11" if "lwir11" in assets else ("lwir" if "lwir" in assets else None)
    needed_bands = list(SR_BANDS) + ([thermal_asset] if thermal_asset else [])

    band_patches: Dict[str, List[Optional[np.ndarray]]] = {}
    with ThreadPoolExecutor(max_workers=min(3, len(needed_bands))) as pool:
        futs = {
            pool.submit(
                _read_asset_windows,
                client.sign_href(assets[b]["href"], "landsat-c2-l2"),
                valid_coords,
                5,
                0.0,
                3,
                client,
                assets[b].get("proj:epsg") or scene_epsg,
                assets[b].get("proj:transform") or scene_tf,
            ): b
            for b in needed_bands
            if b in assets
        }
        for fut in as_completed(futs):
            b = futs[fut]
            patches, _, _ = fut.result()
            band_patches[b] = patches

    results: Dict[int, Dict[str, float]] = {}
    scene_id = scene["id"]
    scene_date = str(scene["properties"]["datetime"])[:10]

    for j, g_idx in enumerate(valid_global_indices):
        clear5 = valid_qa_masks[j]
        clear3 = clear5[1:4, 1:4]
        row_feats: Dict[str, Any] = {
            "_scene_id": scene_id,
            "_scene_date": scene_date,
            "_clear_frac_5x5": float(clear5.mean()),
        }
        ok_center = True
        for b in SR_BANDS:
            patches = band_patches.get(b)
            if not patches or patches[j] is None:
                ok_center = False
                break
            raw = patches[j].astype(np.float64)
            sr = np.where((raw > 0) & clear5, raw * LANDSAT_SR_SCALE + LANDSAT_SR_OFFSET, np.nan)
            sr = np.clip(sr, 0.0001, 1.0)
            c_val = float(sr[2, 2])
            if not math.isfinite(c_val):
                ok_center = False
                break
            w3 = sr[1:4, 1:4]
            w5 = sr
            short = "nir" if b == "nir08" else ("swir1" if b == "swir16" else ("swir2" if b == "swir22" else b))
            row_feats[f"{short}_c"] = c_val
            row_feats[f"{short}_m3"] = float(np.nanmedian(w3))
            row_feats[f"{short}_s3"] = float(np.nanstd(w3)) if np.sum(np.isfinite(w3)) >= 2 else 0.0
            row_feats[f"{short}_m5"] = float(np.nanmedian(w5))
            row_feats[f"{short}_s5"] = float(np.nanstd(w5)) if np.sum(np.isfinite(w5)) >= 2 else 0.0

        if not ok_center:
            continue

        if thermal_asset and thermal_asset in band_patches and band_patches[thermal_asset][j] is not None:
            t_raw = band_patches[thermal_asset][j].astype(np.float64)
            t_c = np.where((t_raw > 0) & clear5, t_raw * LANDSAT_ST_SCALE + LANDSAT_ST_OFFSET - 273.15, np.nan)
            c_lst = float(t_c[2, 2]) if math.isfinite(float(t_c[2, 2])) else float(np.nanmedian(t_c))
            row_feats["lst_c"] = c_lst if math.isfinite(c_lst) else np.nan
            m5_lst = float(np.nanmedian(t_c))
            row_feats["lst_m5"] = m5_lst if math.isfinite(m5_lst) else np.nan
        else:
            row_feats["lst_c"] = np.nan
            row_feats["lst_m5"] = np.nan

        results[g_idx] = row_feats
    return results


def extract_dem_features(
    client: PlanetaryComputerClient,
    points_df: pd.DataFrame,
    cache_path: Optional[Path] = None,
    progress_cb: Optional[Callable[[str], None]] = None,
) -> pd.DataFrame:
    """Extract Copernicus GLO-30 DEM elevation, Horn slope, aspect, TPI, roughness."""
    if cache_path and cache_path.exists():
        cached = pd.read_csv(cache_path)
        if len(cached) == len(points_df) and set(cached["anon_id"]) == set(points_df["anon_id"]):
            return cached

    lons = points_df["lon"].to_numpy()
    lats = points_df["lat"].to_numpy()
    bbox = [float(lons.min() - 0.02), float(lats.min() - 0.02), float(lons.max() + 0.02), float(lats.max() + 0.02)]
    dem_items = client.search({"collections": ["cop-dem-glo-30"], "bbox": bbox, "limit": 50})
    if progress_cb:
        progress_cb(f"Discovered {len(dem_items)} Copernicus GLO-30 DEM tiles")

    n = len(points_df)
    elev = np.full(n, np.nan, dtype=np.float64)
    slope_deg = np.full(n, np.nan, dtype=np.float64)
    aspect_sin = np.full(n, np.nan, dtype=np.float64)
    aspect_cos = np.full(n, np.nan, dtype=np.float64)
    tpi_5x5 = np.full(n, np.nan, dtype=np.float64)
    dem_std_5x5 = np.full(n, np.nan, dtype=np.float64)
    dem_range_5x5 = np.full(n, np.nan, dtype=np.float64)

    pending = np.ones(n, dtype=bool)
    for item in dem_items:
        if not pending.any():
            break
        ibbox = item.get("bbox", [-180, -90, 180, 90])
        idxs = [
            i for i in np.where(pending)[0]
            if (ibbox[0] - 0.001) <= float(lons[i]) <= (ibbox[2] + 0.001)
            and (ibbox[1] - 0.001) <= float(lats[i]) <= (ibbox[3] + 0.001)
        ]
        if not idxs:
            continue
        asset_meta = item["assets"]["data"]
        href = asset_meta["href"]
        signed = client.sign_href(href, "cop-dem-glo-30")
        coords = [(float(lons[i]), float(lats[i])) for i in idxs]
        dem_epsg = asset_meta.get("proj:epsg") or item.get("properties", {}).get("proj:epsg")
        dem_tf = asset_meta.get("proj:transform") or item.get("properties", {}).get("proj:transform")
        patches, _, src_res = _read_asset_windows(
            signed, coords, win_size=5, fill_value=np.nan, retries=4, client=client, epsg=dem_epsg, transform=dem_tf
        )
        res_lon, res_lat = abs(src_res[0]), abs(src_res[1])
        filled_tile = 0
        for pos, arr_raw in enumerate(patches):
            g_idx = idxs[pos]
            if arr_raw is None:
                continue
            arr = arr_raw.astype(np.float64)
            c_val = float(arr[2, 2])
            if not math.isfinite(c_val):
                continue
            # Metric cell size in meters at sample latitude
            dx_m = res_lon * 111320.0 * math.cos(math.radians(float(lats[g_idx])))
            dy_m = res_lat * 110574.0
            core = arr[1:4, 1:4]
            if np.all(np.isfinite(core)) and dx_m > 0 and dy_m > 0:
                dzdx = ((core[0, 2] + 2 * core[1, 2] + core[2, 2]) - (core[0, 0] + 2 * core[1, 0] + core[2, 0])) / (8.0 * dx_m)
                dzdy = ((core[2, 0] + 2 * core[2, 1] + core[2, 2]) - (core[0, 0] + 2 * core[0, 1] + core[0, 2])) / (8.0 * dy_m)
                slp = math.degrees(math.atan(math.hypot(dzdx, dzdy)))
                asp = math.atan2(dzdy, -dzdx)
            else:
                slp = 0.0
                asp = 0.0
            elev[g_idx] = c_val
            slope_deg[g_idx] = slp
            aspect_sin[g_idx] = math.sin(asp)
            aspect_cos[g_idx] = math.cos(asp)
            tpi_5x5[g_idx] = float(c_val - np.nanmean(arr))
            dem_std_5x5[g_idx] = float(np.nanstd(arr))
            dem_range_5x5[g_idx] = float(np.nanmax(arr) - np.nanmin(arr))
            pending[g_idx] = False
            filled_tile += 1
        if progress_cb:
            progress_cb(f"DEM {item['id']}: +{filled_tile} pts (remaining={int(pending.sum())})")

    out_df = pd.DataFrame({
        "anon_id": points_df["anon_id"].values,
        "elevation_m": elev,
        "slope_deg": slope_deg,
        "aspect_sin": aspect_sin,
        "aspect_cos": aspect_cos,
        "tpi_5x5": tpi_5x5,
        "dem_std_5x5": dem_std_5x5,
        "dem_range_5x5": dem_range_5x5,
    })
    if cache_path:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        out_df.to_csv(cache_path, index=False)
    return out_df


def extract_all_manifest_features(
    manifest_points_df: pd.DataFrame,
    artifacts_dir: Path,
    force_refresh: bool = False,
    progress_cb: Optional[Callable[[str], None]] = None,
) -> pd.DataFrame:
    """Extract and cache Landsat seasonal spectral + Copernicus DEM table for all points/epochs."""
    artifacts_dir = Path(artifacts_dir)
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    final_csv = artifacts_dir / "pune_manifest_raw_features.csv"
    if final_csv.exists() and not force_refresh:
        cached = pd.read_csv(final_csv)
        expected_rows = len(manifest_points_df) * len(EPOCHS)
        if len(cached) == expected_rows:
            return cached

    client = PlanetaryComputerClient()
    lons = manifest_points_df["lon"].to_numpy()
    lats = manifest_points_df["lat"].to_numpy()
    bbox = [float(lons.min() - 0.02), float(lats.min() - 0.02), float(lons.max() + 0.02), float(lats.max() + 0.02)]

    scenes_cache = None if force_refresh else (artifacts_dir / "stac_scenes_cache.json")
    catalog = discover_epoch_seasonal_scenes(client, bbox, cache_path=scenes_cache)
    dem_df = extract_dem_features(
        client,
        manifest_points_df,
        cache_path=None if force_refresh else (artifacts_dir / "dem_features_cache.csv"),
        progress_cb=progress_cb,
    )

    epoch_frames: List[pd.DataFrame] = []
    for epoch in EPOCHS:
        epoch_cache = artifacts_dir / f"raw_epoch_{epoch}.csv"
        if epoch_cache.exists() and not force_refresh:
            edf = pd.read_csv(epoch_cache)
            if len(edf) == len(manifest_points_df):
                epoch_frames.append(edf)
                continue

        season_records: Dict[str, List[Dict[str, Any]]] = {}
        n_pts = len(manifest_points_df)
        for season in ("post", "dry"):
            pending = np.ones(n_pts, dtype=bool)
            extracted: List[Optional[Dict[str, Any]]] = [None] * n_pts
            scenes = catalog[epoch][season]
            for scene in scenes:
                if not pending.any():
                    break
                res_map = _extract_scene_for_points(client, scene, manifest_points_df, pending)
                for g_idx, vals in res_map.items():
                    if pending[g_idx]:
                        extracted[g_idx] = vals
                        pending[g_idx] = False
                if progress_cb and res_map:
                    progress_cb(
                        f"Epoch {epoch} [{season}] {scene['id']}: +{len(res_map)} pts (remaining={int(pending.sum())})"
                    )
            rows_s: List[Dict[str, Any]] = []
            for idx in range(n_pts):
                rec = extracted[idx] or {}
                prefixed = {f"{season}_{k.lstrip('_')}" if k.startswith("_") else f"{season}_{k}": v for k, v in rec.items()}
                prefixed[f"{season}_valid"] = 1 if extracted[idx] is not None else 0
                rows_s.append(prefixed)
            season_records[season] = rows_s

        edf = pd.DataFrame({
            "anon_id": manifest_points_df["anon_id"].values,
            "dataset": manifest_points_df["dataset"].values,
            "lat": manifest_points_df["lat"].values,
            "lon": manifest_points_df["lon"].values,
            "epoch": epoch,
        })
        post_df = pd.DataFrame(season_records["post"])
        dry_df = pd.DataFrame(season_records["dry"])
        edf = pd.concat([edf, post_df, dry_df], axis=1)
        edf = edf.merge(dem_df, on="anon_id", how="left")
        edf.to_csv(epoch_cache, index=False)
        epoch_frames.append(edf)

    full_df = pd.concat(epoch_frames, ignore_index=True)
    full_df.to_csv(final_csv, index=False)
    return full_df
