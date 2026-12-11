"""Leakage-free multi-seasonal spectral, texture, terrain, and temporal feature engineering."""

from __future__ import annotations

from typing import List, Set, Tuple
import numpy as np
import pandas as pd

EPS = 1e-6

FORBIDDEN_FEATURE_COLS: Set[str] = {
    "anon_id",
    "dataset",
    "lat",
    "lon",
    "dominant_class",
    "label",
    "status",
    "confidence_1to3",
    "dominant_share_3bins",
    "second_class",
    "imagery_source",
    "imagery_date",
    "notes",
    "split",
    "post_scene_id",
    "post_scene_date",
    "dry_scene_id",
    "dry_scene_date",
}


def _safe_ratio(num: pd.Series, den: pd.Series) -> pd.Series:
    return num / np.where(np.abs(den) < EPS, np.where(den >= 0, EPS, -EPS), den)


def _compute_indices_for_scale(df: pd.DataFrame, season: str, scale: str) -> pd.DataFrame:
    b = df[f"{season}_blue_{scale}"]
    g = df[f"{season}_green_{scale}"]
    r = df[f"{season}_red_{scale}"]
    n = df[f"{season}_nir_{scale}"]
    s1 = df[f"{season}_swir1_{scale}"]
    s2 = df[f"{season}_swir2_{scale}"]

    ndvi = _safe_ratio(n - r, n + r)
    ndwi = _safe_ratio(g - n, g + n)
    mndwi = _safe_ratio(g - s1, g + s1)
    ndbi = _safe_ratio(s1 - n, s1 + n)
    bu = ndbi - ndvi
    bsi = _safe_ratio((s1 + r) - (n + b), (s1 + r) + (n + b))
    savi = 1.5 * _safe_ratio(n - r, n + r + 0.5)
    ndmi = _safe_ratio(n - s1, n + s1)
    nbr = _safe_ratio(n - s2, n + s2)
    ui = _safe_ratio(s2 - n, s2 + n)
    albedo = (b + g + r + n + s1 + s2) / 6.0
    bright_vis = (b + g + r) / 3.0

    prefix = f"{season}_"
    suf = f"_{scale}"
    out = pd.DataFrame(
        {
            f"{prefix}ndvi{suf}": ndvi,
            f"{prefix}ndwi{suf}": ndwi,
            f"{prefix}mndwi{suf}": mndwi,
            f"{prefix}ndbi{suf}": ndbi,
            f"{prefix}bu{suf}": bu,
            f"{prefix}bsi{suf}": bsi,
            f"{prefix}savi{suf}": savi,
            f"{prefix}ndmi{suf}": ndmi,
            f"{prefix}nbr{suf}": nbr,
            f"{prefix}ui{suf}": ui,
            f"{prefix}albedo{suf}": albedo,
            f"{prefix}bright_vis{suf}": bright_vis,
        },
        index=df.index,
    )
    if scale == "c":
        out[f"{prefix}nir_red_ratio"] = _safe_ratio(n, r + 0.01)
        out[f"{prefix}swir1_nir_ratio"] = _safe_ratio(s1, n + 0.01)
        out[f"{prefix}swir2_swir1_ratio"] = _safe_ratio(s2, s1 + 0.01)
    return out


def build_feature_table(
    raw_df: pd.DataFrame,
    include_future_context: bool = False,
) -> Tuple[pd.DataFrame, List[str]]:
    """Compute full Model 1 feature DataFrame and strict list of predictor column names."""
    df = raw_df.copy()
    df = df.sort_values(["anon_id", "epoch"]).reset_index(drop=True)

    feature_blocks: List[pd.DataFrame] = []
    numeric_cols: List[str] = []

    # 1. Keep raw continuous reflectance, texture, thermal, DEM & validity indicators
    raw_keep = []
    for season in ("post", "dry"):
        raw_keep.append(f"{season}_valid")
        raw_keep.append(f"{season}_clear_frac_5x5")
        for band in ("blue", "green", "red", "nir", "swir1", "swir2"):
            for stat in ("c", "m3", "s3", "m5", "s5"):
                raw_keep.append(f"{season}_{band}_{stat}")
        raw_keep.extend([f"{season}_lst_c", f"{season}_lst_m5"])
    raw_keep.extend([
        "elevation_m", "slope_deg", "aspect_sin", "aspect_cos",
        "tpi_5x5", "dem_std_5x5", "dem_range_5x5",
    ])
    for col in raw_keep:
        if col in df.columns:
            numeric_cols.append(col)

    # 2. Spectral indices at 30m center, 3x3 (90m), and 5x5 (150m)
    for season in ("post", "dry"):
        for scale in ("c", "m3", "m5"):
            idx_df = _compute_indices_for_scale(df, season, scale)
            feature_blocks.append(idx_df)
            numeric_cols.extend(list(idx_df.columns))

    df = pd.concat([df] + feature_blocks, axis=1)

    # 3. Center vs Neighborhood contrast & local edge texture magnitude
    extra_cols = {}
    for season in ("post", "dry"):
        extra_cols[f"{season}_ndvi_c_minus_m3"] = df[f"{season}_ndvi_c"] - df[f"{season}_ndvi_m3"]
        extra_cols[f"{season}_ndbi_c_minus_m3"] = df[f"{season}_ndbi_c"] - df[f"{season}_ndbi_m3"]
        extra_cols[f"{season}_ndvi_c_minus_m5"] = df[f"{season}_ndvi_c"] - df[f"{season}_ndvi_m5"]
        extra_cols[f"{season}_albedo_c_minus_m5"] = df[f"{season}_albedo_c"] - df[f"{season}_albedo_m5"]
        extra_cols[f"{season}_tex_mag_3"] = np.sqrt(
            df[f"{season}_red_s3"] ** 2 + df[f"{season}_nir_s3"] ** 2 + df[f"{season}_swir1_s3"] ** 2
        )

    # 4. Cross-season phenological differences (post-monsoon minus dry pre-monsoon)
    for idx_name in ("ndvi", "savi", "ndmi", "mndwi", "ndbi", "bu", "bsi", "albedo", "nir", "red", "swir1"):
        for scale in ("c", "m3"):
            c_post = f"post_{idx_name}_{scale}"
            c_dry = f"dry_{idx_name}_{scale}"
            extra_cols[f"d_seas_{idx_name}_{scale}"] = df[c_post] - df[c_dry]
    extra_cols["d_seas_lst_c"] = df["post_lst_c"] - df["dry_lst_c"]

    # Annual summary envelopes
    for idx_name in ("ndvi", "mndwi", "ndbi", "bsi", "bu", "albedo"):
        p_c = df[f"post_{idx_name}_c"]
        d_c = df[f"dry_{idx_name}_c"]
        extra_cols[f"{idx_name}_max_c"] = np.fmax(p_c, d_c)
        extra_cols[f"{idx_name}_min_c"] = np.fmin(p_c, d_c)
        extra_cols[f"{idx_name}_mean_c"] = np.nanmean(np.vstack([p_c, d_c]), axis=0)
    extra_cols["lst_mean_c"] = np.nanmean(np.vstack([df["post_lst_c"], df["dry_lst_c"]]), axis=0)

    extra_cols["epoch_num"] = (df["epoch"].astype(np.float64) - 1990.0) / 10.0
    extra_cols["is_oli"] = (df["epoch"].astype(int) == 2020).astype(np.float64)
    extra_cols["elev_x_ndvi"] = df["elevation_m"] * extra_cols["ndvi_mean_c"] / 1000.0

    df = pd.concat([df, pd.DataFrame(extra_cols, index=df.index)], axis=1)
    numeric_cols.extend(list(extra_cols.keys()))

    # 5. Strictly causal temporal trajectory features per anon_id (1990 -> 2000 -> 2010 -> 2020)
    temp_cols = {}
    grp = df.groupby("anon_id", sort=False)
    for col in ("ndvi_mean_c", "ndbi_mean_c", "mndwi_max_c", "bsi_mean_c", "bu_mean_c", "albedo_mean_c", "lst_mean_c"):
        prev_val = grp[col].shift(1)
        first_val = grp[col].transform("first")
        temp_cols[f"d_prev_{col}"] = (df[col] - prev_val).fillna(0.0)
        temp_cols[f"d_1990_{col}"] = (df[col] - first_val).fillna(0.0)
        temp_cols[f"cummean_{col}"] = grp[col].expanding().mean().reset_index(level=0, drop=True)
    temp_cols["has_prev_epoch"] = grp["epoch"].shift(1).notna().astype(np.float64)

    if include_future_context:
        for col in ("ndvi_mean_c", "ndbi_mean_c", "mndwi_max_c", "bsi_mean_c", "bu_mean_c", "albedo_mean_c"):
            next_val = grp[col].shift(-1)
            temp_cols[f"d_next_{col}"] = (next_val - df[col]).fillna(0.0)
            temp_cols[f"all4_mean_{col}"] = grp[col].transform("mean")
            temp_cols[f"all4_std_{col}"] = grp[col].transform("std").fillna(0.0)

    df = pd.concat([df, pd.DataFrame(temp_cols, index=df.index)], axis=1)
    numeric_cols.extend(list(temp_cols.keys()))

    # Deduplicate while preserving deterministic order & enforce zero forbidden columns
    ordered_cols: List[str] = []
    seen: Set[str] = set()
    for c in numeric_cols:
        if c not in seen:
            assert c not in FORBIDDEN_FEATURE_COLS, f"Forbidden leakage column in features: {c}"
            seen.add(c)
            ordered_cols.append(c)

    # Replace infinities cleanly with NaN for downstream pipeline imputation
    df[ordered_cols] = df[ordered_cols].replace([np.inf, -np.inf], np.nan)
    return df, ordered_cols
