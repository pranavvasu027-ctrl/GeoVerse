"""
valuation_model.py
==================
Property Valuation & Scenario Analysis Engine.
GeoVerse Model 2 — Property Valuation and Scenario Comparison.

Features:
1. Multi-model chronological benchmark (Random Forest, XGBoost, and Trend-Decomposed Hybrid)
   predicting price_per_sqft and deriving total property valuation.
2. Time-Consistent Train/Test Split (prevents temporal data leakage).
3. Live Model 3 AccessibilityClient integration (transit travel times & accessibility score).
4. Exact TreeSHAP / linear+residual per-prediction feature attributions.
5. Single Property Valuation Inference with 95% Prediction Intervals & What-If Simulator.
6. Support for swapping in real Pune CSV transaction datasets with honest provenance tracking.
"""

import os
import sys
import math
from pathlib import Path
from typing import Dict, Any, List, Tuple, Optional

import numpy as np
import pandas as pd
import joblib

from sklearn.pipeline import Pipeline
from sklearn.compose import ColumnTransformer
from sklearn.preprocessing import StandardScaler, OneHotEncoder
from sklearn.ensemble import RandomForestRegressor, HistGradientBoostingRegressor
from sklearn.linear_model import Ridge
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score

try:
    from xgboost import XGBRegressor
    import xgboost as xgb
    HAS_XGBOOST = True
except ImportError:
    XGBRegressor = None
    xgb = None
    HAS_XGBOOST = False

try:
    import shap
    HAS_SHAP = True
except ImportError:
    shap = None
    HAS_SHAP = False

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
from data_processing import haversine_km, nearest_distance, enrich_dataframe_with_transit
from accessibility_client import AccessibilityClient
from lulc_client import LULCClient

MODEL_CHECKPOINT_PATH = DATA_DIR / "model_checkpoint.joblib"
MODEL_FORMAT_VERSION = "geoverse_m2_v2.2"

# Regional Normalization Extents for Pune Metropolitan Region
REGIONAL_EXTENTS = {
    "distance_to_metro_km": (0.0, 7.71),
    "distance_to_it_hub_km": (0.06, 11.82),
    "commercial_density": (38.0, 90.0),
    "schools_nearby": (11.0, 30.0),
    "hospitals_nearby": (5.0, 16.0),
    "amenities_combined": (16.0, 46.0),
    "distance_to_highway_km": (0.23, 11.26)
}

NUMERIC_FEATURES = [
    "year_observed",
    "area_sqft",
    "bedrooms",
    "property_age_years",
    "distance_to_metro_km",
    "distance_to_highway_km",
    "distance_to_it_hub_km",
    "distance_to_ring_road_km",
    "ready_reckoner_psf",
    "rera_registered",
    "rbi_repo_rate_pct",
    "infrastructure_score",
    "commercial_density",
    "schools_nearby",
    "hospitals_nearby",
    "population_growth_pct",
    "new_projects_count",
    "transit_accessibility_score",
    "mean_hub_travel_time_mins",
    "min_hub_travel_time_mins",
    "first_mile_distance_km",
]

CATEGORICAL_FEATURES = [
    "property_type",
    "zone",
    "govt_scheme_benefit",
    "water_supply_type",
    "amenities_tier",
]

VALID_PROPERTY_TYPES = ["Apartment", "Villa", "Row House"]
VALID_GOVT_SCHEMES = ["None", "PMAY_Affordable", "Smart_City_Zone", "Ring_Road_Corridor"]
VALID_WATER_SUPPLY_TYPES = ["PMC_PCMC_Piped", "Mixed_Borewell", "Tanker_Dependent"]
VALID_AMENITIES_TIERS = ["Basic", "Standard", "Premium_Gated"]

FEATURE_LABELS = {
    "year_observed": "Valuation Year (Market Trend)",
    "area_sqft": "Built-up Area (sq.ft.)",
    "bedrooms": "Bedrooms",
    "property_age_years": "Property Age (years)",
    "distance_to_metro_km": "Distance to Metro (km)",
    "distance_to_highway_km": "Distance to Highway (km)",
    "distance_to_it_hub_km": "Distance to IT Hub (km)",
    "distance_to_ring_road_km": "Distance to Pune Ring Road (km)",
    "tod_metro_zone": "TOD Metro Zone (<= 500m FSI Bonus)",
    "ready_reckoner_psf": "Govt Ready Reckoner Rate (INR/sq.ft.)",
    "rera_registered": "MahaRERA Registration",
    "rbi_repo_rate_pct": "RBI Policy Repo Rate (%)",
    "infrastructure_score": "Infrastructure Score",
    "commercial_density": "Commercial Density (2 km)",
    "schools_nearby": "Schools Nearby (2 km)",
    "hospitals_nearby": "Hospitals Nearby (2 km)",
    "population_growth_pct": "Locality Population Growth (%)",
    "new_projects_count": "Active New Projects",
    "transit_accessibility_score": "Model 3 Transit Accessibility Score",
    "mean_hub_travel_time_mins": "Model 3 Mean Hub Travel Time (min)",
    "min_hub_travel_time_mins": "Model 3 Min Hub Travel Time (min)",
    "first_mile_distance_km": "Model 3 First-Mile Distance (km)",
    "property_type": "Property Type",
    "zone": "Pune Zone",
    "govt_scheme_benefit": "Govt Scheme / Corridor Benefit",
    "water_supply_type": "Civic Water Supply Source",
    "amenities_tier": "Society Amenities Tier",
}


def _parse_finite_float(value: Any, field_name: str) -> float:
    """Parse float and reject NaN/Infinity values."""
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid {field_name}: {exc}") from exc
    if not math.isfinite(parsed):
        raise ValueError(f"{field_name} must be a finite number (got {value})")
    return parsed


def _parse_binary_flag(value: Any, field_name: str) -> int:
    """Parse boolean or 0/1 flag cleanly."""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        if not math.isfinite(float(value)) or value not in (0, 1, 0.0, 1.0):
            raise ValueError(f"{field_name} must be 0/1 or boolean (got {value})")
        return int(value)
    text = str(value).strip().lower()
    if text in ("1", "true", "yes"):
        return 1
    if text in ("0", "false", "no"):
        return 0
    raise ValueError(f"{field_name} must be 0/1 or boolean (got {value})")


def compute_normalized_infra_score(
    dist_metro: float,
    dist_it: float,
    commercial: float,
    schools: float,
    hospitals: float,
    dist_highway: float
) -> float:
    """
    Computes infrastructure score [0 - 100] normalized against regional PMR extents.
    Formula:
      0.30 * inv_metro + 0.25 * inv_it + 0.20 * commercial + 0.15 * amenities + 0.10 * inv_highway
    """
    ext = REGIONAL_EXTENTS
    inv_m = 1.0 - max(0.0, min(1.0, (dist_metro - ext["distance_to_metro_km"][0]) / (ext["distance_to_metro_km"][1] - ext["distance_to_metro_km"][0])))
    inv_it = 1.0 - max(0.0, min(1.0, (dist_it - ext["distance_to_it_hub_km"][0]) / (ext["distance_to_it_hub_km"][1] - ext["distance_to_it_hub_km"][0])))
    comm = max(0.0, min(1.0, (commercial - ext["commercial_density"][0]) / (ext["commercial_density"][1] - ext["commercial_density"][0])))
    amen = max(0.0, min(1.0, (schools + hospitals - ext["amenities_combined"][0]) / (ext["amenities_combined"][1] - ext["amenities_combined"][0])))
    inv_hwy = 1.0 - max(0.0, min(1.0, (dist_highway - ext["distance_to_highway_km"][0]) / (ext["distance_to_highway_km"][1] - ext["distance_to_highway_km"][0])))

    score = (
        0.30 * inv_m +
        0.25 * inv_it +
        0.20 * comm +
        0.15 * amen +
        0.10 * inv_hwy
    ) * 100.0
    return round(float(score), 2)


class TrendDecomposedEstimator:
    """
    Hybrid log-price-per-sqft estimator combining:
      1. Ridge regression capturing smooth temporal appreciation + linear spatial baselines.
      2. Non-linear tree ensemble (XGBoost or HistGradientBoosting/RF) fitting residuals.
    Supports exact linear + TreeSHAP feature attribution in log-price space.
    """

    def __init__(self, use_xgboost: bool = True, random_state: int = 42):
        self.use_xgboost = use_xgboost and HAS_XGBOOST
        self.random_state = random_state
        self.preprocessor: Optional[ColumnTransformer] = None
        self.trend_model = Ridge(alpha=5.0)
        self.residual_model = None
        self.feature_names_out: List[str] = []
        self.base_log_psf: float = 8.8
        self.feature_means_: Optional[np.ndarray] = None

    def _make_preprocessor(self) -> ColumnTransformer:
        return ColumnTransformer(
            transformers=[
                ("num", StandardScaler(), NUMERIC_FEATURES),
                ("cat", OneHotEncoder(handle_unknown="ignore", sparse_output=False), CATEGORICAL_FEATURES),
            ]
        )

    def fit(self, X: pd.DataFrame, y_psf: np.ndarray) -> "TrendDecomposedEstimator":
        self.preprocessor = self._make_preprocessor()
        X_trans = self.preprocessor.fit_transform(X)
        self.feature_names_out = list(self.preprocessor.get_feature_names_out())
        self.feature_means_ = np.mean(X_trans, axis=0)

        y_log = np.log(np.clip(y_psf.astype(float), 100.0, None))
        self.base_log_psf = float(np.mean(y_log))

        self.trend_model = Ridge(alpha=5.0)
        self.trend_model.fit(X_trans, y_log)
        trend_pred = self.trend_model.predict(X_trans)
        residuals = y_log - trend_pred

        # Exclude valuation year from residual trees so temporal extrapolation stays linear
        year_idx = 0
        X_res = np.delete(X_trans, year_idx, axis=1)

        if self.use_xgboost:
            self.residual_model = XGBRegressor(
                n_estimators=180,
                max_depth=4,
                learning_rate=0.06,
                subsample=0.85,
                colsample_bytree=0.85,
                reg_lambda=2.0,
                random_state=self.random_state,
                n_jobs=1,
            )
        else:
            self.residual_model = RandomForestRegressor(
                n_estimators=150,
                max_depth=10,
                min_samples_split=4,
                random_state=self.random_state,
                n_jobs=-1,
            )
        self.residual_model.fit(X_res, residuals)
        return self

    def predict(self, X: pd.DataFrame) -> np.ndarray:
        X_trans = self.preprocessor.transform(X)
        trend_log = self.trend_model.predict(X_trans)
        X_res = np.delete(X_trans, 0, axis=1)
        res_log = self.residual_model.predict(X_res)
        return np.exp(trend_log + res_log)

    def _parent_feature_name(self, transformed_name: str) -> str:
        raw = transformed_name.split("__", 1)[-1]
        for cat_col in CATEGORICAL_FEATURES:
            if raw.startswith(f"{cat_col}_"):
                return cat_col
        return raw

    def explain_row(self, X_row: pd.DataFrame, area_sqft: float) -> Dict[str, Any]:
        """
        Computes exact per-feature contributions in log-price space and maps them to INR.
        """
        X_trans = self.preprocessor.transform(X_row)
        x_vec = X_trans[0]
        mean_vec = self.feature_means_ if self.feature_means_ is not None else np.zeros_like(x_vec)

        # 1. Exact linear Ridge contributions relative to training feature mean
        linear_contribs = self.trend_model.coef_ * (x_vec - mean_vec)

        # 2. TreeSHAP contributions for the residual model (without year_observed index 0)
        X_res = np.delete(X_trans, 0, axis=1)
        res_contribs = np.zeros(len(x_vec), dtype=float)
        if self.use_xgboost and HAS_XGBOOST:
            dmat = xgb.DMatrix(X_res)
            shap_vals = self.residual_model.get_booster().predict(dmat, pred_contribs=True)[0]
            # Last element is bias; map non-year features back to full vector indices 1..N-1
            res_contribs[1:] = shap_vals[:-1]
            method = "hybrid_ridge_plus_treeshap"
        elif HAS_SHAP and hasattr(self.residual_model, "estimators_"):
            explainer = shap.TreeExplainer(self.residual_model)
            shap_vals = np.asarray(explainer.shap_values(X_res)).reshape(-1)
            res_contribs[1:] = shap_vals
            method = "hybrid_ridge_plus_shap"
        else:
            # Local finite-difference sensitivity around mean for residual RF
            base_res = float(self.residual_model.predict(np.delete(mean_vec.reshape(1, -1), 0, axis=1))[0])
            mean_res_vec = np.delete(mean_vec, 0)
            for idx in range(1, len(x_vec)):
                probe = mean_res_vec.copy()
                probe[idx - 1] = x_vec[idx]
                res_contribs[idx] = float(self.residual_model.predict(probe.reshape(1, -1))[0]) - base_res
            method = "hybrid_ridge_plus_local_sensitivity"

        total_log_contribs = linear_contribs + res_contribs

        # Group transformed columns back to original feature names
        grouped: Dict[str, float] = {}
        for name, val in zip(self.feature_names_out, total_log_contribs):
            parent = self._parent_feature_name(name)
            grouped[parent] = grouped.get(parent, 0.0) + float(val)

        pred_psf = float(self.predict(X_row)[0])
        base_psf = float(np.exp(self.base_log_psf))
        pred_total = pred_psf * area_sqft
        base_total = base_psf * area_sqft
        delta_total = pred_total - base_total

        sum_phi = sum(grouped.values())
        attributions = []
        for feat, phi in grouped.items():
            if abs(sum_phi) > 1e-9:
                inr_impact = (phi / sum_phi) * delta_total
            else:
                inr_impact = 0.0
            pct_impact = (math.exp(phi) - 1.0) * 100.0
            attributions.append({
                "feature": feat,
                "label": FEATURE_LABELS.get(feat, feat),
                "impact_inr": round(float(inr_impact), 0),
                "impact_pct": round(float(pct_impact), 2),
            })

        attributions.sort(key=lambda item: abs(item["impact_inr"]), reverse=True)
        return {
            "method": method,
            "baseline_price_per_sqft_inr": round(base_psf, 2),
            "baseline_valuation_inr": round(base_total, 0),
            "top_drivers": attributions[:8],
            "all_drivers": attributions,
        }


def _evaluate_predictions(y_true_price: np.ndarray, y_pred_price: np.ndarray, y_true_psf: np.ndarray, y_pred_psf: np.ndarray) -> Dict[str, float]:
    mae = float(mean_absolute_error(y_true_price, y_pred_price))
    rmse = float(np.sqrt(mean_squared_error(y_true_price, y_pred_price)))
    r2 = float(r2_score(y_true_price, y_pred_price))
    mape = float(np.mean(np.abs((y_true_price - y_pred_price) / np.clip(y_true_price, 1.0, None))) * 100.0)

    mae_psf = float(mean_absolute_error(y_true_psf, y_pred_psf))
    rmse_psf = float(np.sqrt(mean_squared_error(y_true_psf, y_pred_psf)))
    r2_psf = float(r2_score(y_true_psf, y_pred_psf))
    mape_psf = float(np.mean(np.abs((y_true_psf - y_pred_psf) / np.clip(y_true_psf, 1.0, None))) * 100.0)

    return {
        "mae_inr": round(mae, 2),
        "rmse_inr": round(rmse, 2),
        "r2_score": round(r2, 4),
        "mape_pct": round(mape, 2),
        "mae_psf_inr": round(mae_psf, 2),
        "rmse_psf_inr": round(rmse_psf, 2),
        "r2_psf": round(r2_psf, 4),
        "mape_psf_pct": round(mape_psf, 2),
    }


class PropertyValuationModel:
    """
    Trained property valuation regressor for Pune Metropolitan Region.
    Benchmarks Random Forest, XGBoost, and Trend-Decomposed Hybrid models,
    integrates Model 3 transit accessibility features, and explains predictions.
    """

    def __init__(
        self,
        model_path: Optional[Path] = None,
        accessibility_client: Optional[AccessibilityClient] = None,
        lulc_client: Optional[LULCClient] = None,
    ):
        self.model_path = Path(model_path) if model_path else MODEL_CHECKPOINT_PATH
        self.accessibility_client = accessibility_client or AccessibilityClient()
        self.lulc_client = lulc_client or LULCClient()
        self.pipeline: Optional[Any] = None
        self.metrics: Dict[str, Any] = {}
        self.model_comparison: List[Dict[str, Any]] = []
        self.feature_importances: List[Dict[str, Any]] = []
        self.active_model_name: str = "Trend-Decomposed Ridge + XGBoost"
        self.residual_std: float = 450000.0
        self.residual_psf_std: float = 650.0
        self.version = MODEL_FORMAT_VERSION
        self.default_prediction_year: int = 2024
        self.data_source_type: str = "synthetic_documented"
        self.real_growth_rate: Optional[float] = None
        self.dataset_summary: Dict[str, Any] = {}
        self._load_or_train_default()

    def _build_sklearn_pipeline(self, model_kind: str = "rf") -> Pipeline:
        preprocessor = ColumnTransformer(
            transformers=[
                ("num", StandardScaler(), NUMERIC_FEATURES),
                ("cat", OneHotEncoder(handle_unknown="ignore", sparse_output=False), CATEGORICAL_FEATURES)
            ]
        )
        if model_kind == "xgb" and HAS_XGBOOST:
            regressor = XGBRegressor(
                n_estimators=180,
                max_depth=5,
                learning_rate=0.06,
                subsample=0.85,
                colsample_bytree=0.85,
                random_state=42,
                n_jobs=1,
            )
        elif model_kind == "xgb":
            regressor = HistGradientBoostingRegressor(max_depth=6, random_state=42)
        else:
            regressor = RandomForestRegressor(
                n_estimators=120,
                max_depth=12,
                min_samples_split=4,
                random_state=42,
                n_jobs=-1
            )
        return Pipeline(steps=[("preprocessor", preprocessor), ("regressor", regressor)])

    def _compute_global_importances(self, estimator: Any) -> List[Dict[str, Any]]:
        grouped: Dict[str, float] = {}
        if hasattr(estimator, "residual_model") and hasattr(estimator, "trend_model"):
            names = estimator.feature_names_out
            if hasattr(estimator.residual_model, "feature_importances_"):
                res_imp = np.zeros(len(names), dtype=float)
                res_imp[1:] = estimator.residual_model.feature_importances_
                ridge_imp = np.abs(estimator.trend_model.coef_)
                ridge_norm = ridge_imp / max(float(np.sum(ridge_imp)), 1e-9)
                res_norm = res_imp / max(float(np.sum(res_imp)), 1e-9)
                combined = 0.65 * ridge_norm + 0.35 * res_norm
            else:
                combined = np.abs(estimator.trend_model.coef_)
            for name, val in zip(names, combined):
                parent = estimator._parent_feature_name(name)
                grouped[parent] = grouped.get(parent, 0.0) + float(val)
        elif hasattr(estimator, "named_steps"):
            pre = estimator.named_steps["preprocessor"]
            reg = estimator.named_steps["regressor"]
            names = list(pre.get_feature_names_out())
            if hasattr(reg, "feature_importances_"):
                for name, val in zip(names, reg.feature_importances_):
                    raw = name.split("__", 1)[-1]
                    for cat_col in CATEGORICAL_FEATURES:
                        if raw.startswith(f"{cat_col}_"):
                            raw = cat_col
                            break
                    grouped[raw] = grouped.get(raw, 0.0) + float(val)

        total = sum(grouped.values()) or 1.0
        items = [
            {
                "feature": k,
                "label": FEATURE_LABELS.get(k, k),
                "importance_pct": round((v / total) * 100.0, 2),
            }
            for k, v in grouped.items()
        ]
        items.sort(key=lambda x: x["importance_pct"], reverse=True)
        return items

    def train(
        self,
        data_path: Optional[Path] = None,
        df_override: Optional[pd.DataFrame] = None,
        save_checkpoint: bool = True
    ) -> Dict[str, Any]:
        """
        Trains and benchmarks candidate models using strict chronological separation:
        Train: earlier years (<= max_year - 1)
        Holdout Test: latest year (2024 for default dataset)
        """
        if df_override is not None:
            df = df_override.copy()
        else:
            csv_file = Path(data_path) if data_path else (DATA_DIR / "processed" / "master_training_data.csv")
            if not csv_file.exists():
                raise FileNotFoundError(f"Training data not found at {csv_file}")
            df = pd.read_csv(csv_file)

        if "year_observed" not in df.columns and "year" in df.columns:
            df["year_observed"] = df["year"]

        # Ensure Model 3 transit features are present
        df = enrich_dataframe_with_transit(df, accessibility_client=self.accessibility_client)

        # Fill optional numeric/categorical columns safely if absent or NaN
        # Note: pandas parses literal "None" as NaN by default, so fillna("None") restores it.
        defaults = {
            "population_growth_pct": 2.5,
            "new_projects_count": 4,
            "schools_nearby": 18,
            "hospitals_nearby": 9,
            "commercial_density": 65.0,
            "property_age_years": 0,
            "bedrooms": 2,
            "rera_registered": 1,
            "govt_scheme_benefit": "None",
            "water_supply_type": "PMC_PCMC_Piped",
            "amenities_tier": "Standard",
        }
        for col, val in defaults.items():
            if col not in df.columns:
                df[col] = val
            else:
                df[col] = df[col].fillna(val)

        if "distance_to_ring_road_km" not in df.columns or df["distance_to_ring_road_km"].isna().any():
            computed_rr_dist = [
                nearest_distance(float(lat), float(lon), RING_ROAD_NODES)[0]
                for lat, lon in zip(df["latitude"], df["longitude"])
            ]
            if "distance_to_ring_road_km" not in df.columns:
                df["distance_to_ring_road_km"] = computed_rr_dist
            else:
                df["distance_to_ring_road_km"] = df["distance_to_ring_road_km"].fillna(
                    pd.Series(computed_rr_dist, index=df.index)
                )

        if "tod_metro_zone" not in df.columns or df["tod_metro_zone"].isna().any():
            computed_tod = (df["distance_to_metro_km"].astype(float) <= 0.5).astype(int)
            if "tod_metro_zone" not in df.columns:
                df["tod_metro_zone"] = computed_tod
            else:
                df["tod_metro_zone"] = df["tod_metro_zone"].fillna(computed_tod).astype(int)

        if "rbi_repo_rate_pct" not in df.columns or df["rbi_repo_rate_pct"].isna().any():
            mapped_repo = df["year_observed"].astype(int).map(lambda y: float(RBI_REPO_RATE_BY_YEAR.get(int(y), 6.25)))
            if "rbi_repo_rate_pct" not in df.columns:
                df["rbi_repo_rate_pct"] = mapped_repo
            else:
                df["rbi_repo_rate_pct"] = df["rbi_repo_rate_pct"].fillna(mapped_repo)

        if "ready_reckoner_psf" not in df.columns or df["ready_reckoner_psf"].isna().any():
            computed_rr_psf = [
                round(
                    float(LOCALITY_POLICY_DEFAULTS.get(str(loc), {}).get("base_rr_2019", 4500.0))
                    * (1.045 ** max(0, int(yr) - 2019)),
                    2,
                )
                for loc, yr in zip(df["locality_name"], df["year_observed"])
            ]
            if "ready_reckoner_psf" not in df.columns:
                df["ready_reckoner_psf"] = computed_rr_psf
            else:
                df["ready_reckoner_psf"] = df["ready_reckoner_psf"].fillna(
                    pd.Series(computed_rr_psf, index=df.index)
                )

        # Determine data provenance truthfully
        if "data_source" in df.columns:
            sources = set(df["data_source"].dropna().astype(str).unique().tolist())
            self.data_source_type = "synthetic_documented" if any("synthetic" in s for s in sources) else "real_user_csv"
        else:
            self.data_source_type = "real_user_csv"

        # Chronological holdout split
        max_year = int(df["year_observed"].max())
        holdout_year = 2024 if 2024 in df["year_observed"].values and max_year == 2024 else max_year
        train_df = df[df["year_observed"] < holdout_year].copy()
        test_df = df[df["year_observed"] == holdout_year].copy()

        split_strategy = "chronological_holdout"
        if len(train_df) == 0 or len(test_df) == 0:
            train_df = df.sample(frac=0.8, random_state=42)
            test_df = df.drop(train_df.index)
            split_strategy = "random_80_20_single_year_fallback"

        self.default_prediction_year = holdout_year

        X_train = train_df[NUMERIC_FEATURES + CATEGORICAL_FEATURES]
        y_train_psf = train_df["price_per_sqft"].to_numpy(dtype=float)

        X_test = test_df[NUMERIC_FEATURES + CATEGORICAL_FEATURES]
        y_test_psf = test_df["price_per_sqft"].to_numpy(dtype=float)
        y_test_price = test_df["price"].to_numpy(dtype=float)
        test_area = test_df["area_sqft"].to_numpy(dtype=float)

        candidates: List[Tuple[str, Any]] = [
            ("Random Forest (Baseline)", self._build_sklearn_pipeline("rf")),
            ("XGBoost Regressor" if HAS_XGBOOST else "HistGradientBoosting Regressor", self._build_sklearn_pipeline("xgb")),
            (
                "Trend-Decomposed Ridge + XGBoost" if HAS_XGBOOST else "Trend-Decomposed Ridge + RF",
                TrendDecomposedEstimator(use_xgboost=True, random_state=42),
            ),
        ]

        benchmark_rows = []
        fitted_candidates: Dict[str, Tuple[Any, Dict[str, float], np.ndarray]] = {}

        for name, est in candidates:
            est.fit(X_train, y_train_psf)
            pred_psf = np.clip(est.predict(X_test), 500.0, None)
            pred_price = pred_psf * test_area
            scores = _evaluate_predictions(y_test_price, pred_price, y_test_psf, pred_psf)
            row = {"model_name": name, **scores}
            benchmark_rows.append(row)
            fitted_candidates[name] = (est, scores, pred_price)

        # Select best candidate by lowest holdout RMSE
        best_row = min(benchmark_rows, key=lambda r: r["rmse_inr"])
        best_name = best_row["model_name"]
        best_est, best_scores, best_pred_price = fitted_candidates[best_name]

        for row in benchmark_rows:
            row["is_active"] = (row["model_name"] == best_name)

        residuals = y_test_price - best_pred_price
        pred_psf_best = best_pred_price / np.clip(test_area, 1.0, None)
        self.residual_std = float(np.std(residuals))
        self.residual_psf_std = float(np.std(y_test_psf - pred_psf_best))
        self.pipeline = best_est
        self.active_model_name = best_name
        self.model_comparison = benchmark_rows
        self.feature_importances = self._compute_global_importances(best_est)

        # Learn annualized market appreciation slope from empirical log(psf) trend when trained on real CSVs
        # (controls for locality & property_type without collinear Ready Reckoner dilution)
        self.real_growth_rate = None
        if self.data_source_type == "real_user_csv" and df["year_observed"].nunique() >= 2:
            try:
                trend_df = pd.DataFrame({
                    "year_centered": df["year_observed"].astype(float) - float(df["year_observed"].min()),
                    "locality_name": df["locality_name"].astype(str),
                    "property_type": df["property_type"].astype(str),
                })
                y_log_all = np.log(np.clip(df["price_per_sqft"].to_numpy(dtype=float), 100.0, None))
                trend_pre = ColumnTransformer(transformers=[
                    ("yr", "passthrough", ["year_centered"]),
                    ("grp", OneHotEncoder(handle_unknown="ignore", sparse_output=False), ["locality_name", "property_type"]),
                ])
                X_tr = trend_pre.fit_transform(trend_df)
                fe_ridge = Ridge(alpha=0.05)
                fe_ridge.fit(X_tr, y_log_all)
                log_slope = float(fe_ridge.coef_[0])
                learned_rate = math.exp(log_slope) - 1.0
                if math.isfinite(learned_rate):
                    self.real_growth_rate = round(max(-0.05, min(0.25, learned_rate)), 4)
            except Exception:
                self.real_growth_rate = None

        self.metrics = {
            **best_scores,
            "train_samples": int(len(train_df)),
            "test_samples": int(len(test_df)),
            "evaluation_holdout_year": int(holdout_year),
            "split_strategy": split_strategy,
            "active_model": best_name,
        }

        self.dataset_summary = {
            "total_rows": int(len(df)),
            "years": sorted(int(y) for y in df["year_observed"].unique().tolist()),
            "localities": sorted(str(loc) for loc in df["locality_name"].unique().tolist()),
            "data_source_type": self.data_source_type,
        }

        if save_checkpoint:
            checkpoint = {
                "pipeline": self.pipeline,
                "metrics": self.metrics,
                "model_comparison": self.model_comparison,
                "feature_importances": self.feature_importances,
                "active_model_name": self.active_model_name,
                "residual_std": self.residual_std,
                "residual_psf_std": self.residual_psf_std,
                "version": self.version,
                "default_prediction_year": self.default_prediction_year,
                "data_source_type": self.data_source_type,
                "real_growth_rate": self.real_growth_rate,
                "dataset_summary": self.dataset_summary,
            }
            self.model_path.parent.mkdir(parents=True, exist_ok=True)
            joblib.dump(checkpoint, self.model_path)

        return self.metrics

    def _load_or_train_default(self):
        """Loads serialized checkpoint if up-to-date, otherwise trains on default dataset."""
        if self.model_path.exists():
            try:
                checkpoint = joblib.load(self.model_path)
                if checkpoint.get("version") == MODEL_FORMAT_VERSION and checkpoint.get("pipeline") is not None:
                    self.pipeline = checkpoint["pipeline"]
                    self.metrics = checkpoint.get("metrics", {})
                    self.model_comparison = checkpoint.get("model_comparison", [])
                    self.feature_importances = checkpoint.get("feature_importances", [])
                    self.active_model_name = checkpoint.get("active_model_name", self.active_model_name)
                    self.residual_std = checkpoint.get("residual_std", 450000.0)
                    self.residual_psf_std = checkpoint.get("residual_psf_std", 650.0)
                    self.default_prediction_year = checkpoint.get("default_prediction_year", 2024)
                    self.data_source_type = checkpoint.get("data_source_type", "synthetic_documented")
                    self.real_growth_rate = checkpoint.get("real_growth_rate")
                    self.dataset_summary = checkpoint.get("dataset_summary", {})
                    return
            except Exception as e:
                print(f"Reloading/retraining checkpoint due to incompatibility ({e})")

        csv_file = DATA_DIR / "processed" / "master_training_data.csv"
        if csv_file.exists():
            self.train(csv_file)

    def _prepare_property_features(self, prop: Dict[str, Any]) -> Tuple[pd.DataFrame, Dict[str, Any]]:
        """
        Validates input fields, fills real geospatial anchors from LOCALITIES,
        fetches Model 3 transit indicators via AccessibilityClient, and builds feature row.
        """
        area = _parse_finite_float(prop.get("area_sqft", 0), "area_sqft")
        if area < 10.0 or area > 30000.0:
            raise ValueError(f"area_sqft must be between 10 and 30,000 (got {area})")

        try:
            raw_bed = prop.get("bedrooms", 2)
            if isinstance(raw_bed, bool):
                raise ValueError("boolean not accepted")
            bedrooms = int(raw_bed)
            if bedrooms < 1 or bedrooms > 12:
                raise ValueError(f"bedrooms must be between 1 and 12 (got {bedrooms})")
        except (TypeError, ValueError, OverflowError) as e:
            raise ValueError(f"Invalid bedrooms: {e}")

        try:
            raw_age = prop.get("property_age_years", 0)
            if isinstance(raw_age, bool):
                raise ValueError("boolean not accepted")
            age = int(raw_age)
            if age < 0 or age > 100:
                raise ValueError(f"property_age_years must be >= 0 and <= 100 (got {age})")
        except (TypeError, ValueError, OverflowError) as e:
            raise ValueError(f"Invalid property_age_years: {e}")

        try:
            raw_yr = prop.get("year_observed", prop.get("valuation_year", self.default_prediction_year))
            if isinstance(raw_yr, bool):
                raise ValueError("boolean not accepted")
            valuation_year = int(raw_yr)
            if valuation_year < 2015 or valuation_year > 2035:
                raise ValueError(f"year_observed must be between 2015 and 2035 (got {valuation_year})")
        except (TypeError, ValueError, OverflowError) as e:
            raise ValueError(f"Invalid year_observed: {e}")

        ptype = str(prop.get("property_type", "Apartment")).strip()
        if ptype not in VALID_PROPERTY_TYPES:
            raise ValueError(f"property_type must be one of {VALID_PROPERTY_TYPES} (got '{ptype}')")

        locality = prop.get("locality_name")
        lat = prop.get("latitude")
        lon = prop.get("longitude")
        if (lat is not None and lon is None) or (lat is None and lon is not None):
            raise ValueError("Both latitude and longitude must be provided together.")

        if locality and locality in LOCALITIES:
            loc_data = LOCALITIES[locality]
            zone = loc_data.get("zone", "Central")
            loc_lat = _parse_finite_float(lat, "latitude") if lat is not None else loc_data["lat"]
            loc_lon = _parse_finite_float(lon, "longitude") if lon is not None else loc_data["lon"]
        elif lat is not None and lon is not None:
            loc_lat = _parse_finite_float(lat, "latitude")
            loc_lon = _parse_finite_float(lon, "longitude")
            dists = {name: haversine_km(loc_lat, loc_lon, pt["lat"], pt["lon"]) for name, pt in LOCALITIES.items()}
            locality = min(dists, key=dists.get)
            loc_data = LOCALITIES[locality]
            zone = loc_data.get("zone", "Central")
        else:
            locality = "Hinjawadi"
            loc_data = LOCALITIES[locality]
            zone = loc_data.get("zone", "West Pune")
            loc_lat, loc_lon = loc_data["lat"], loc_data["lon"]

        if not (18.0 <= loc_lat <= 19.5 and 73.0 <= loc_lon <= 74.5):
            raise ValueError(
                f"Coordinates ({loc_lat}, {loc_lon}) are outside Pune Metropolitan Region bounds (lat 18.0-19.5, lon 73.0-74.5)."
            )

        # Load locality anchor POI stats when available so locality lookups match real data
        loc_anchor_defaults = {
            "Hinjawadi": (14, 6, 45),
            "Wakad": (22, 10, 68),
            "Baner": (26, 12, 82),
            "Balewadi": (18, 8, 55),
            "Kharadi": (20, 9, 71),
            "Hadapsar": (24, 14, 76),
            "Viman Nagar": (21, 11, 79),
            "Kothrud": (30, 16, 90),
            "Wagholi": (11, 5, 38),
            "Pimpri-Chinchwad": (28, 15, 84),
        }
        def_schools, def_hosp, def_comm = loc_anchor_defaults.get(locality, (18, 9, 65))

        dist_metro = prop.get("distance_to_metro_km")
        if dist_metro is None:
            dist_metro, _ = nearest_distance(loc_lat, loc_lon, METRO_STATIONS)
        else:
            dist_metro = max(0.0, _parse_finite_float(dist_metro, "distance_to_metro_km"))

        dist_highway = prop.get("distance_to_highway_km")
        if dist_highway is None:
            dist_highway, _ = nearest_distance(loc_lat, loc_lon, HIGHWAYS)
        else:
            dist_highway = max(0.0, _parse_finite_float(dist_highway, "distance_to_highway_km"))

        dist_it = prop.get("distance_to_it_hub_km")
        if dist_it is None:
            dist_it, _ = nearest_distance(loc_lat, loc_lon, IT_HUBS)
        else:
            dist_it = max(0.0, _parse_finite_float(dist_it, "distance_to_it_hub_km"))

        default_rr_dist, nearest_rr_node = nearest_distance(loc_lat, loc_lon, RING_ROAD_NODES)
        dist_ring_road = prop.get("distance_to_ring_road_km")
        if dist_ring_road is None or dist_ring_road == "":
            dist_ring_road = default_rr_dist
        else:
            dist_ring_road = max(0.0, _parse_finite_float(dist_ring_road, "distance_to_ring_road_km"))

        raw_tod = prop.get("tod_metro_zone")
        if raw_tod is None or raw_tod == "":
            tod_metro_zone = int(dist_metro <= 0.5)
        else:
            tod_metro_zone = _parse_binary_flag(raw_tod, "tod_metro_zone")

        policy_def = LOCALITY_POLICY_DEFAULTS.get(locality, {})

        raw_rr_psf = prop.get("ready_reckoner_psf")
        if raw_rr_psf is None or raw_rr_psf == "":
            base_rr_2019 = float(policy_def.get("base_rr_2019", 4500.0))
            ready_reckoner_psf = round(base_rr_2019 * (1.045 ** max(0, valuation_year - 2019)), 2)
        else:
            ready_reckoner_psf = _parse_finite_float(raw_rr_psf, "ready_reckoner_psf")
            if ready_reckoner_psf < 1000.0 or ready_reckoner_psf > 50000.0:
                raise ValueError(f"ready_reckoner_psf must be between 1,000 and 50,000 (got {ready_reckoner_psf})")

        raw_scheme = prop.get("govt_scheme_benefit")
        if raw_scheme is None or str(raw_scheme).strip() == "":
            govt_scheme_benefit = str(policy_def.get("govt_scheme_benefit", "None"))
        else:
            govt_scheme_benefit = str(raw_scheme).strip()
            if govt_scheme_benefit not in VALID_GOVT_SCHEMES:
                raise ValueError(f"govt_scheme_benefit must be one of {VALID_GOVT_SCHEMES} (got '{govt_scheme_benefit}')")

        raw_rera = prop.get("rera_registered")
        rera_registered = 1 if (raw_rera is None or raw_rera == "") else _parse_binary_flag(raw_rera, "rera_registered")

        raw_water = prop.get("water_supply_type")
        if raw_water is None or str(raw_water).strip() == "":
            water_supply_type = str(policy_def.get("water_supply_type", "PMC_PCMC_Piped"))
        else:
            water_supply_type = str(raw_water).strip()
            if water_supply_type not in VALID_WATER_SUPPLY_TYPES:
                raise ValueError(f"water_supply_type must be one of {VALID_WATER_SUPPLY_TYPES} (got '{water_supply_type}')")

        raw_amenities = prop.get("amenities_tier")
        if raw_amenities is None or str(raw_amenities).strip() == "":
            amenities_tier = "Standard"
        else:
            amenities_tier = str(raw_amenities).strip()
            if amenities_tier not in VALID_AMENITIES_TIERS:
                raise ValueError(f"amenities_tier must be one of {VALID_AMENITIES_TIERS} (got '{amenities_tier}')")

        raw_repo = prop.get("rbi_repo_rate_pct")
        if raw_repo is None or raw_repo == "":
            rbi_repo_rate_pct = float(RBI_REPO_RATE_BY_YEAR.get(valuation_year, 6.25 if valuation_year >= 2022 else 5.15))
        else:
            rbi_repo_rate_pct = _parse_finite_float(raw_repo, "rbi_repo_rate_pct")
            if rbi_repo_rate_pct < 1.0 or rbi_repo_rate_pct > 20.0:
                raise ValueError(f"rbi_repo_rate_pct must be between 1.0 and 20.0 (got {rbi_repo_rate_pct})")

        commercial = _parse_finite_float(prop.get("commercial_density", def_comm), "commercial_density")
        schools = int(_parse_finite_float(prop.get("schools_nearby", def_schools), "schools_nearby"))
        hospitals = int(_parse_finite_float(prop.get("hospitals_nearby", def_hosp), "hospitals_nearby"))
        pop_growth = _parse_finite_float(prop.get("population_growth_pct", 2.8), "population_growth_pct")
        new_projects = int(_parse_finite_float(prop.get("new_projects_count", 4), "new_projects_count"))

        infra = prop.get("infrastructure_score")
        if infra is None:
            infra = compute_normalized_infra_score(
                dist_metro=dist_metro,
                dist_it=dist_it,
                commercial=commercial,
                schools=schools,
                hospitals=hospitals,
                dist_highway=dist_highway
            )
        else:
            infra = max(0.0, min(100.0, _parse_finite_float(infra, "infrastructure_score")))

        # Fetch Model 3 transit accessibility indicators (REST -> in-process -> fallback)
        transit_ctx = self.accessibility_client.get_transit_features(loc_lat, loc_lon)
        transit_score = _parse_finite_float(prop.get("transit_accessibility_score", transit_ctx["transit_accessibility_score"]), "transit_accessibility_score")
        mean_hub_time = _parse_finite_float(prop.get("mean_hub_travel_time_mins", transit_ctx["mean_hub_travel_time_mins"]), "mean_hub_travel_time_mins")
        min_hub_time = _parse_finite_float(prop.get("min_hub_travel_time_mins", transit_ctx["min_hub_travel_time_mins"]), "min_hub_travel_time_mins")
        first_mile_km = _parse_finite_float(prop.get("first_mile_distance_km", transit_ctx["first_mile_distance_km"]), "first_mile_distance_km")

        feature_row = {
            "year_observed": valuation_year,
            "area_sqft": area,
            "bedrooms": bedrooms,
            "property_age_years": age,
            "distance_to_metro_km": dist_metro,
            "distance_to_highway_km": dist_highway,
            "distance_to_it_hub_km": dist_it,
            "distance_to_ring_road_km": dist_ring_road,
            "tod_metro_zone": tod_metro_zone,
            "ready_reckoner_psf": ready_reckoner_psf,
            "rera_registered": rera_registered,
            "rbi_repo_rate_pct": rbi_repo_rate_pct,
            "infrastructure_score": infra,
            "commercial_density": commercial,
            "schools_nearby": schools,
            "hospitals_nearby": hospitals,
            "population_growth_pct": pop_growth,
            "new_projects_count": new_projects,
            "transit_accessibility_score": transit_score,
            "mean_hub_travel_time_mins": mean_hub_time,
            "min_hub_travel_time_mins": min_hub_time,
            "first_mile_distance_km": first_mile_km,
            "property_type": ptype,
            "zone": zone,
            "govt_scheme_benefit": govt_scheme_benefit,
            "water_supply_type": water_supply_type,
            "amenities_tier": amenities_tier,
            "_resolved_locality": locality,
            "_resolved_lat": loc_lat,
            "_resolved_lon": loc_lon,
            "_nearest_ring_road_node": nearest_rr_node,
        }
        return pd.DataFrame([feature_row]), transit_ctx

    def _provenance_flags(self) -> Dict[str, Any]:
        is_synthetic = self.data_source_type != "real_user_csv"
        return {
            "data_provenance": (
                "trained_on_documented_synthetic_dataset"
                if is_synthetic
                else "trained_on_uploaded_real_dataset"
            ),
            "is_synthetic_training_data": is_synthetic,
            "is_real_registry_transaction": not is_synthetic,
        }

    def predict(self, property_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Predicts valuation for a single property, attaches Model 3 transit context,
        and provides feature attributions (TreeSHAP / trend contributions).
        """
        if self.pipeline is None:
            raise RuntimeError("Model pipeline is not fitted or loaded.")

        feat_df, transit_ctx = self._prepare_property_features(property_data)
        X_eval = feat_df[NUMERIC_FEATURES + CATEGORICAL_FEATURES]

        raw_psf = float(self.pipeline.predict(X_eval)[0])
        area = float(feat_df["area_sqft"].iloc[0])
        age = int(feat_df["property_age_years"].iloc[0])
        infra_score = float(feat_df["infrastructure_score"].iloc[0])

        # Structural age depreciation is learned directly from training data (no post-hoc double counting)
        adjusted_psf = max(1500.0, raw_psf)
        adjusted_price = adjusted_psf * area

        # 95% prediction interval scaled proportionally by property area
        psf_margin = 1.96 * self.residual_psf_std
        low_psf = max(adjusted_psf - psf_margin, 2500.0)
        high_psf = adjusted_psf + psf_margin
        low_bound = round(low_psf * area, 0)
        high_bound = round(high_psf * area, 0)

        # Multi-horizon future projections (Years 0..horizon_years)
        raw_horizon = property_data.get("forecast_horizon_years", 5)
        if isinstance(raw_horizon, bool):
            raise ValueError("Invalid forecast_horizon_years: boolean not accepted")
        try:
            horizon_years = max(1, min(10, int(raw_horizon)))
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"Invalid forecast_horizon_years: {exc}") from exc

        if self.data_source_type == "real_user_csv" and self.real_growth_rate is not None:
            annual_growth_rate = float(self.real_growth_rate)
        else:
            annual_growth_rate = 0.04 + (infra_score / 100.0) * 0.07

        loc_lat_val = round(float(feat_df["_resolved_lat"].iloc[0]), 6)
        loc_lon_val = round(float(feat_df["_resolved_lon"].iloc[0]), 6)
        lulc_ctx = self.lulc_client.get_lulc_indicators(loc_lat_val, loc_lon_val)
        use_urban_boost = bool(property_data.get("include_urbanisation_boost", False))
        urban_cagr_boost = 0.0
        if use_urban_boost:
            u_delta_30 = max(0.0, float(lulc_ctx.get("projected_expansion_delta_2020_2030", 0.0)))
            u_prob_30 = max(0.0, float(lulc_ctx.get("urban_growth_prob_2030", 0.0)))
            urban_cagr_boost = min(0.022, 0.07 * u_delta_30 + 0.01 * u_prob_30)
            annual_growth_rate += urban_cagr_boost

        future_1yr = round(adjusted_price * (1.0 + annual_growth_rate), 0)
        base_year = int(feat_df["year_observed"].iloc[0])

        future_projections = []
        for offset in range(horizon_years + 1):
            factor = (1.0 + annual_growth_rate) ** offset
            proj_psf = adjusted_psf * factor
            proj_val = round(adjusted_price * factor, 0)
            margin_h = psf_margin * math.sqrt(1.0 + 0.35 * offset)
            low_h = round(max(proj_psf - margin_h, 2500.0) * area, 0)
            high_h = round((proj_psf + margin_h) * area, 0)
            future_projections.append({
                "offset_years": offset,
                "year": base_year + offset,
                "estimated_valuation_inr": proj_val,
                "price_per_sqft_inr": round(proj_psf, 2),
                "lower_bound_inr": low_h,
                "upper_bound_inr": high_h,
                "cumulative_gain_inr": round(proj_val - adjusted_price, 0),
                "cumulative_gain_pct": round((factor - 1.0) * 100.0, 2),
            })

        if hasattr(self.pipeline, "explain_row"):
            explanation = self.pipeline.explain_row(X_eval, area)
        else:
            explanation = {
                "method": "global_feature_importance",
                "baseline_price_per_sqft_inr": round(adjusted_psf, 2),
                "baseline_valuation_inr": round(adjusted_price, 0),
                "top_drivers": [],
                "all_drivers": [],
            }

        rr_psf = float(feat_df["ready_reckoner_psf"].iloc[0])
        provenance = self._provenance_flags()
        return {
            "locality_name": feat_df["_resolved_locality"].iloc[0],
            "zone": feat_df["zone"].iloc[0],
            "latitude": loc_lat_val,
            "longitude": loc_lon_val,
            "valuation_year": base_year,
            "property_type": feat_df["property_type"].iloc[0],
            "area_sqft": area,
            "bedrooms": int(feat_df["bedrooms"].iloc[0]),
            "property_age_years": age,
            "estimated_valuation_inr": round(adjusted_price, 0),
            "price_per_sqft_inr": round(adjusted_psf, 2),
            "prediction_interval_95": {
                "lower_bound_inr": low_bound,
                "upper_bound_inr": high_bound
            },
            "future_valuation_1yr_inr": future_1yr,
            "future_projections": future_projections,
            "expected_annual_appreciation_pct": round(annual_growth_rate * 100.0, 2),
            "infrastructure_score": round(infra_score, 2),
            "distance_to_metro_km": round(float(feat_df["distance_to_metro_km"].iloc[0]), 2),
            "distance_to_it_hub_km": round(float(feat_df["distance_to_it_hub_km"].iloc[0]), 2),
            "distance_to_highway_km": round(float(feat_df["distance_to_highway_km"].iloc[0]), 2),
            "distance_to_ring_road_km": round(float(feat_df["distance_to_ring_road_km"].iloc[0]), 2),
            "nearest_ring_road_node": str(feat_df["_nearest_ring_road_node"].iloc[0]),
            "tod_metro_zone": bool(int(feat_df["tod_metro_zone"].iloc[0])),
            "ready_reckoner_psf_inr": round(rr_psf, 2),
            "ready_reckoner_valuation_inr": round(rr_psf * area, 0),
            "govt_market_premium_pct": round(((adjusted_psf - rr_psf) / max(rr_psf, 1.0)) * 100.0, 2),
            "govt_scheme_benefit": str(feat_df["govt_scheme_benefit"].iloc[0]),
            "rera_registered": bool(int(feat_df["rera_registered"].iloc[0])),
            "water_supply_type": str(feat_df["water_supply_type"].iloc[0]),
            "amenities_tier": str(feat_df["amenities_tier"].iloc[0]),
            "rbi_repo_rate_pct": round(float(feat_df["rbi_repo_rate_pct"].iloc[0]), 2),
            "accessibility_context": {
                "nearest_station": transit_ctx["nearest_transit_station"],
                "first_mile_distance_km": transit_ctx["first_mile_distance_km"],
                "transit_accessibility_score": round(float(feat_df["transit_accessibility_score"].iloc[0]), 1),
                "mean_hub_travel_time_mins": round(float(feat_df["mean_hub_travel_time_mins"].iloc[0]), 1),
                "min_hub_travel_time_mins": round(float(feat_df["min_hub_travel_time_mins"].iloc[0]), 1),
                "isochrone_tier": transit_ctx["isochrone_tier"],
                "hub_travel_times_mins": transit_ctx["hub_travel_times_mins"],
                "integration_transport": transit_ctx["integration_transport"],
                "is_mocked": transit_ctx["is_mocked"],
            },
            "feature_contributions": explanation,
            "lulc_growth_context": lulc_ctx,
            "urbanisation_boost_applied": use_urban_boost,
            "urbanisation_cagr_boost_pct": round(urban_cagr_boost * 100.0, 2),
            "model_integration": {
                "model1_lulc_transport": lulc_ctx.get("integration_transport", "unknown"),
                "model1_is_pilot_exploratory": bool(lulc_ctx.get("is_pilot_exploratory", True)),
                "model3_transit_transport": transit_ctx.get("integration_transport", "unknown"),
            },
            "model_metadata": {
                "version": self.version,
                "algorithm": self.active_model_name,
                "evaluation_metrics": self.metrics,
                **provenance,
            }
        }

    def compare_scenarios(
        self,
        base_property: Dict[str, Any],
        scenarios: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        """
        Evaluates what-if property scenarios against a baseline property.
        Scenarios can modify infrastructure proximity, transit accessibility,
        govt policies/schemes, utilities, amenities, renovations, or size.
        """
        base_result = self.predict(base_property)
        base_price = base_result["estimated_valuation_inr"]
        base_feat_df, _ = self._prepare_property_features(base_property)

        scenario_evaluations = []
        for i, sc in enumerate(scenarios, start=1):
            name = sc.get("scenario_name", f"Scenario {i}")
            modifications = dict(sc.get("modifications", {}))
            modified_prop = dict(base_property)

            if "distance_to_metro_km" in modifications:
                modifications["distance_to_metro_km"] = max(0.0, _parse_finite_float(modifications["distance_to_metro_km"], "distance_to_metro_km"))
                if "tod_metro_zone" not in modifications:
                    modifications["tod_metro_zone"] = int(modifications["distance_to_metro_km"] <= 0.5)
            if "distance_to_highway_km" in modifications:
                modifications["distance_to_highway_km"] = max(0.0, _parse_finite_float(modifications["distance_to_highway_km"], "distance_to_highway_km"))
            if "distance_to_it_hub_km" in modifications:
                modifications["distance_to_it_hub_km"] = max(0.0, _parse_finite_float(modifications["distance_to_it_hub_km"], "distance_to_it_hub_km"))
            if "distance_to_ring_road_km" in modifications:
                modifications["distance_to_ring_road_km"] = max(0.0, _parse_finite_float(modifications["distance_to_ring_road_km"], "distance_to_ring_road_km"))
            if "property_age_years" in modifications:
                modifications["property_age_years"] = max(0, int(modifications["property_age_years"]))

            if any(k in modifications for k in ["distance_to_metro_km", "distance_to_it_hub_km", "commercial_density", "distance_to_highway_km"]):
                dist_m = modifications.get("distance_to_metro_km", float(base_feat_df["distance_to_metro_km"].iloc[0]))
                dist_it = modifications.get("distance_to_it_hub_km", float(base_feat_df["distance_to_it_hub_km"].iloc[0]))
                dist_hwy = modifications.get("distance_to_highway_km", float(base_feat_df["distance_to_highway_km"].iloc[0]))
                comm = modifications.get("commercial_density", float(base_feat_df["commercial_density"].iloc[0]))
                schools = modifications.get("schools_nearby", int(base_feat_df["schools_nearby"].iloc[0]))
                hosp = modifications.get("hospitals_nearby", int(base_feat_df["hospitals_nearby"].iloc[0]))
                modifications["infrastructure_score"] = compute_normalized_infra_score(
                    dist_metro=dist_m,
                    dist_it=dist_it,
                    commercial=comm,
                    schools=schools,
                    hospitals=hosp,
                    dist_highway=dist_hwy
                )

            modified_prop.update(modifications)
            mod_result = self.predict(modified_prop)
            mod_price = mod_result["estimated_valuation_inr"]

            delta_inr = round(mod_price - base_price, 0)
            delta_pct = round((delta_inr / base_price) * 100.0, 2) if base_price > 0 else 0.0

            primary_driver = "Baseline parameters retained"
            if "govt_scheme_benefit" in modifications:
                primary_driver = f"Govt scheme / policy shift ({modifications['govt_scheme_benefit']})"
            elif "water_supply_type" in modifications:
                primary_driver = f"Civic water supply upgrade ({modifications['water_supply_type']})"
            elif "amenities_tier" in modifications:
                primary_driver = f"Society amenities tier upgrade ({modifications['amenities_tier']})"
            elif "rera_registered" in modifications:
                primary_driver = f"MahaRERA compliance status ({'Registered' if _parse_binary_flag(modifications['rera_registered'], 'rera_registered') else 'Unregistered'})"
            elif "distance_to_ring_road_km" in modifications:
                old_rr = round(float(base_feat_df["distance_to_ring_road_km"].iloc[0]), 2)
                new_rr = round(float(modifications["distance_to_ring_road_km"]), 2)
                primary_driver = f"Pune Ring Road proximity change ({old_rr} km -> {new_rr} km)"
            elif "rbi_repo_rate_pct" in modifications:
                primary_driver = f"RBI repo rate shift ({modifications['rbi_repo_rate_pct']}%)"
            elif "ready_reckoner_psf" in modifications:
                primary_driver = f"Govt Ready Reckoner revision (INR {modifications['ready_reckoner_psf']}/sq.ft.)"
            elif "distance_to_metro_km" in modifications:
                old_m = round(float(base_feat_df["distance_to_metro_km"].iloc[0]), 2)
                new_m = modifications["distance_to_metro_km"]
                primary_driver = f"Metro proximity change ({old_m} km -> {new_m} km)"
            elif "tod_metro_zone" in modifications:
                primary_driver = "TOD Metro 500m FSI Zone upgrade"
            elif "property_age_years" in modifications:
                old_age = base_result["property_age_years"]
                new_age = modifications["property_age_years"]
                primary_driver = f"Property renovation / structural age reset ({old_age} yr -> {new_age} yr)"
            elif "commercial_density" in modifications:
                primary_driver = "Commercial hub density expansion"
            elif "area_sqft" in modifications:
                primary_driver = "Built-up area expansion"

            base_5yr = base_result["future_projections"][-1]["estimated_valuation_inr"]
            sc_5yr = mod_result["future_projections"][-1]["estimated_valuation_inr"]

            scenario_evaluations.append({
                "scenario_name": name,
                "modifications_applied": modifications,
                "scenario_valuation_inr": mod_price,
                "scenario_price_per_sqft_inr": mod_result["price_per_sqft_inr"],
                "delta_inr": delta_inr,
                "delta_pct": delta_pct,
                "scenario_future_5yr_inr": sc_5yr,
                "future_5yr_delta_inr": round(sc_5yr - base_5yr, 0),
                "expected_annual_appreciation_pct": mod_result["expected_annual_appreciation_pct"],
                "future_projections": mod_result["future_projections"],
                "primary_driver": primary_driver,
                "infrastructure_score": mod_result["infrastructure_score"]
            })

        provenance = self._provenance_flags()
        return {
            "baseline_property": {
                "locality_name": base_result["locality_name"],
                "property_type": base_result["property_type"],
                "area_sqft": base_result["area_sqft"],
                "baseline_valuation_inr": base_price,
                "baseline_price_per_sqft_inr": base_result["price_per_sqft_inr"],
                "baseline_future_5yr_inr": base_result["future_projections"][-1]["estimated_valuation_inr"],
                "future_projections": base_result["future_projections"],
            },
            "total_scenarios_evaluated": len(scenario_evaluations),
            "scenarios": scenario_evaluations,
            "data_provenance": provenance["data_provenance"],
            "is_synthetic_training_data": provenance["is_synthetic_training_data"]
        }

    def forecast_all_localities(
        self,
        property_type: str = "Apartment",
        area_sqft: float = 1100.0,
        bedrooms: int = 2,
        property_age_years: int = 3,
        horizon_years: int = 5,
        year_observed: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Generates comparable current and future property forecasts across all Pune localities."""
        h = max(1, min(10, int(horizon_years)))
        rows = []
        for loc_name in LOCALITIES:
            res = self.predict({
                "locality_name": loc_name,
                "property_type": property_type,
                "area_sqft": area_sqft,
                "bedrooms": bedrooms,
                "property_age_years": property_age_years,
                "year_observed": year_observed or self.default_prediction_year,
                "forecast_horizon_years": h,
            })
            future_pt = res["future_projections"][-1]
            rows.append({
                "locality_name": loc_name,
                "zone": res["zone"],
                "current_valuation_inr": res["estimated_valuation_inr"],
                "current_psf_inr": res["price_per_sqft_inr"],
                "future_valuation_inr": future_pt["estimated_valuation_inr"],
                "future_psf_inr": future_pt["price_per_sqft_inr"],
                "target_year": future_pt["year"],
                "cumulative_gain_inr": future_pt["cumulative_gain_inr"],
                "cumulative_gain_pct": future_pt["cumulative_gain_pct"],
                "expected_annual_appreciation_pct": res["expected_annual_appreciation_pct"],
                "infrastructure_score": res["infrastructure_score"],
                "transit_accessibility_score": res["accessibility_context"]["transit_accessibility_score"],
                "distance_to_metro_km": res["distance_to_metro_km"],
                "distance_to_it_hub_km": res["distance_to_it_hub_km"],
                "distance_to_ring_road_km": res["distance_to_ring_road_km"],
                "tod_metro_zone": res["tod_metro_zone"],
                "ready_reckoner_psf_inr": res["ready_reckoner_psf_inr"],
                "govt_scheme_benefit": res["govt_scheme_benefit"],
                "water_supply_type": res["water_supply_type"],
                "dominant_lulc_2020": res["lulc_growth_context"].get("dominant_lulc_2020"),
                "dominant_lulc_2030": res["lulc_growth_context"].get("dominant_lulc_2030"),
                "urban_growth_prob_2020": res["lulc_growth_context"].get("urban_growth_prob_2020"),
                "urban_growth_prob_2025": res["lulc_growth_context"].get("urban_growth_prob_2025"),
                "urban_growth_prob_2030": res["lulc_growth_context"].get("urban_growth_prob_2030"),
                "urban_expansion_delta_1990_2020": res["lulc_growth_context"].get("urban_expansion_delta_1990_2020"),
                "projected_expansion_delta_2020_2030": res["lulc_growth_context"].get("projected_expansion_delta_2020_2030"),
                "mean_ndvi_2020": res["lulc_growth_context"].get("mean_ndvi_2020"),
            })
        rows.sort(key=lambda r: r["cumulative_gain_pct"], reverse=True)
        return rows
