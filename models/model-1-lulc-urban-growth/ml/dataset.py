"""Dataset loader with fail-closed readiness enforcement and strict T1/Gold isolation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pandas as pd

from labeling_app.readiness import assert_training_allowed
from labeling_app.schema import DEFINITE_CLASSES, EPOCHS, validate_epoch_annotation
from labeling_app.storage import AnnotationStore

BASE_MODEL_DIR = Path(__file__).resolve().parent.parent
LABELING_DATA_DIR = BASE_MODEL_DIR / "labeling_app" / "data"
LABELING_STORAGE_DIR = BASE_MODEL_DIR / "labeling_app" / "storage"
LABELING_EXPORTS_DIR = BASE_MODEL_DIR / "labeling_app" / "exports"

CLASSES: Tuple[str, ...] = tuple(DEFINITE_CLASSES)  # ("built_up", "agriculture", "natural_vegetation", "water", "bare_sparse")


def load_all_manifest_points(data_dir: Path = LABELING_DATA_DIR) -> pd.DataFrame:
    """Load combined T1 (699) + Gold (641) geographic point manifest without labels."""
    rows: List[Dict[str, Any]] = []
    for ds in ("t1", "gold"):
        manifest_path = Path(data_dir) / f"{ds}_manifest.json"
        items = json.loads(manifest_path.read_text(encoding="utf-8"))
        for item in items:
            rows.append(
                {
                    "anon_id": item["anon_id"],
                    "dataset": ds,
                    "lat": float(item["lat"]),
                    "lon": float(item["lon"]),
                }
            )
    return pd.DataFrame(rows)


def _extract_label_rows(
    dataset: str,
    annotations: Dict[str, Any],
) -> Tuple[pd.DataFrame, Dict[str, int]]:
    rows: List[Dict[str, Any]] = []
    stats = {
        "samples_in_store": len(annotations),
        "valid_definite_epochs": 0,
        "skipped_unavailable": 0,
        "skipped_abstain": 0,
        "skipped_invalid": 0,
    }
    for aid, rec in sorted(annotations.items()):
        epochs_map = rec.get("epochs", {})
        for ep in EPOCHS:
            ep_ann = epochs_map.get(str(ep))
            if not ep_ann:
                continue
            status = ep_ann.get("status", "")
            if status == "unavailable":
                stats["skipped_unavailable"] += 1
                continue
            if status != "done":
                continue
            ok, _, _ = validate_epoch_annotation(ep, ep_ann)
            if not ok:
                stats["skipped_invalid"] += 1
                continue
            dom_class = ep_ann.get("dominant_class", "")
            if dom_class not in DEFINITE_CLASSES:
                stats["skipped_abstain"] += 1
                continue
            stats["valid_definite_epochs"] += 1
            rows.append(
                {
                    "anon_id": aid,
                    "dataset": dataset,
                    "epoch": int(ep),
                    "label": dom_class,
                    "confidence_1to3": int(ep_ann.get("confidence_1to3", 2)),
                    "dominant_share_3bins": str(ep_ann.get("dominant_share_3bins", ">=75")),
                    "imagery_source": str(ep_ann.get("imagery_source", "")),
                }
            )
    return pd.DataFrame(rows), stats


def load_pilot_labels(
    pilot: bool = False,
    storage_dir: Path = LABELING_STORAGE_DIR,
    exports_dir: Path = LABELING_EXPORTS_DIR,
) -> Dict[str, Any]:
    """Load T1 train labels and strictly separated Gold holdout labels.

    When pilot=False, delegates directly to labeling_app.readiness.assert_training_allowed()
    and raises PermissionError unless full-scale confirmatory readiness gates pass.
    """
    if not pilot:
        assert_training_allowed(storage_dir=storage_dir, exports_dir=exports_dir)

    store = AnnotationStore(str(storage_dir), backend="json")
    t1_raw = store.load_annotations("t1")
    gold_raw = store.load_annotations("gold")

    t1_df, t1_stats = _extract_label_rows("t1", t1_raw)
    gold_df, gold_stats = _extract_label_rows("gold", gold_raw)

    t1_ids = set(t1_df["anon_id"].unique()) if not t1_df.empty else set()
    gold_ids = set(gold_df["anon_id"].unique()) if not gold_df.empty else set()
    overlap = t1_ids.intersection(gold_ids)
    assert not overlap, f"LEAKAGE DETECTED: T1 and Gold share sample IDs {sorted(overlap)}"

    return {
        "t1_labels": t1_df,
        "gold_labels": gold_df,
        "t1_stats": t1_stats,
        "gold_stats": gold_stats,
        "t1_sample_ids": sorted(t1_ids),
        "gold_sample_ids": sorted(gold_ids),
    }
