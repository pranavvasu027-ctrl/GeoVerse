"""Automated unit and leakage-guard tests for Model 1 ML pipeline."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

MODEL1_ROOT = Path(__file__).resolve().parent.parent
if str(MODEL1_ROOT) not in sys.path:
    sys.path.insert(0, str(MODEL1_ROOT))

from labeling_app.schema import EPOCHS  # noqa: E402
from ml.dataset import load_pilot_labels  # noqa: E402
from ml.features import FORBIDDEN_FEATURE_COLS, build_feature_table  # noqa: E402
from ml.train_pilot import run_pilot_training  # noqa: E402


CLASS_PROTOTYPES = {
    # (blue, green, red, nir, swir1, swir2, lst_post, lst_dry, ndvi_drop_in_dry, elev, slope)
    "water": (0.04, 0.06, 0.04, 0.02, 0.015, 0.01, 24.0, 29.0, 0.0, 540.0, 0.2),
    "agriculture": (0.04, 0.07, 0.05, 0.34, 0.16, 0.09, 27.0, 38.0, 0.15, 560.0, 1.2),
    "natural_vegetation": (0.03, 0.05, 0.035, 0.32, 0.13, 0.06, 25.0, 31.0, 0.02, 760.0, 14.0),
    "built_up": (0.09, 0.11, 0.14, 0.20, 0.28, 0.25, 34.0, 42.0, 0.0, 575.0, 1.8),
    "bare_sparse": (0.11, 0.15, 0.19, 0.24, 0.31, 0.29, 36.0, 45.0, 0.01, 630.0, 6.0),
}


def _make_epoch_record(cls_name: str, epoch: int, status: str = "done") -> dict:
    if status == "unavailable":
        return {"status": "unavailable", "imagery_source": "GEP_historical", "notes": "Cloudy"}
    return {
        "status": "done",
        "dominant_class": cls_name,
        "dominant_share_3bins": ">=75",
        "second_class": "none",
        "confidence_1to3": 3 if epoch == 2020 else 2,
        "imagery_source": "other_vhr" if epoch == 2020 else "Landsat_context",
        "imagery_date": f"{epoch}-12-01",
        "notes": "",
    }


def _make_raw_row(anon_id: str, dataset: str, epoch: int, cls_name: str, rng: np.random.Generator) -> dict:
    b, g, r, n, s1, s2, lst_p, lst_d, crop_drop, elev, slp = CLASS_PROTOTYPES[cls_name]
    noise = rng.normal(0.0, 0.005, size=6)
    n_dry = max(0.01, n - crop_drop)
    r_dry = r + (0.04 if crop_drop > 0.05 else 0.0)
    return {
        "anon_id": anon_id,
        "dataset": dataset,
        "lat": 18.5 + float(rng.uniform(-0.2, 0.2)),
        "lon": 73.9 + float(rng.uniform(-0.2, 0.2)),
        "epoch": epoch,
        "post_valid": 1,
        "post_clear_frac_5x5": 1.0,
        "post_blue_c": max(0.005, b + noise[0]),
        "post_blue_m3": b,
        "post_blue_s3": 0.005,
        "post_blue_m5": b,
        "post_blue_s5": 0.006,
        "post_green_c": max(0.005, g + noise[1]),
        "post_green_m3": g,
        "post_green_s3": 0.005,
        "post_green_m5": g,
        "post_green_s5": 0.006,
        "post_red_c": max(0.005, r + noise[2]),
        "post_red_m3": r,
        "post_red_s3": 0.006,
        "post_red_m5": r,
        "post_red_s5": 0.007,
        "post_nir_c": max(0.005, n + noise[3]),
        "post_nir_m3": n,
        "post_nir_s3": 0.008,
        "post_nir_m5": n,
        "post_nir_s5": 0.009,
        "post_swir1_c": max(0.005, s1 + noise[4]),
        "post_swir1_m3": s1,
        "post_swir1_s3": 0.007,
        "post_swir1_m5": s1,
        "post_swir1_s5": 0.008,
        "post_swir2_c": max(0.005, s2 + noise[5]),
        "post_swir2_m3": s2,
        "post_swir2_s3": 0.006,
        "post_swir2_m5": s2,
        "post_swir2_s5": 0.007,
        "post_lst_c": lst_p,
        "post_lst_m5": lst_p,
        "dry_valid": 1,
        "dry_clear_frac_5x5": 1.0,
        "dry_blue_c": b,
        "dry_blue_m3": b,
        "dry_blue_s3": 0.004,
        "dry_blue_m5": b,
        "dry_blue_s5": 0.005,
        "dry_green_c": g,
        "dry_green_m3": g,
        "dry_green_s3": 0.004,
        "dry_green_m5": g,
        "dry_green_s5": 0.005,
        "dry_red_c": r_dry,
        "dry_red_m3": r_dry,
        "dry_red_s3": 0.005,
        "dry_red_m5": r_dry,
        "dry_red_s5": 0.006,
        "dry_nir_c": n_dry,
        "dry_nir_m3": n_dry,
        "dry_nir_s3": 0.007,
        "dry_nir_m5": n_dry,
        "dry_nir_s5": 0.008,
        "dry_swir1_c": s1 + 0.02,
        "dry_swir1_m3": s1 + 0.02,
        "dry_swir1_s3": 0.006,
        "dry_swir1_m5": s1 + 0.02,
        "dry_swir1_s5": 0.007,
        "dry_swir2_c": s2 + 0.01,
        "dry_swir2_m3": s2 + 0.01,
        "dry_swir2_s3": 0.005,
        "dry_swir2_m5": s2 + 0.01,
        "dry_swir2_s5": 0.006,
        "dry_lst_c": lst_d,
        "dry_lst_m5": lst_d,
        "elevation_m": elev + float(rng.normal(0.0, 5.0)),
        "slope_deg": max(0.0, slp + float(rng.normal(0.0, 0.3))),
        "aspect_sin": 0.0,
        "aspect_cos": 1.0,
        "tpi_5x5": 0.0,
        "dem_std_5x5": 1.0,
        "dem_range_5x5": 3.0,
    }


def test_fail_closed_guard_blocks_non_pilot_training():
    with pytest.raises(PermissionError, match="FAIL-CLOSED"):
        load_pilot_labels(pilot=False)
    with pytest.raises(PermissionError, match="FAIL-CLOSED"):
        run_pilot_training(pilot=False)


def test_build_feature_table_physics_and_zero_leakage():
    rng = np.random.default_rng(7)
    rows = [
        _make_raw_row("T2-0001", "t1", ep, "water", rng) for ep in EPOCHS
    ] + [
        _make_raw_row("T2-0002", "t1", ep, "built_up", rng) for ep in EPOCHS
    ]
    raw_df = pd.DataFrame(rows)
    feat_df, cols = build_feature_table(raw_df, include_future_context=False)

    assert not FORBIDDEN_FEATURE_COLS.intersection(set(cols))
    water_row = feat_df[(feat_df["anon_id"] == "T2-0001") & (feat_df["epoch"] == 2020)].iloc[0]
    urban_row = feat_df[(feat_df["anon_id"] == "T2-0002") & (feat_df["epoch"] == 2020)].iloc[0]
    assert water_row["post_mndwi_c"] > 0.3
    assert urban_row["post_ndbi_c"] > 0.1
    row_1990 = feat_df[(feat_df["anon_id"] == "T2-0001") & (feat_df["epoch"] == 1990)].iloc[0]
    assert row_1990["has_prev_epoch"] == 0.0


def test_pilot_training_gold_isolation_and_incremental_retrain(tmp_path):
    rng = np.random.default_rng(42)
    data_dir = tmp_path / "data"
    storage_dir = tmp_path / "storage"
    exports_dir = tmp_path / "exports"
    artifacts_dir = tmp_path / "artifacts"
    data_dir.mkdir()
    storage_dir.mkdir()
    exports_dir.mkdir()
    artifacts_dir.mkdir()

    classes = list(CLASS_PROTOTYPES.keys())
    t1_manifest = []
    gold_manifest = []
    t1_annotations = {}
    gold_annotations = {}
    raw_rows = []

    # Create 25 T1 samples (20 labeled initially, 5 unlabeled for Active Learning) + 15 Gold samples
    for i in range(25):
        aid = f"T2-{i+1:04d}"
        cls_name = classes[i % len(classes)]
        t1_manifest.append({"anon_id": aid, "lat": 18.5 + i * 0.01, "lon": 73.9, "polygon": []})
        if i < 20:
            t1_annotations[aid] = {"epochs": {str(ep): _make_epoch_record(cls_name, ep) for ep in EPOCHS}}
        for ep in EPOCHS:
            raw_rows.append(_make_raw_row(aid, "t1", ep, cls_name, rng))

    for i in range(15):
        aid = f"P4-{i+1:04d}"
        cls_name = classes[i % len(classes)]
        gold_manifest.append({"anon_id": aid, "lat": 18.2 + i * 0.01, "lon": 74.2, "polygon": []})
        gold_annotations[aid] = {"epochs": {str(ep): _make_epoch_record(cls_name, ep) for ep in EPOCHS}}
        for ep in EPOCHS:
            raw_rows.append(_make_raw_row(aid, "gold", ep, cls_name, rng))

    (data_dir / "t1_manifest.json").write_text(json.dumps(t1_manifest), encoding="utf-8")
    (data_dir / "gold_manifest.json").write_text(json.dumps(gold_manifest), encoding="utf-8")
    (storage_dir / "t1_annotations.json").write_text(json.dumps(t1_annotations), encoding="utf-8")
    (storage_dir / "gold_annotations.json").write_text(json.dumps(gold_annotations), encoding="utf-8")
    pd.DataFrame(raw_rows).to_csv(artifacts_dir / "pune_manifest_raw_features.csv", index=False)

    rep1 = run_pilot_training(
        pilot=True,
        skip_extract=True,
        include_future_ablation=False,
        n_estimators=50,
        storage_dir=storage_dir,
        data_dir=data_dir,
        exports_dir=exports_dir,
        artifacts_dir=artifacts_dir,
    )
    assert rep1["dataset_summary"]["t1_samples"] == 20
    assert rep1["dataset_summary"]["gold_samples"] == 15
    best = rep1["selected_model_by_t1_cv"]
    assert rep1["gold_blind_evaluation"][best]["accuracy"] >= 0.90
    al_df = pd.read_csv(artifacts_dir / "active_learning_t1_queue.csv")
    assert len(al_df) == 5

    # Simulate labeling 3 more T1 points and retraining cleanly
    for i in range(20, 23):
        aid = f"T2-{i+1:04d}"
        cls_name = classes[i % len(classes)]
        t1_annotations[aid] = {"epochs": {str(ep): _make_epoch_record(cls_name, ep) for ep in EPOCHS}}
    (storage_dir / "t1_annotations.json").write_text(json.dumps(t1_annotations), encoding="utf-8")

    rep2 = run_pilot_training(
        pilot=True,
        skip_extract=True,
        include_future_ablation=False,
        n_estimators=50,
        storage_dir=storage_dir,
        data_dir=data_dir,
        exports_dir=exports_dir,
        artifacts_dir=artifacts_dir,
    )
    assert rep2["dataset_summary"]["t1_samples"] == 23
    al_df2 = pd.read_csv(artifacts_dir / "active_learning_t1_queue.csv")
    assert len(al_df2) == 2
