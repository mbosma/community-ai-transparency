#!/usr/bin/env python3
"""Standalone verifier for Public Ledger snapshots, hash chain, and Merkle checkpoint.
Exits 0 only if 100% of snapshots, ledger entries, checkpoint hashes, and JSON/JSONL files verify.
"""
import hashlib
import json
import os
import sys
from typing import Any, Dict, List

from ledger import HashChainedLedger

BASE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(BASE, "out")


def verify_all(base_dir: str = BASE) -> Dict[str, Any]:
    out_dir = os.path.join(base_dir, "out")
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
                abs_path = os.path.join(base_dir, rel_path) if rel_path else ""
                if not rel_path or not os.path.exists(abs_path):
                    errors.append(f"Missing snapshot file for index {e.get('index')}: {rel_path}")
                else:
                    actual_sha = hashlib.sha256(open(abs_path, "rb").read()).hexdigest()
                    if actual_sha != e.get("payload_sha256"):
                        errors.append(
                            f"Snapshot SHA-256 mismatch at index {e.get('index')} ({rel_path}): "
                            f"expected {e.get('payload_sha256')}, got {actual_sha}"
                        )
                    else:
                        snapshots_verified += 1
                snap_hashes.append(e.get("payload_sha256", ""))

    ckpt = json.load(open(ckpt_path, "r", encoding="utf-8"))
    recomputed_root = HashChainedLedger.merkle_root(snap_hashes)
    if recomputed_root != ckpt.get("merkle_root_sha256"):
        errors.append(f"Merkle root mismatch: recomputed {recomputed_root}, checkpoint has {ckpt.get('merkle_root_sha256')}")
    if entries and entries[-1]["entry_hash"] != ckpt.get("ledger_head_hash"):
        errors.append("Checkpoint ledger_head_hash does not match final ledger.jsonl entry")
    if len(entries) != ckpt.get("ledger_entry_count"):
        errors.append(f"Checkpoint entry count mismatch: ledger has {len(entries)}, checkpoint has {ckpt.get('ledger_entry_count')}")

    # Validate derived JSON and JSONL files
    record_count = 0
    clock_count = 0
    for jf in ("agent-manifest.json", "coverage_matrix.json"):
        p = os.path.join(out_dir, jf)
        if not os.path.exists(p):
            errors.append(f"Missing output file: {jf}")
        else:
            try:
                json.load(open(p, "r", encoding="utf-8"))
            except Exception as exc:
                errors.append(f"Invalid JSON in {jf}: {exc}")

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
                    if jlf == "records.jsonl":
                        record_count += 1
                    else:
                        clock_count += 1
                    if not obj.get("snapshot_sha256"):
                        errors.append(f"{jlf} line {ln} missing snapshot_sha256")
                except Exception as exc:
                    errors.append(f"Invalid JSON in {jlf} line {ln}: {exc}")

    return {
        "ok": len(errors) == 0,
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
