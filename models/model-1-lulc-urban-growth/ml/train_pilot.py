"""Model 1 Pilot Training, Blind Gold Evaluation & Active Learning Pipeline.

Strict Scientific Safeguards:
1. Refuses execution without --pilot until all full-scale readiness gates pass.
2. Enforces zero sample overlap between T1 training and Gold evaluation holdout.
3. Selects models/hyperparameters solely via Spatial-Group CV (GroupKFold by anon_id) on T1.
4. Evaluates once blindly on Gold across classes, epochs (1990-2020), and confidence strata.
5. Ranks remaining unlabeled T1 locations by ensemble uncertainty + minority-class gain.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import joblib
import numpy as np
import pandas as pd
from sklearn.base import clone
from sklearn.ensemble import ExtraTreesClassifier, HistGradientBoostingClassifier, RandomForestClassifier
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    accuracy_score,
    balanced_accuracy_score,
    classification_report,
    cohen_kappa_score,
    confusion_matrix,
    f1_score,
    log_loss,
)
from sklearn.model_selection import StratifiedGroupKFold
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import LabelEncoder, StandardScaler
from sklearn.utils.class_weight import compute_sample_weight

try:
    from xgboost import XGBClassifier
    HAS_XGBOOST = True
except ImportError:
    XGBClassifier = None
    HAS_XGBOOST = False

from labeling_app.qc import detect_trajectory_anomalies
from labeling_app.schema import EPOCHS
from labeling_app.storage import AnnotationStore
from ml.dataset import (
    BASE_MODEL_DIR,
    CLASSES,
    LABELING_DATA_DIR,
    LABELING_EXPORTS_DIR,
    LABELING_STORAGE_DIR,
    load_all_manifest_points,
    load_pilot_labels,
)
from ml.features import build_feature_table

DEFAULT_ARTIFACTS_DIR = Path(__file__).resolve().parent / "artifacts"


def _build_candidate_models(
    random_state: int = 42,
    balanced: bool = True,
    n_estimators: int = 400,
) -> Dict[str, Any]:
    cw = "balanced" if balanced else None
    cw_rf = "balanced_subsample" if balanced else None
    models: Dict[str, Any] = {
        "LogisticRegression": Pipeline([
            ("imputer", SimpleImputer(strategy="median")),
            ("scaler", StandardScaler()),
            ("clf", LogisticRegression(max_iter=2000, C=0.5, class_weight=cw, random_state=random_state)),
        ]),
        "RandomForest": Pipeline([
            ("imputer", SimpleImputer(strategy="median")),
            ("clf", RandomForestClassifier(
                n_estimators=n_estimators,
                min_samples_leaf=2,
                max_features="sqrt",
                class_weight=cw_rf,
                n_jobs=1,
                random_state=random_state,
            )),
        ]),
        "ExtraTrees": Pipeline([
            ("imputer", SimpleImputer(strategy="median")),
            ("clf", ExtraTreesClassifier(
                n_estimators=n_estimators,
                min_samples_leaf=2,
                max_features="sqrt",
                class_weight=cw_rf,
                n_jobs=1,
                random_state=random_state,
            )),
        ]),
        "HistGradientBoosting": HistGradientBoostingClassifier(
            max_iter=min(n_estimators, 250),
            max_depth=5,
            learning_rate=0.05,
            min_samples_leaf=12,
            l2_regularization=2.0,
            class_weight=cw,
            random_state=random_state,
        ),
    }
    if HAS_XGBOOST and XGBClassifier is not None:
        models["XGBoost"] = XGBClassifier(
            n_estimators=min(n_estimators, 300),
            max_depth=4,
            learning_rate=0.05,
            subsample=0.8,
            colsample_bytree=0.7,
            reg_lambda=2.5,
            min_child_weight=3,
            tree_method="hist",
            objective="multi:softprob",
            eval_metric="mlogloss",
            n_jobs=4,
            random_state=random_state,
        )
    return models


def _fit_model(model: Any, X: np.ndarray, y: np.ndarray, use_sample_weight: bool, is_xgb: bool) -> Any:
    est = clone(model)
    if use_sample_weight and is_xgb:
        sw = compute_sample_weight("balanced", y)
        est.fit(X, y, sample_weight=sw)
    else:
        est.fit(X, y)
    return est


def _group_cv_oof_probs(
    model_name: str,
    model: Any,
    X: np.ndarray,
    y: np.ndarray,
    groups: np.ndarray,
    n_classes: int,
    n_splits: int = 5,
    use_sample_weight: bool = True,
) -> np.ndarray:
    k_splits = min(n_splits, len(np.unique(groups)))
    sgkf = StratifiedGroupKFold(n_splits=k_splits)
    oof_probs = np.zeros((len(y), n_classes), dtype=np.float64)
    is_xgb = model_name == "XGBoost"
    for tr_idx, va_idx in sgkf.split(X, y, groups):
        est = _fit_model(model, X[tr_idx], y[tr_idx], use_sample_weight=use_sample_weight, is_xgb=is_xgb)
        probs_va = est.predict_proba(X[va_idx])
        clf_classes = getattr(est, "classes_", np.arange(probs_va.shape[1]))
        oof_probs[np.ix_(va_idx, clf_classes)] = probs_va
    return oof_probs


def _compute_metrics(y_true: np.ndarray, probs: np.ndarray, label_names: List[str]) -> Dict[str, Any]:
    probs = np.asarray(probs, dtype=np.float64)
    row_sums = probs.sum(axis=1, keepdims=True)
    probs = np.where(row_sums > 0, probs / np.clip(row_sums, 1e-12, None), 1.0 / probs.shape[1])
    y_pred = np.argmax(probs, axis=1)
    labels_idx = list(range(len(label_names)))
    rep = classification_report(
        y_true, y_pred, labels=labels_idx, target_names=label_names, output_dict=True, zero_division=0
    )
    cm = confusion_matrix(y_true, y_pred, labels=labels_idx)
    return {
        "accuracy": round(float(accuracy_score(y_true, y_pred)), 4),
        "balanced_accuracy": round(float(balanced_accuracy_score(y_true, y_pred)), 4),
        "macro_f1": round(float(f1_score(y_true, y_pred, average="macro", zero_division=0)), 4),
        "weighted_f1": round(float(f1_score(y_true, y_pred, average="weighted", zero_division=0)), 4),
        "cohens_kappa": round(float(cohen_kappa_score(y_true, y_pred)), 4),
        "log_loss": round(float(log_loss(y_true, probs, labels=labels_idx)), 4),
        "per_class": {
            cls_name: {
                "precision": round(float(rep[cls_name]["precision"]), 4),
                "recall": round(float(rep[cls_name]["recall"]), 4),
                "f1": round(float(rep[cls_name]["f1-score"]), 4),
                "support": int(rep[cls_name]["support"]),
            }
            for cls_name in label_names
        },
        "confusion_matrix": {
            "labels": label_names,
            "matrix": cm.tolist(),
        },
    }


def _compute_trajectory_anomaly_rate(df_rows: pd.DataFrame, pred_labels: Sequence[str]) -> Dict[str, Any]:
    tmp = df_rows[["anon_id", "epoch"]].copy()
    tmp["pred"] = list(pred_labels)
    total_pts = 0
    anom_pts = 0
    for _, grp in tmp.groupby("anon_id"):
        if len(grp) < 2:
            continue
        total_pts += 1
        ep_dict = {
            str(int(r["epoch"])): {"status": "done", "dominant_class": r["pred"]}
            for _, r in grp.iterrows()
        }
        if detect_trajectory_anomalies(ep_dict):
            anom_pts += 1
    return {
        "evaluated_points": total_pts,
        "anomalous_trajectory_points": anom_pts,
        "anomaly_rate": round(anom_pts / max(total_pts, 1), 4),
    }


def _rank_active_learning_t1(
    feat_df: pd.DataFrame,
    feature_cols: List[str],
    ensemble_models: List[Tuple[str, Any]],
    le: LabelEncoder,
    labeled_t1_ids: set,
    t1_train_counts: Dict[str, int],
    priority_csv_path: Path,
    artifacts_dir: Path,
) -> pd.DataFrame:
    """Rank remaining unlabeled T1 points by uncertainty, model disagreement & rare-class gain."""
    unlab = feat_df[(feat_df["dataset"] == "t1") & (~feat_df["anon_id"].isin(labeled_t1_ids))].copy()
    if unlab.empty:
        return pd.DataFrame()

    X_u = unlab[feature_cols].to_numpy(dtype=np.float64)
    model_probs = [est.predict_proba(X_u) for _, est in ensemble_models]
    avg_probs = np.mean(model_probs, axis=0)
    top_preds = [np.argmax(mp, axis=1) for mp in model_probs]
    ens_pred_idx = np.argmax(avg_probs, axis=1)
    ens_pred_cls = le.inverse_transform(ens_pred_idx)

    # Multi-class normalized Shannon entropy & margin uncertainty
    p_clip = np.clip(avg_probs, 1e-9, 1.0)
    entropy = -np.sum(p_clip * np.log(p_clip), axis=1) / np.log(avg_probs.shape[1])
    sorted_p = np.sort(avg_probs, axis=1)
    margin_unc = 1.0 - (sorted_p[:, -1] - sorted_p[:, -2])

    # Pairwise ensemble disagreement across constituent learners
    disagree = np.zeros(len(unlab), dtype=np.float64)
    n_m = len(top_preds)
    for idx_i in range(n_m):
        for idx_j in range(idx_i + 1, n_m):
            disagree += (top_preds[idx_i] != top_preds[idx_j]).astype(np.float64)
    disagree /= max(n_m * (n_m - 1) / 2.0, 1.0)

    # Rare-class acquisition boost proportional to inverse frequency in current T1 labels
    max_cnt = max(t1_train_counts.values()) if t1_train_counts else 1
    inv_rarity = np.array([
        np.sqrt(max_cnt / max(t1_train_counts.get(c, 1), 1)) for c in le.classes_
    ])
    inv_rarity = inv_rarity / inv_rarity.max()
    rarity_score = avg_probs @ inv_rarity

    unlab["pred_class"] = ens_pred_cls
    unlab["entropy_unc"] = entropy
    unlab["margin_unc"] = margin_unc
    unlab["model_disagreement"] = disagree
    unlab["rarity_gain"] = rarity_score
    unlab["top_prob"] = sorted_p[:, -1]

    # Aggregate to point-level active learning priority (matches 4-epoch labeling unit!)
    agg = (
        unlab.groupby("anon_id", as_index=False)
        .agg(
            mean_entropy=("entropy_unc", "mean"),
            mean_margin_unc=("margin_unc", "mean"),
            mean_disagreement=("model_disagreement", "mean"),
            mean_rarity_gain=("rarity_gain", "mean"),
            min_epoch_conf=("top_prob", "min"),
            pred_2020=("pred_class", lambda s: list(s)[-1]),
            pred_1990=("pred_class", lambda s: list(s)[0]),
            predicted_transitions=("pred_class", lambda s: len(set(s)) - 1),
        )
    )
    agg["al_acquisition_score"] = (
        0.40 * agg["mean_margin_unc"]
        + 0.25 * agg["mean_entropy"]
        + 0.20 * agg["mean_disagreement"]
        + 0.15 * agg["mean_rarity_gain"]
    ).round(4)

    if priority_csv_path.exists():
        prio_df = pd.read_csv(priority_csv_path)
        keep_cols = [c for c in ("anon_id", "batch_100", "rank", "is_double_interpretation", "zone", "lat", "lon", "tier") if c in prio_df.columns]
        agg = agg.merge(prio_df[keep_cols], on="anon_id", how="left")
        # Slight tie-break boost for double-interpretation QC points
        agg["al_acquisition_score"] = np.where(
            agg.get("is_double_interpretation", False) == True,
            agg["al_acquisition_score"] + 0.05,
            agg["al_acquisition_score"],
        ).round(4)

    agg = agg.sort_values("al_acquisition_score", ascending=False).reset_index(drop=True)
    agg.insert(0, "al_rank", np.arange(1, len(agg) + 1))
    out_csv = artifacts_dir / "active_learning_t1_queue.csv"
    agg.to_csv(out_csv, index=False)
    return agg


def run_pilot_training(
    pilot: bool = False,
    skip_extract: bool = False,
    force_refresh_features: bool = False,
    include_future_ablation: bool = True,
    n_estimators: int = 400,
    storage_dir: Path = LABELING_STORAGE_DIR,
    data_dir: Path = LABELING_DATA_DIR,
    exports_dir: Path = LABELING_EXPORTS_DIR,
    artifacts_dir: Path = DEFAULT_ARTIFACTS_DIR,
) -> Dict[str, Any]:
    """Run end-to-end Model 1 v1 training (GroupKFold on T1) & strictly blind Gold evaluation."""
    artifacts_dir = Path(artifacts_dir)
    artifacts_dir.mkdir(parents=True, exist_ok=True)

    # Gate check: refuses unless --pilot OR full readiness gates pass
    labels_bundle = load_pilot_labels(pilot=pilot, storage_dir=storage_dir, exports_dir=exports_dir)
    t1_labels_df = labels_bundle["t1_labels"]
    gold_labels_df = labels_bundle["gold_labels"]

    if t1_labels_df.empty or gold_labels_df.empty:
        raise ValueError("Both T1 and Gold labeled samples are required to run pilot evaluation.")

    manifest_df = load_all_manifest_points(data_dir=data_dir)
    raw_csv = artifacts_dir / "pune_manifest_raw_features.csv"
    if skip_extract and raw_csv.exists():
        raw_df = pd.read_csv(raw_csv)
    else:
        from ml.stac_features import extract_all_manifest_features

        raw_df = extract_all_manifest_features(
            manifest_df,
            artifacts_dir=artifacts_dir,
            force_refresh=force_refresh_features,
            progress_cb=lambda msg: print(f"[STAC] {msg}", flush=True),
        )

    feat_df, feature_cols = build_feature_table(raw_df, include_future_context=False)
    active_classes = sorted(set(t1_labels_df["label"].unique()).union(set(gold_labels_df["label"].unique())))
    le = LabelEncoder()
    le.fit(active_classes)
    label_names = list(le.classes_)
    n_classes = len(label_names)

    train_df = feat_df.merge(
        t1_labels_df, on=["anon_id", "dataset", "epoch"], how="inner"
    ).reset_index(drop=True)
    gold_df = feat_df.merge(
        gold_labels_df, on=["anon_id", "dataset", "epoch"], how="inner"
    ).reset_index(drop=True)

    assert set(train_df["anon_id"]).isdisjoint(set(gold_df["anon_id"])), "Train/Gold sample leak!"

    X_train = train_df[feature_cols].to_numpy(dtype=np.float64)
    y_train = le.transform(train_df["label"].values)
    groups_train = train_df["anon_id"].values

    X_gold = gold_df[feature_cols].to_numpy(dtype=np.float64)
    y_gold = le.transform(gold_df["label"].values)

    # Step 1: Select balanced vs unweighted solely on T1 StratifiedGroupKFold (zero Gold peeking!)
    print(f"[Train] Building features passed: {len(feature_cols)} cols | T1={len(train_df)} rows | Gold={len(gold_df)} rows", flush=True)
    weighting_cv_scores: Dict[str, float] = {}
    for bal_flag in (True, False):
        key = "balanced" if bal_flag else "unweighted"
        rf_tmp = _build_candidate_models(balanced=bal_flag, n_estimators=n_estimators)["RandomForest"]
        oof = _group_cv_oof_probs(
            "RandomForest", rf_tmp, X_train, y_train, groups_train, n_classes=n_classes, use_sample_weight=bal_flag
        )
        weighting_cv_scores[key] = _compute_metrics(y_train, oof, label_names)["macro_f1"]
    print(f"[Train] Weighting CV scores: {weighting_cv_scores}", flush=True)

    use_balanced = weighting_cv_scores["balanced"] >= weighting_cv_scores["unweighted"]
    candidates = _build_candidate_models(balanced=use_balanced, n_estimators=n_estimators)

    # Step 2: Evaluate all models on T1 StratifiedGroupKFold OOF, then fit on full T1 and score blindly on Gold
    t1_cv_results: Dict[str, Any] = {}
    t1_oof_map: Dict[str, np.ndarray] = {}
    fitted_models: Dict[str, Any] = {}
    gold_results: Dict[str, Any] = {}
    gold_prob_map: Dict[str, np.ndarray] = {}

    for name, mdl in candidates.items():
        print(f"[Train] Fitting & 5-fold GroupCV: {name}...", flush=True)
        oof_p = _group_cv_oof_probs(
            name, mdl, X_train, y_train, groups_train, n_classes=n_classes, n_splits=5, use_sample_weight=use_balanced
        )
        t1_oof_map[name] = oof_p
        t1_cv_results[name] = _compute_metrics(y_train, oof_p, label_names)

        fitted = _fit_model(mdl, X_train, y_train, use_sample_weight=use_balanced, is_xgb=(name == "XGBoost"))
        fitted_models[name] = fitted
        gp = fitted.predict_proba(X_gold)
        gold_prob_map[name] = gp
        gold_results[name] = _compute_metrics(y_gold, gp, label_names)
        print(f"[Train] Done {name} | T1_CV_F1={t1_cv_results[name]['macro_f1']:.4f}", flush=True)

    # Step 3: Soft-Voting Ensemble of top diverse tree models (selected strictly from T1 GroupCV!)
    ens_members = [m for m in ("RandomForest", "ExtraTrees", "HistGradientBoosting", "XGBoost") if m in t1_oof_map]
    ens_oof_p = np.mean([t1_oof_map[m] for m in ens_members], axis=0)
    t1_cv_results["Ensemble_TopTrees"] = _compute_metrics(y_train, ens_oof_p, label_names)

    ens_gold_p = np.mean([gold_prob_map[m] for m in ens_members], axis=0)
    gold_results["Ensemble_TopTrees"] = _compute_metrics(y_gold, ens_gold_p, label_names)

    best_cv_model = max(t1_cv_results.items(), key=lambda kv: kv[1]["macro_f1"])[0]
    chosen_gold_probs = ens_gold_p if best_cv_model == "Ensemble_TopTrees" else gold_prob_map[best_cv_model]
    chosen_gold_preds = le.inverse_transform(np.argmax(chosen_gold_probs, axis=1))

    # Breakdowns on Gold for chosen model (by epoch, dominance bin, confidence)
    gold_eval_df = gold_df[["anon_id", "epoch", "label", "confidence_1to3", "dominant_share_3bins", "imagery_source"]].copy()
    gold_eval_df["pred_label"] = chosen_gold_preds
    gold_eval_df["pred_confidence"] = np.max(chosen_gold_probs, axis=1).round(4)
    gold_eval_df["correct"] = (gold_eval_df["label"] == gold_eval_df["pred_label"]).astype(int)
    for idx_c, cname in enumerate(label_names):
        gold_eval_df[f"prob_{cname}"] = np.round(chosen_gold_probs[:, idx_c], 4)
    gold_eval_df.to_csv(artifacts_dir / "gold_predictions_pilot.csv", index=False)

    gold_by_epoch = {}
    for ep in EPOCHS:
        sub = gold_eval_df[gold_eval_df["epoch"] == ep]
        yt = le.transform(sub["label"].values)
        yp = le.transform(sub["pred_label"].values)
        gold_by_epoch[str(ep)] = {
            "n": len(sub),
            "accuracy": round(float(accuracy_score(yt, yp)), 4),
            "macro_f1": round(float(f1_score(yt, yp, average="macro", zero_division=0)), 4),
        }

    gold_by_share = {}
    for sbin, sub in gold_eval_df.groupby("dominant_share_3bins"):
        yt = le.transform(sub["label"].values)
        yp = le.transform(sub["pred_label"].values)
        gold_by_share[str(sbin)] = {
            "n": len(sub),
            "accuracy": round(float(accuracy_score(yt, yp)), 4),
            "macro_f1": round(float(f1_score(yt, yp, average="macro", zero_division=0)), 4),
        }

    traj_stats = _compute_trajectory_anomaly_rate(gold_eval_df, chosen_gold_preds)

    # Top feature importances from RandomForest
    rf_clf = fitted_models["RandomForest"].named_steps["clf"]
    top_feats = sorted(
        zip(feature_cols, rf_clf.feature_importances_.tolist()),
        key=lambda x: x[1],
        reverse=True,
    )[:25]

    # Optional non-causal retrospective 4-epoch ablation + epoch-invariant spectral-DEM ablation
    ablation_retro: Optional[Dict[str, Any]] = None
    ablation_epoch_inv: Optional[Dict[str, Any]] = None
    if include_future_ablation:
        retro_df, retro_cols = build_feature_table(raw_df, include_future_context=True)
        r_train = retro_df.merge(t1_labels_df, on=["anon_id", "dataset", "epoch"], how="inner").reset_index(drop=True)
        r_gold = retro_df.merge(gold_labels_df, on=["anon_id", "dataset", "epoch"], how="inner").reset_index(drop=True)
        X_rt = r_train[retro_cols].to_numpy(dtype=np.float64)
        X_rg = r_gold[retro_cols].to_numpy(dtype=np.float64)
        retro_probs = []
        for m in ens_members:
            est_r = _fit_model(candidates[m], X_rt, y_train, use_sample_weight=use_balanced, is_xgb=(m == "XGBoost"))
            retro_probs.append(est_r.predict_proba(X_rg))
        ens_retro_p = np.mean(retro_probs, axis=0)
        ablation_retro = {
            "note": "Retrospective 4-epoch context (uses t-1 and t+1 jointly; historical reconstruction only, non-causal).",
            "gold_ensemble_metrics": _compute_metrics(y_gold, ens_retro_p, label_names),
        }

        inv_cols = [
            c for c in feature_cols
            if not (c in ("epoch_num", "has_prev_epoch", "is_oli") or c.startswith(("d_prev_", "d_1990_", "cummean_")))
        ]
        X_it = train_df[inv_cols].to_numpy(dtype=np.float64)
        X_ig = gold_df[inv_cols].to_numpy(dtype=np.float64)
        inv_probs = []
        for m in ens_members:
            est_i = _fit_model(candidates[m], X_it, y_train, use_sample_weight=use_balanced, is_xgb=(m == "XGBoost"))
            inv_probs.append(est_i.predict_proba(X_ig))
        ens_inv_p = np.mean(inv_probs, axis=0)
        ens_inv_preds = le.inverse_transform(np.argmax(ens_inv_p, axis=1))
        inv_by_ep = {}
        for ep in EPOCHS:
            mask = (gold_df["epoch"] == ep).to_numpy()
            yt_e = y_gold[mask]
            yp_e = le.transform(ens_inv_preds[mask])
            inv_by_ep[str(ep)] = {
                "n": int(mask.sum()),
                "accuracy": round(float(accuracy_score(yt_e, yp_e)), 4),
                "macro_f1": round(float(f1_score(yt_e, yp_e, average="macro", zero_division=0)), 4),
            }
        ablation_epoch_inv = {
            "note": "Epoch-invariant pure spectral + seasonal phenology + texture + DEM features (removes epoch_num / 1990 flags).",
            "feature_count": len(inv_cols),
            "gold_ensemble_metrics": _compute_metrics(y_gold, ens_inv_p, label_names),
            "by_epoch": inv_by_ep,
        }

    # Rank remaining unlabeled T1 samples via Active Learning
    t1_class_counts = train_df["label"].value_counts().to_dict()
    prio_path = BASE_MODEL_DIR / "reports" / "t1_priority_batches_100.csv"
    al_df = _rank_active_learning_t1(
        feat_df=feat_df,
        feature_cols=feature_cols,
        ensemble_models=[(m, fitted_models[m]) for m in ens_members],
        le=le,
        labeled_t1_ids=set(train_df["anon_id"].unique()),
        t1_train_counts=t1_class_counts,
        priority_csv_path=prio_path,
        artifacts_dir=artifacts_dir,
    )

    # Save checkpoint bundle for immediate inference & future retrain checks
    ckpt_path = artifacts_dir / "model1_pilot_checkpoint.joblib"
    joblib.dump(
        {
            "format_version": "geoverse_m1_pilot_v1.0",
            "trained_at_utc": datetime.now(timezone.utc).isoformat(),
            "mode": "pilot_exploratory" if pilot else "confirmatory",
            "classes": label_names,
            "feature_cols": feature_cols,
            "ensemble_members": ens_members,
            "models": {m: fitted_models[m] for m in ens_members},
            "label_encoder": le,
            "t1_sample_count": int(train_df["anon_id"].nunique()),
            "gold_sample_count": int(gold_df["anon_id"].nunique()),
        },
        ckpt_path,
    )

    report: Dict[str, Any] = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "mode": "pilot_exploratory" if pilot else "confirmatory",
        "dataset_summary": {
            "t1_samples": int(train_df["anon_id"].nunique()),
            "t1_epoch_rows": int(len(train_df)),
            "t1_stats": labels_bundle["t1_stats"],
            "t1_class_counts": t1_class_counts,
            "gold_samples": int(gold_df["anon_id"].nunique()),
            "gold_epoch_rows": int(len(gold_df)),
            "gold_stats": labels_bundle["gold_stats"],
            "gold_class_counts": gold_df["label"].value_counts().to_dict(),
            "feature_count": len(feature_cols),
            "post_valid_coverage_pct": round(float(feat_df["post_valid"].mean() * 100.0), 2),
            "dry_valid_coverage_pct": round(float(feat_df["dry_valid"].mean() * 100.0), 2),
            "dem_valid_coverage_pct": round(float(feat_df["elevation_m"].notna().mean() * 100.0), 2),
        },
        "cv_weighting_selection": {
            "scores": weighting_cv_scores,
            "selected_balanced": use_balanced,
        },
        "t1_spatial_group_cv_5fold": t1_cv_results,
        "selected_model_by_t1_cv": best_cv_model,
        "gold_blind_evaluation": gold_results,
        "selected_model_gold_by_epoch": gold_by_epoch,
        "selected_model_gold_by_share_bin": gold_by_share,
        "selected_model_gold_trajectory_anomalies": traj_stats,
        "top_25_features_rf": [{"feature": f, "importance": round(float(v), 5)} for f, v in top_feats],
        "retrospective_4epoch_ablation": ablation_retro,
        "epoch_invariant_ablation": ablation_epoch_inv,
        "active_learning_top_15_t1": (
            al_df[["al_rank", "anon_id", "al_acquisition_score", "mean_margin_unc", "mean_disagreement", "pred_2020", "pred_1990", "batch_100"]]
            .head(15)
            .to_dict(orient="records")
            if not al_df.empty
            else []
        ),
        "artifacts": {
            "raw_features_csv": str(raw_csv),
            "checkpoint_joblib": str(ckpt_path),
            "gold_predictions_csv": str(artifacts_dir / "gold_predictions_pilot.csv"),
            "active_learning_csv": str(artifacts_dir / "active_learning_t1_queue.csv"),
        },
    }

    report_path = artifacts_dir / "pilot_evaluation_report.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Train GeoVerse Model 1 LULC classifier.")
    parser.add_argument("--pilot", action="store_true", help="Run exploratory pilot training on current labeled T1 subset.")
    parser.add_argument("--skip-extract", action="store_true", help="Reuse cached STAC feature table without hitting API.")
    parser.add_argument("--refresh-features", action="store_true", help="Force re-extraction of STAC COG features.")
    args = parser.parse_args(argv)

    try:
        rep = run_pilot_training(
            pilot=args.pilot,
            skip_extract=args.skip_extract,
            force_refresh_features=args.refresh_features,
        )
    except PermissionError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    print("\n=== MODEL 1 PILOT SUMMARY ===")
    ds = rep["dataset_summary"]
    print(f"T1 Train: {ds['t1_samples']} pts ({ds['t1_epoch_rows']} rows) | Gold Blind Eval: {ds['gold_samples']} pts ({ds['gold_epoch_rows']} rows)")
    print(f"Coverage: post={ds['post_valid_coverage_pct']}% dry={ds['dry_valid_coverage_pct']}% dem={ds['dem_valid_coverage_pct']}%")
    print(f"Selected by T1 GroupKFold CV: {rep['selected_model_by_t1_cv']} (balanced={rep['cv_weighting_selection']['selected_balanced']})")
    for m, gm in rep["gold_blind_evaluation"].items():
        print(f"  [GOLD] {m:<20s} Acc={gm['accuracy']:.4f}  BalAcc={gm['balanced_accuracy']:.4f}  MacroF1={gm['macro_f1']:.4f}  Kappa={gm['cohens_kappa']:.4f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
