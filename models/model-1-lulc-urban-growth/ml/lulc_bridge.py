"""Model 1 Spatial LULC & Urban Growth Inference Bridge for GeoVerse AI.

Provides fast, spatially indexed Pune Metropolitan Region (PMR) land-use /
land-cover (LULC) class probabilities, 1990->2020 urban expansion deltas,
and Landsat spectral / Copernicus DEM context around any (lat, lon) coordinate
using Model 1's pilot checkpoint and 1,340-point PMR manifest feature cache.

Scientific boundary: Model 1 outputs are explicitly flagged as pilot/exploratory
(`is_pilot_exploratory=True`, `is_confirmatory_validated=False`) until full human
reference labeling, double-interpretation concordance, and protocol-v2 runs pass.
"""

from __future__ import annotations

import json
import math
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import joblib
import numpy as np
import pandas as pd

from labeling_app.readiness import evaluate_readiness
from ml.features import build_feature_table

MODEL1_DIR = Path(__file__).resolve().parent.parent
ARTIFACTS_DIR = MODEL1_DIR / "ml" / "artifacts"
RAW_FEATURES_CSV = ARTIFACTS_DIR / "pune_manifest_raw_features.csv"
PILOT_CHECKPOINT_PATH = ARTIFACTS_DIR / "model1_pilot_checkpoint.joblib"
PILOT_REPORT_PATH = ARTIFACTS_DIR / "pilot_evaluation_report.json"
LULC_SURFACE_CSV = ARTIFACTS_DIR / "pune_manifest_lulc_surface.csv"

LULC_CLASSES: Tuple[str, ...] = (
    "built_up",
    "agriculture",
    "natural_vegetation",
    "water",
    "bare_sparse",
)

HISTORICAL_EPOCHS: Tuple[int, ...] = (1990, 2000, 2010, 2020)
FORECAST_EPOCHS: Tuple[int, ...] = (2025, 2030)
ALL_EPOCHS: Tuple[int, ...] = HISTORICAL_EPOCHS + FORECAST_EPOCHS

# Verified PMR urban, IT, transit & growth-corridor anchors for suitability pull
PMR_GROWTH_ANCHORS: Dict[str, Tuple[float, float]] = {
    "Pune Core (Shaniwar Wada)": (18.5194, 73.8541),
    "Hinjawadi IT Park": (18.5912, 73.7389),
    "Baner-Balewadi": (18.5665, 73.7785),
    "Wakad": (18.5993, 73.7625),
    "Kharadi EON IT": (18.5515, 73.9415),
    "Hadapsar Magarpatta": (18.5089, 73.9260),
    "Viman Nagar": (18.5679, 73.9143),
    "Wagholi": (18.5808, 73.9787),
    "Pimpri-Chinchwad": (18.6298, 73.7997),
    "Chakan MIDC": (18.7599, 73.8596),
    "Baramati": (18.1497, 74.5945),
}


def _haversine_km_vec(lat: float, lon: float, lats: np.ndarray, lons: np.ndarray) -> np.ndarray:
    """Vectorized great-circle distance (km) from (lat, lon) to arrays of coords."""
    r = 6371.0
    lat1 = math.radians(lat)
    lon1 = math.radians(lon)
    lats_r = np.radians(lats)
    lons_r = np.radians(lons)
    dlat = lats_r - lat1
    dlon = lons_r - lon1
    a = np.sin(dlat / 2.0) ** 2 + math.cos(lat1) * np.cos(lats_r) * np.sin(dlon / 2.0) ** 2
    return r * 2.0 * np.arcsin(np.sqrt(np.clip(a, 0.0, 1.0)))


def build_or_load_lulc_surface(force_rebuild: bool = False) -> pd.DataFrame:
    """Build (or load cached) 1,340-point x 4-epoch LULC prediction surface."""
    if not force_rebuild and LULC_SURFACE_CSV.exists():
        raw_mtime = RAW_FEATURES_CSV.stat().st_mtime if RAW_FEATURES_CSV.exists() else 0.0
        ckpt_mtime = PILOT_CHECKPOINT_PATH.stat().st_mtime if PILOT_CHECKPOINT_PATH.exists() else 0.0
        surf_mtime = LULC_SURFACE_CSV.stat().st_mtime
        if surf_mtime >= max(raw_mtime, ckpt_mtime):
            return pd.read_csv(LULC_SURFACE_CSV)

    if not RAW_FEATURES_CSV.exists() or not PILOT_CHECKPOINT_PATH.exists():
        raise FileNotFoundError(
            "Model 1 pilot checkpoint or raw manifest features CSV not found in ml/artifacts."
        )

    raw_df = pd.read_csv(RAW_FEATURES_CSV)
    feat_df, _ = build_feature_table(raw_df, include_future_context=False)
    ckpt = joblib.load(PILOT_CHECKPOINT_PATH)
    feature_cols: List[str] = ckpt["feature_cols"]
    classes: List[str] = list(ckpt["classes"])
    models: Dict[str, Any] = ckpt["models"]
    members: List[str] = list(ckpt.get("ensemble_members") or models.keys())

    X = feat_df[feature_cols].to_numpy(dtype=np.float64)
    probs_stack = [models[m].predict_proba(X) for m in members if m in models]
    avg_probs = np.mean(probs_stack, axis=0)
    pred_idx = np.argmax(avg_probs, axis=1)
    pred_cls = [classes[i] for i in pred_idx]

    out = pd.DataFrame({
        "anon_id": feat_df["anon_id"].astype(str),
        "dataset": feat_df["dataset"].astype(str),
        "lat": feat_df["lat"].astype(float).round(6),
        "lon": feat_df["lon"].astype(float).round(6),
        "epoch": feat_df["epoch"].astype(int),
        "pred_class": pred_cls,
        "pred_confidence": np.max(avg_probs, axis=1).round(4),
        "dry_ndvi": feat_df.get("dry_ndvi_c", pd.Series(0.0, index=feat_df.index)).round(4),
        "dry_ndbi": feat_df.get("dry_ndbi_c", pd.Series(0.0, index=feat_df.index)).round(4),
        "dry_mndwi": feat_df.get("dry_mndwi_c", pd.Series(0.0, index=feat_df.index)).round(4),
        "post_ndvi": feat_df.get("post_ndvi_c", pd.Series(0.0, index=feat_df.index)).round(4),
        "elevation_m": feat_df.get("elevation_m", pd.Series(560.0, index=feat_df.index)).round(1),
        "slope_deg": feat_df.get("slope_deg", pd.Series(2.0, index=feat_df.index)).round(2),
    })

    for idx_c, cname in enumerate(classes):
        out[f"prob_{cname}"] = np.round(avg_probs[:, idx_c], 4)

    # Attach 1990 -> 2020 built_up delta per anon_id
    p1990 = out[out["epoch"] == 1990].set_index("anon_id")["prob_built_up"]
    p2020 = out[out["epoch"] == 2020].set_index("anon_id")["prob_built_up"]
    delta_map = (p2020 - p1990).round(4).to_dict()
    out["urban_expansion_delta_1990_2020"] = out["anon_id"].map(delta_map).fillna(0.0)

    LULC_SURFACE_CSV.parent.mkdir(parents=True, exist_ok=True)
    out.to_csv(LULC_SURFACE_CSV, index=False)
    return out


class LULCSurfaceEngine:
    """Thread-safe spatial query engine over Model 1's PMR LULC prediction surface."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._surface_df: Optional[pd.DataFrame] = None
        self._by_epoch: Dict[int, pd.DataFrame] = {}
        self._pilot_report: Optional[Dict[str, Any]] = None

    def _ensure_loaded(self) -> None:
        with self._lock:
            if self._surface_df is None:
                df = build_or_load_lulc_surface(force_rebuild=False)
                self._surface_df = df
                self._by_epoch = {
                    int(ep): grp.reset_index(drop=True)
                    for ep, grp in df.groupby("epoch")
                }
                self._build_forecast_epochs()
            if self._pilot_report is None and PILOT_REPORT_PATH.exists():
                try:
                    self._pilot_report = json.loads(PILOT_REPORT_PATH.read_text(encoding="utf-8"))
                except Exception:
                    self._pilot_report = {}

    def _build_forecast_epochs(self) -> None:
        """Compute exploratory 2025 and 2030 urbanisation projections from 1990-2020 trend, DEM slope & corridor anchors."""
        df1990 = self._by_epoch[1990].set_index("anon_id")
        df2010 = self._by_epoch[2010].set_index("anon_id")
        df2020 = self._by_epoch[2020].copy()
        ids = df2020["anon_id"].tolist()

        p1990 = df1990.reindex(ids)["prob_built_up"].fillna(0.0).to_numpy(dtype=np.float64)
        p2010 = df2010.reindex(ids)["prob_built_up"].fillna(0.0).to_numpy(dtype=np.float64)
        p2020 = df2020["prob_built_up"].to_numpy(dtype=np.float64)
        p_water = df2020["prob_water"].to_numpy(dtype=np.float64)
        p_veg = df2020["prob_natural_vegetation"].to_numpy(dtype=np.float64)
        slope = df2020["slope_deg"].to_numpy(dtype=np.float64)
        lats = df2020["lat"].to_numpy(dtype=np.float64)
        lons = df2020["lon"].to_numpy(dtype=np.float64)

        # Nearest distance to major PMR urban / IT / industrial anchors
        min_anchor_km = np.full(len(df2020), 999.0, dtype=np.float64)
        for alat, alon in PMR_GROWTH_ANCHORS.values():
            min_anchor_km = np.minimum(min_anchor_km, _haversine_km_vec(alat, alon, lats, lons))

        vel_30 = np.maximum(0.0, (p2020 - p1990) / 3.0)
        vel_10 = np.maximum(0.0, p2020 - p2010)
        momentum = 0.45 * vel_30 + 0.55 * vel_10
        terrain_factor = np.clip(1.0 - slope / 22.0, 0.08, 1.0)
        corridor_pull = np.exp(-min_anchor_km / 10.0)
        land_mask = np.where(
            p_water >= 0.45,
            0.04,
            np.where((p_veg >= 0.55) & (slope >= 8.0), 0.22, 1.0),
        )
        raw_step = (0.60 * momentum + 0.24 * corridor_pull) * terrain_factor * land_mask
        headroom = np.maximum(0.0, 0.96 - p2020)

        for target_ep, decade_horizon in ((2025, 0.5), (2030, 1.0)):
            proj_built = np.clip(
                p2020 + headroom * (1.0 - np.exp(-decade_horizon * raw_step * 2.3)),
                p2020,
                0.96,
            )
            df_proj = df2020.copy()
            df_proj["epoch"] = target_ep
            rem_2020 = np.maximum(1e-6, 1.0 - p2020)
            rem_proj = np.maximum(0.0, 1.0 - proj_built)
            scale = rem_proj / rem_2020

            df_proj["prob_built_up"] = np.round(proj_built, 4)
            for non_built in ("agriculture", "natural_vegetation", "water", "bare_sparse"):
                col = f"prob_{non_built}"
                df_proj[col] = np.round(df2020[col].to_numpy(dtype=np.float64) * scale, 4)

            prob_cols = [f"prob_{c}" for c in LULC_CLASSES]
            prob_mat = df_proj[prob_cols].to_numpy(dtype=np.float64)
            best_idx = np.argmax(prob_mat, axis=1)
            df_proj["pred_class"] = [LULC_CLASSES[i] for i in best_idx]
            df_proj["pred_confidence"] = np.round(np.max(prob_mat, axis=1), 4)
            df_proj["urban_expansion_delta_1990_2020"] = np.round(proj_built - p1990, 4)
            self._by_epoch[target_ep] = df_proj.reset_index(drop=True)

    def query_location(
        self,
        lat: float,
        lon: float,
        k: int = 8,
        max_radius_km: float = 15.0,
    ) -> Dict[str, Any]:
        """Compute IDW spatial LULC & 1990->2020 urban expansion indicators around (lat, lon)."""
        self._ensure_loaded()
        df2020 = self._by_epoch[2020]
        dists = _haversine_km_vec(
            float(lat),
            float(lon),
            df2020["lat"].to_numpy(dtype=np.float64),
            df2020["lon"].to_numpy(dtype=np.float64),
        )
        order = np.argsort(dists)
        within_rad = order[dists[order] <= max_radius_km]
        chosen_idx = within_rad[:k] if len(within_rad) >= 3 else order[:k]

        chosen_dists = dists[chosen_idx]
        weights = 1.0 / np.maximum(chosen_dists, 0.25) ** 1.5
        weights = weights / np.sum(weights)
        chosen_ids = df2020.iloc[chosen_idx]["anon_id"].tolist()

        # Compute epoch-by-epoch class probability & built-up trend across 1990..2030
        trajectory_by_epoch: Dict[str, Dict[str, Any]] = {}
        for ep in ALL_EPOCHS:
            ep_df = self._by_epoch[ep].set_index("anon_id").reindex(chosen_ids)
            ep_probs: Dict[str, float] = {}
            for cname in LULC_CLASSES:
                col = f"prob_{cname}"
                vals = ep_df[col].fillna(0.0).to_numpy(dtype=np.float64)
                ep_probs[cname] = round(float(np.sum(vals * weights)), 4)
            dom_cls = max(ep_probs.items(), key=lambda kv: kv[1])[0]
            trajectory_by_epoch[str(ep)] = {
                "dominant_class": dom_cls,
                "built_up_prob": ep_probs["built_up"],
                "class_probabilities": ep_probs,
                "is_forecast": ep in FORECAST_EPOCHS,
            }

        sub2020 = df2020.iloc[chosen_idx]
        built_2020 = trajectory_by_epoch["2020"]["built_up_prob"]
        built_1990 = trajectory_by_epoch["1990"]["built_up_prob"]
        built_2025 = trajectory_by_epoch["2025"]["built_up_prob"]
        built_2030 = trajectory_by_epoch["2030"]["built_up_prob"]
        delta_1990_2020 = round(built_2020 - built_1990, 4)
        delta_2020_2030 = round(built_2030 - built_2020, 4)

        mean_ndvi = round(float(np.sum(sub2020["dry_ndvi"].to_numpy(dtype=np.float64) * weights)), 4)
        mean_ndbi = round(float(np.sum(sub2020["dry_ndbi"].to_numpy(dtype=np.float64) * weights)), 4)
        mean_mndwi = round(float(np.sum(sub2020["dry_mndwi"].to_numpy(dtype=np.float64) * weights)), 4)
        elev_m = round(float(np.sum(sub2020["elevation_m"].to_numpy(dtype=np.float64) * weights)), 1)
        slope_deg = round(float(np.sum(sub2020["slope_deg"].to_numpy(dtype=np.float64) * weights)), 2)

        nearest_row = df2020.iloc[int(order[0])]
        return {
            "query_coordinates": [round(float(lat), 6), round(float(lon), 6)],
            "dominant_lulc_2020": trajectory_by_epoch["2020"]["dominant_class"],
            "dominant_lulc_2025": trajectory_by_epoch["2025"]["dominant_class"],
            "dominant_lulc_2030": trajectory_by_epoch["2030"]["dominant_class"],
            "class_probabilities_2020": trajectory_by_epoch["2020"]["class_probabilities"],
            "class_probabilities_2030": trajectory_by_epoch["2030"]["class_probabilities"],
            "urban_growth_prob_2020": built_2020,
            "urban_growth_prob_1990": built_1990,
            "urban_growth_prob_2025": built_2025,
            "urban_growth_prob_2030": built_2030,
            "urban_expansion_delta_1990_2020": delta_1990_2020,
            "projected_expansion_delta_2020_2030": delta_2020_2030,
            "urban_growth_pressure_tier": (
                "High Expansion Core"
                if built_2030 >= 0.55 or delta_2020_2030 >= 0.12 or delta_1990_2020 >= 0.15
                else "Active Peri-Urban Transition"
                if built_2030 >= 0.25 or delta_2020_2030 >= 0.05 or delta_1990_2020 >= 0.06
                else "Low-Density / Rural Matrix"
            ),
            "mean_ndvi_2020": mean_ndvi,
            "mean_ndbi_2020": mean_ndbi,
            "mean_mndwi_2020": mean_mndwi,
            "elevation_m": elev_m,
            "slope_deg": slope_deg,
            "nearest_grid_point": {
                "anon_id": str(nearest_row["anon_id"]),
                "distance_km": round(float(dists[order[0]]), 2),
                "pred_class_2020": str(nearest_row["pred_class"]),
                "built_up_prob_2020": float(nearest_row["prob_built_up"]),
            },
            "grid_points_within_5km": int(np.sum(dists <= 5.0)),
            "grid_points_within_10km": int(np.sum(dists <= 10.0)),
            "k_interpolated": len(chosen_idx),
            "trajectory_by_epoch": trajectory_by_epoch,
            "integration_transport": "direct_in_process_module",
            "model1_mode": "pilot_exploratory",
            "is_pilot_exploratory": True,
            "is_exploratory_forecast": True,
            "forecast_method": "empirical_trend_terrain_corridor_projection",
            "is_confirmatory_validated": False,
            "is_mocked": False,
            "data_provenance": "model1_pilot_landsat_stac_surface",
        }

    def get_surface_points(self, epoch: int = 2020, limit: int = 1340) -> Dict[str, Any]:
        """Return compact spatial grid points for Leaflet visualization (1990..2030)."""
        self._ensure_loaded()
        ep = int(epoch) if int(epoch) in ALL_EPOCHS else 2020
        df = self._by_epoch[ep].head(max(1, min(2000, int(limit))))
        points = [
            {
                "anon_id": r["anon_id"],
                "dataset": r["dataset"],
                "lat": float(r["lat"]),
                "lon": float(r["lon"]),
                "pred_class": r["pred_class"],
                "confidence": float(r["pred_confidence"]),
                "built_up_prob": float(r["prob_built_up"]),
                "urban_delta": float(r["urban_expansion_delta_1990_2020"]),
                "dry_ndvi": float(r["dry_ndvi"]),
                "elevation_m": float(r["elevation_m"]),
            }
            for r in df.to_dict(orient="records")
        ]
        return {
            "epoch": ep,
            "is_forecast": ep in FORECAST_EPOCHS,
            "total_points": len(points),
            "points": points,
            "is_pilot_exploratory": True,
            "is_confirmatory_validated": False,
        }

    def get_summary(self) -> Dict[str, Any]:
        """Return district-wide Model 1 pilot surface stats, 2025/2030 corridors, metrics & readiness gates."""
        self._ensure_loaded()
        epoch_shares: Dict[str, Dict[str, float]] = {}
        for ep in ALL_EPOCHS:
            df_ep = self._by_epoch[ep]
            counts = df_ep["pred_class"].value_counts(normalize=True).to_dict()
            epoch_shares[str(ep)] = {
                cls: round(float(counts.get(cls, 0.0) * 100.0), 2)
                for cls in LULC_CLASSES
            }

        corridors = []
        for cname, (clat, clon) in PMR_GROWTH_ANCHORS.items():
            q = self.query_location(clat, clon)
            corridors.append({
                "corridor_name": cname,
                "lat": clat,
                "lon": clon,
                "dominant_lulc_2020": q["dominant_lulc_2020"],
                "dominant_lulc_2030": q["dominant_lulc_2030"],
                "built_up_prob_1990": q["urban_growth_prob_1990"],
                "built_up_prob_2020": q["urban_growth_prob_2020"],
                "built_up_prob_2025": q["urban_growth_prob_2025"],
                "built_up_prob_2030": q["urban_growth_prob_2030"],
                "delta_1990_2020": q["urban_expansion_delta_1990_2020"],
                "delta_2020_2030": q["projected_expansion_delta_2020_2030"],
                "pressure_tier": q["urban_growth_pressure_tier"],
                "elevation_m": q["elevation_m"],
                "slope_deg": q["slope_deg"],
            })
        corridors.sort(key=lambda c: (c["delta_2020_2030"], c["built_up_prob_2030"]), reverse=True)

        readiness = evaluate_readiness()
        rep = self._pilot_report or {}
        ds = rep.get("dataset_summary", {})
        sel_name = rep.get("selected_model_by_t1_cv", "RandomForest")
        gold_eval = rep.get("gold_blind_evaluation", {}).get(sel_name, {})

        return {
            "model1_mode": "pilot_exploratory",
            "is_pilot_exploratory": True,
            "is_confirmatory_validated": False,
            "total_pmr_grid_points": int(len(self._by_epoch[2020])),
            "epoch_class_shares_pct": epoch_shares,
            "urbanisation_corridors": corridors,
            "pilot_training": {
                "timestamp_utc": rep.get("timestamp_utc"),
                "selected_model": sel_name,
                "t1_samples": ds.get("t1_samples"),
                "gold_samples": ds.get("gold_samples"),
                "feature_count": ds.get("feature_count"),
                "gold_accuracy": gold_eval.get("accuracy"),
                "gold_macro_f1": gold_eval.get("macro_f1"),
                "gold_cohens_kappa": gold_eval.get("cohens_kappa"),
            },
            "readiness": {
                "overall_decision": readiness["overall_decision"],
                "is_training_allowed": readiness["is_training_allowed"],
                "checklist": readiness["checklist"],
            },
        }


_DEFAULT_ENGINE: Optional[LULCSurfaceEngine] = None
_ENGINE_LOCK = threading.Lock()


def get_lulc_engine() -> LULCSurfaceEngine:
    global _DEFAULT_ENGINE
    with _ENGINE_LOCK:
        if _DEFAULT_ENGINE is None:
            _DEFAULT_ENGINE = LULCSurfaceEngine()
        return _DEFAULT_ENGINE


def query_lulc_context(lat: float, lon: float) -> Dict[str, Any]:
    return get_lulc_engine().query_location(lat, lon)
