#!/usr/bin/env python3
"""Standalone verifier for snapshots, hash chain, derived feeds, and checkpoint.
Detects edits relative to a retained checkpoint. It does not prove when a
government published something.
"""
import hashlib
import json
import os
import sys
from typing import Any, Dict, List, Optional

from adapters.clock_status import clock_invariant_errors, record_read_errors
from ledger import HashChainedLedger, count_jsonl_rows, sha256_file

BASE = os.path.dirname(os.path.abspath(__file__))


def resolve_run_dir(base_dir: str = BASE) -> str:
    latest = os.path.join(base_dir, "out", "latest.json")
    if os.path.exists(latest):
        info = json.load(open(latest, "r", encoding="utf-8"))
        run_dir = os.path.join(base_dir, "out", "runs", info["run_id"])
        if os.path.isdir(run_dir):
            return run_dir
    return os.path.join(base_dir, "out")


def _safe_snapshot_path(base_dir: str, rel_path: Optional[str]) -> Optional[str]:
    if not rel_path:
        return None
    snap_root = os.path.realpath(os.path.join(base_dir, "snapshots"))
    abs_path = os.path.realpath(os.path.join(base_dir, rel_path))
    if abs_path != snap_root and not abs_path.startswith(snap_root + os.sep):
        return None
    return abs_path


def verify_all(base_dir: str = BASE, run_dir: Optional[str] = None) -> Dict[str, Any]:
    out_dir = run_dir or resolve_run_dir(base_dir)
    log_path = os.path.join(out_dir, "ledger.jsonl")
    ckpt_path = os.path.join(out_dir, "checkpoint.json")
    errors: List[str] = []

    if not os.path.exists(log_path):
        return {"ok": False, "errors": [f"Missing ledger file: {log_path}"]}
    if not os.path.exists(ckpt_path):
        return {"ok": False, "errors": [f"Missing checkpoint file: {ckpt_path}"]}

    prev = "0" * 64
    entries: List[Dict[str, Any]] = []
    snap_hashes: List[str] = []
    snapshots_verified = 0
    by_index: Dict[int, Dict[str, Any]] = {}

    with open(log_path, "r", encoding="utf-8") as f:
        for line_no, raw_line in enumerate(f, start=1):
            line = raw_line.strip()
            if not line:
                continue
            try:
                e = json.loads(line)
            except Exception as exc:
                errors.append(f"ledger.jsonl line {line_no} invalid JSON: {exc}")
                continue
            entries.append(dict(e))
            by_index[int(e.get("index", -1))] = dict(e)
            entry_hash = e.pop("entry_hash", None)
            if e.get("index") != len(entries) - 1:
                errors.append(f"ledger index mismatch at line {line_no}: expected {len(entries) - 1}, got {e.get('index')}")
            if e.get("prev_hash") != prev:
                errors.append(f"prev_hash mismatch at index {e.get('index')}")
            canonical = json.dumps(e, sort_keys=True, separators=(",", ":")).encode("utf-8")
            recomputed = hashlib.sha256(prev.encode("utf-8") + canonical).hexdigest()
            if recomputed != entry_hash:
                errors.append(f"entry_hash mismatch at index {e.get('index')}: expected {recomputed}, got {entry_hash}")
            prev = entry_hash or prev

            if e.get("entry_type") == "snapshot":
                rel_path = e.get("snapshot_path")
                abs_path = _safe_snapshot_path(base_dir, rel_path)
                if abs_path is None:
                    errors.append(f"Snapshot path outside snapshots/ at index {e.get('index')}: {rel_path}")
                elif not os.path.exists(abs_path):
                    errors.append(f"Missing snapshot file for index {e.get('index')}: {rel_path}")
                else:
                    actual_sha = sha256_file(abs_path)
                    if actual_sha != e.get("payload_sha256"):
                        errors.append(
                            f"Snapshot SHA-256 mismatch at index {e.get('index')} ({rel_path}): "
                            f"expected {e.get('payload_sha256')}, got {actual_sha}"
                        )
                    else:
                        snapshots_verified += 1
                snap_hashes.append(e.get("payload_sha256", ""))
            elif e.get("entry_type") == "artifact":
                rel_path = e.get("snapshot_path")
                abs_path = os.path.join(base_dir, rel_path) if rel_path else ""
                if not rel_path or not os.path.exists(abs_path):
                    errors.append(f"Missing artifact for index {e.get('index')}: {rel_path}")
                else:
                    actual_sha = sha256_file(abs_path)
                    if actual_sha != e.get("payload_sha256"):
                        errors.append(f"Artifact SHA-256 mismatch at index {e.get('index')}: {rel_path}")

    ckpt = json.load(open(ckpt_path, "r", encoding="utf-8"))
    recomputed_root = HashChainedLedger.merkle_root(snap_hashes)
    if recomputed_root != ckpt.get("merkle_root_sha256"):
        errors.append(f"Merkle root mismatch: recomputed {recomputed_root}, checkpoint has {ckpt.get('merkle_root_sha256')}")
    if entries and entries[-1]["entry_hash"] != ckpt.get("ledger_head_hash"):
        errors.append("Checkpoint ledger_head_hash does not match final ledger.jsonl entry")
    if len(entries) != ckpt.get("ledger_entry_count"):
        errors.append(f"Checkpoint entry count mismatch: ledger has {len(entries)}, checkpoint has {ckpt.get('ledger_entry_count')}")

    artifacts = ckpt.get("artifacts") or {}
    expected_artifacts = {
        "records.jsonl": os.path.join(out_dir, "records.jsonl"),
        "release_clock.jsonl": os.path.join(out_dir, "release_clock.jsonl"),
        "coverage_matrix.json": os.path.join(out_dir, "coverage_matrix.json"),
        "agent-manifest.json": os.path.join(out_dir, "agent-manifest.json"),
        "llms.txt": os.path.join(out_dir, "llms.txt"),
        "record.schema.json": os.path.join(base_dir, "schemas", "record.schema.json"),
        "clock_event.schema.json": os.path.join(base_dir, "schemas", "clock_event.schema.json"),
        "ledger_entry.schema.json": os.path.join(base_dir, "schemas", "ledger_entry.schema.json"),
    }
    for name, path in expected_artifacts.items():
        meta = artifacts.get(name)
        if not meta:
            errors.append(f"Checkpoint missing artifact digest for {name}")
            continue
        if not os.path.exists(path):
            errors.append(f"Missing output file: {name}")
            continue
        actual = sha256_file(path)
        if actual != meta.get("sha256"):
            errors.append(f"Artifact hash mismatch for {name}")
        if name.endswith(".jsonl"):
            actual_rows = count_jsonl_rows(path)
            if actual_rows != meta.get("row_count"):
                errors.append(f"Row count mismatch for {name}: file has {actual_rows}, checkpoint has {meta.get('row_count')}")

    record_count = 0
    record_ids = set()
    clock_count = 0
    for jlf in ("records.jsonl", "release_clock.jsonl"):
        p = os.path.join(out_dir, jlf)
        if not os.path.exists(p):
            errors.append(f"Missing output file: {jlf}")
            continue
        with open(p, "r", encoding="utf-8") as f:
            for ln, line in enumerate(f, start=1):
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line)
                except Exception as exc:
                    errors.append(f"Invalid JSON in {jlf} line {ln}: {exc}")
                    continue
                if jlf == "records.jsonl":
                    record_count += 1
                    if obj.get("id") in record_ids:
                        errors.append(f"{jlf} line {ln} repeats record id {obj.get('id')}")
                    record_ids.add(obj.get("id"))
                    errors.extend(record_read_errors(obj))
                else:
                    clock_count += 1
                    errors.extend(clock_invariant_errors(obj))
                idx = obj.get("ledger_index")
                sha = obj.get("snapshot_sha256")
                entry = by_index.get(idx) if isinstance(idx, int) else None
                if entry is None or entry.get("entry_type") != "snapshot":
                    errors.append(f"{jlf} line {ln} ledger_index {idx} does not resolve to a snapshot entry")
                elif entry.get("payload_sha256") != sha:
                    errors.append(f"{jlf} line {ln} snapshot_sha256 does not match ledger index {idx}")

    return {
        "ok": len(errors) == 0,
        "run_dir": out_dir,
        "ledger_entries_verified": len(entries),
        "snapshots_verified": snapshots_verified,
        "merkle_root_sha256": recomputed_root,
        "records_validated": record_count,
        "clock_events_validated": clock_count,
        "errors": errors,
    }


def main() -> int:
    result = verify_all(BASE)
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
