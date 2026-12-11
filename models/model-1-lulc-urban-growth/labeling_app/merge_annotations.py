"""Safely merge exported or friend-laptop annotation JSON files into local storage.

Preserves existing atomic backup guarantees via JsonAnnotationStore and automatically
re-synchronizes persistent work queues after merging.
"""

import argparse
import json
import os
import shutil
import time
from datetime import datetime, timezone
from typing import Any, Dict, Tuple

from .schema import validate_epoch_annotation
from .storage import AnnotationStore, atomic_write_json, get_file_lock
from .work_queue import sync_and_persist_work_queue


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
DEFAULT_STORAGE_DIR = os.path.join(BASE_DIR, "storage")


def _load_manifest_ids(dataset: str, data_dir: str = DATA_DIR) -> set:
    manifest_path = os.path.join(data_dir, f"{dataset}_manifest.json")
    if not os.path.exists(manifest_path):
        return set()
    with open(manifest_path, "r", encoding="utf-8") as f:
        return {item["anon_id"] for item in json.load(f)}


def merge_annotation_file(
    dataset: str,
    incoming_path: str,
    storage_dir: str = DEFAULT_STORAGE_DIR,
    data_dir: str = DATA_DIR,
    prefer_incoming: bool = False,
) -> Dict[str, Any]:
    """Merge valid annotations from incoming_path into storage_dir for dataset."""
    safe_ds = "gold" if dataset == "gold" else "t1"
    if dataset not in {"t1", "gold"}:
        raise ValueError(f"Unsupported dataset '{dataset}'. Must be 't1' or 'gold'.")

    with open(incoming_path, "r", encoding="utf-8") as f:
        incoming = json.load(f)
    if not isinstance(incoming, dict):
        raise ValueError("Incoming JSON must map anon_id -> sample record.")

    manifest_ids = _load_manifest_ids(safe_ds, data_dir=data_dir)
    store = AnnotationStore(storage_dir, backend="json")
    target_path = os.path.join(storage_dir, f"{safe_ds}_annotations.json")
    backup_dir = os.path.join(storage_dir, "backups")
    os.makedirs(storage_dir, exist_ok=True)
    os.makedirs(backup_dir, exist_ok=True)

    stats: Dict[str, Any] = {
        "dataset": safe_ds,
        "incoming_samples": len(incoming),
        "samples_updated": 0,
        "epochs_added": 0,
        "epochs_overwritten": 0,
        "epochs_skipped_existing": 0,
        "unknown_samples_skipped": [],
        "invalid_epochs_skipped": [],
    }

    with get_file_lock(target_path):
        existing = store.load_annotations(safe_ds)
        merged_records = dict(existing)

        for anon_id, record in incoming.items():
            if manifest_ids and anon_id not in manifest_ids:
                stats["unknown_samples_skipped"].append(anon_id)
                continue

            inc_epochs = (record or {}).get("epochs", {})
            cur_sample = dict(merged_records.get(anon_id) or {})
            cur_epochs = dict(cur_sample.get("epochs") or {})
            to_write: Dict[str, Dict[str, Any]] = {}

            for ep_str, ep_data in inc_epochs.items():
                try:
                    ep_int = int(ep_str)
                except (TypeError, ValueError):
                    stats["invalid_epochs_skipped"].append((anon_id, ep_str, ["Invalid epoch key"]))
                    continue

                is_valid, errs, _ = validate_epoch_annotation(ep_int, ep_data)
                if not is_valid:
                    stats["invalid_epochs_skipped"].append((anon_id, ep_str, errs))
                    continue

                already_saved = ep_str in cur_epochs and cur_epochs[ep_str].get("status") in {"done", "unavailable"}
                if already_saved and not prefer_incoming:
                    stats["epochs_skipped_existing"] += 1
                    continue

                to_write[ep_str] = ep_data
                if already_saved:
                    stats["epochs_overwritten"] += 1
                else:
                    stats["epochs_added"] += 1

            if to_write:
                cur_epochs.update(to_write)
                merged_records[anon_id] = {
                    "updated_at": (record or {}).get("updated_at") or datetime.now(timezone.utc).isoformat(),
                    "epochs": cur_epochs,
                }
                stats["samples_updated"] += 1

        if stats["samples_updated"] > 0:
            if os.path.exists(target_path):
                backup_file = os.path.join(backup_dir, f"{safe_ds}_annotations_{time.time_ns()}.json")
                try:
                    shutil.copy2(target_path, backup_file)
                except OSError as e:
                    print(f"Backup warning: {e}")
            atomic_write_json(target_path, merged_records)

    manifest_path = os.path.join(data_dir, f"{safe_ds}_manifest.json")
    if os.path.exists(manifest_path):
        with open(manifest_path, "r", encoding="utf-8") as f:
            manifest = json.load(f)
        updated_annotations = store.load_annotations(safe_ds)
        sync_and_persist_work_queue(manifest, updated_annotations, storage_dir, safe_ds)

    return stats


def main(argv=None) -> Tuple[int, Dict[str, Any]]:
    parser = argparse.ArgumentParser(description="Merge friend annotation JSON safely into GeoVerse storage.")
    parser.add_argument("--dataset", required=True, choices=["t1", "gold"], help="Target dataset ('t1' or 'gold')")
    parser.add_argument("--input", required=True, help="Path to friend's *_annotations.json file")
    parser.add_argument("--storage-dir", default=DEFAULT_STORAGE_DIR, help="Target storage directory")
    parser.add_argument("--prefer-incoming", action="store_true", help="Overwrite existing saved epochs on conflict")
    args = parser.parse_args(argv)

    result = merge_annotation_file(
        dataset=args.dataset,
        incoming_path=args.input,
        storage_dir=args.storage_dir,
        prefer_incoming=args.prefer_incoming,
    )
    print(json.dumps(result, indent=2))
    return 0, result


if __name__ == "__main__":
    main()
