#!/usr/bin/env python3
"""Append-only SHA-256 hash-chained ledger and Merkle checkpoint builder."""
import datetime as dt
import hashlib
import json
import os
from typing import Any, Dict, List, Optional, Tuple


def sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(64 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def count_jsonl_rows(path: str) -> int:
    if not os.path.exists(path):
        return 0
    with open(path, "r", encoding="utf-8") as handle:
        return sum(1 for line in handle if line.strip())


class HashChainedLedger:
    def __init__(self, base_dir: str, run_dir: Optional[str] = None):
        self.base_dir = os.path.abspath(base_dir)
        self.out_dir = os.path.abspath(run_dir) if run_dir else os.path.join(self.base_dir, "out")
        self.snap_dir = os.path.join(self.base_dir, "snapshots")
        self.log_path = os.path.join(self.out_dir, "ledger.jsonl")
        self.checkpoint_path = os.path.join(self.out_dir, "checkpoint.json")
        os.makedirs(self.out_dir, exist_ok=True)
        os.makedirs(self.snap_dir, exist_ok=True)

    def relocate_run_dir(self, run_dir: str) -> None:
        self.out_dir = os.path.abspath(run_dir)
        self.log_path = os.path.join(self.out_dir, "ledger.jsonl")
        self.checkpoint_path = os.path.join(self.out_dir, "checkpoint.json")

    def reset_run_outputs(self) -> None:
        """Clear only the current run directory. Earlier completed runs are kept."""
        for name in (
            "ledger.jsonl",
            "checkpoint.json",
            "records.jsonl",
            "release_clock.jsonl",
            "coverage_matrix.json",
            "agent-manifest.json",
            "llms.txt",
            "COMPLETE",
        ):
            p = os.path.join(self.out_dir, name)
            if os.path.exists(p):
                os.remove(p)

    def _next_chain_state(self) -> Tuple[int, str]:
        if not os.path.exists(self.log_path):
            return 0, "0" * 64
        lines = [l for l in open(self.log_path, "r", encoding="utf-8").read().splitlines() if l.strip()]
        if not lines:
            return 0, "0" * 64
        last = json.loads(lines[-1])
        return int(last["index"]) + 1, str(last["entry_hash"])

    def _append(self, fields: Dict[str, Any]) -> Dict[str, Any]:
        idx, prev = self._next_chain_state()
        entry = dict(fields)
        entry["index"] = idx
        entry["prev_hash"] = prev
        entry["logged_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
        canonical = json.dumps(entry, sort_keys=True, separators=(",", ":")).encode("utf-8")
        entry["entry_hash"] = hashlib.sha256(prev.encode("utf-8") + canonical).hexdigest()
        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, sort_keys=True) + "\n")
        return entry

    def record_snapshot(
        self,
        name: str,
        raw: bytes,
        source_url: str,
        http_status: Optional[int],
        headers: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        sha = hashlib.sha256(raw).hexdigest()
        safe_name = "".join(c if c.isalnum() or c in "-_" else "_" for c in name)
        rel_path = os.path.join("snapshots", f"{safe_name}.{sha[:12]}.raw")
        abs_path = os.path.join(self.base_dir, rel_path)
        with open(abs_path, "wb") as f:
            f.write(raw)
        hdrs = headers or {}
        lm = hdrs.get("Last-Modified") or hdrs.get("last-modified") or "not_reported"
        entry = self._append(
            {
                "entry_type": "snapshot",
                "source_url": source_url,
                "snapshot_path": rel_path,
                "payload_sha256": sha,
                "bytes": len(raw),
                "http_status": http_status,
                "http_last_modified": lm,
                "merkle_root": None,
            }
        )
        return {
            "source_url": source_url,
            "snapshot_path": rel_path,
            "snapshot_sha256": sha,
            "bytes": len(raw),
            "http_status": http_status,
            "http_last_modified": lm,
            "ledger_index": entry["index"],
            "entry_hash": entry["entry_hash"],
            "observed_at": entry["logged_at"],
        }

    def record_artifact(self, name: str, path: str, row_count: Optional[int] = None) -> Dict[str, Any]:
        digest = sha256_file(path)
        entry = self._append(
            {
                "entry_type": "artifact",
                "artifact_name": name,
                "source_url": f"local://{name}",
                "snapshot_path": os.path.relpath(path, self.base_dir),
                "payload_sha256": digest,
                "bytes": os.path.getsize(path),
                "row_count": row_count,
                "http_status": None,
                "merkle_root": None,
            }
        )
        return {"sha256": digest, "row_count": row_count, "ledger_index": entry["index"]}

    @staticmethod
    def merkle_root(hex_hashes: List[str]) -> Optional[str]:
        if not hex_hashes:
            return None
        level = [hashlib.sha256(b"\x00" + bytes.fromhex(h)).digest() for h in hex_hashes]
        while len(level) > 1:
            if len(level) % 2 == 1:
                level.append(level[-1])
            nxt = []
            for i in range(0, len(level), 2):
                nxt.append(hashlib.sha256(b"\x01" + level[i] + level[i + 1]).digest())
            level = nxt
        return level[0].hex()

    def write_checkpoint(
        self,
        artifacts: Optional[Dict[str, Any]] = None,
        previous_checkpoint_sha256: Optional[str] = None,
        run_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        entries = [json.loads(l) for l in open(self.log_path, "r", encoding="utf-8") if l.strip()]
        snap_hashes = [e["payload_sha256"] for e in entries if e.get("entry_type") == "snapshot"]
        root = self.merkle_root(snap_hashes)
        if root is None:
            raise RuntimeError("Cannot write checkpoint with zero snapshots")
        head_entry = self._append(
            {
                "entry_type": "checkpoint",
                "source_url": "local://checkpoint",
                "snapshot_path": "checkpoint.json",
                "payload_sha256": root,
                "bytes": len(snap_hashes),
                "http_status": None,
                "merkle_root": root,
            }
        )
        checkpoint = {
            "checkpoint_version": "0.2",
            "created_at": head_entry["logged_at"],
            "run_id": run_id,
            "previous_checkpoint_sha256": previous_checkpoint_sha256,
            "snapshot_count": len(snap_hashes),
            "ledger_entry_count": head_entry["index"] + 1,
            "ledger_head_index": head_entry["index"],
            "ledger_head_hash": head_entry["entry_hash"],
            "merkle_root_sha256": root,
            "ots_ready_digest_sha256": root,
            "artifacts": artifacts or {},
            "anchoring_instructions": "Anchor merkle_root_sha256 with OpenTimestamps (ots stamp) or a Tessera witness log.",
        }
        with open(self.checkpoint_path, "w", encoding="utf-8") as f:
            json.dump(checkpoint, f, indent=2, sort_keys=True)
            f.write("\n")
        return checkpoint
