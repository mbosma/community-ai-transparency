#!/usr/bin/env python3
"""Run all Public Ledger MVP adapters end-to-end and emit agent-first outputs + Merkle checkpoint."""
import datetime as dt
import json
import os
import sys
import time
from collections import defaultdict
from typing import Any, Dict, List, Optional

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from ledger import HashChainedLedger
from adapters import federal_data_act, indiana_stack, mexico_slice, high_impact_slices
from adapters.common import NR


def is_reported(val: Any) -> bool:
    if val is None or val == NR:
        return False
    if isinstance(val, dict):
        if "value" in val:
            return val["value"] is not None and val["value"] != NR
        return any(v is not None and v != NR for v in val.values())
    if isinstance(val, list):
        return len(val) > 0
    return True


def build_coverage_matrix(records: List[Dict[str, Any]], clocks: List[Dict[str, Any]]) -> Dict[str, Any]:
    by_region: Dict[str, Dict[str, Any]] = {}

    def ensure(region: str, name: str, level: str) -> Dict[str, Any]:
        if region not in by_region:
            by_region[region] = {
                "tax_region": region,
                "jurisdiction_name": name,
                "jurisdiction_level": level,
                "records_count": 0,
                "clock_events_count": 0,
                "accessibility_modes": set(),
                "machine_readable_events": 0,
                "field_reported_counts": {
                    "initial_award_obligation": 0,
                    "award_obligations_to_date": 0,
                    "award_performance_end": 0,
                    "outstanding_principal": 0,
                    "current_budget": 0,
                    "contract_award_value": 0,
                    "capital_budget_line": 0,
                    "contractors": 0,
                },
                "clock_status_counts": defaultdict(int),
                "max_lag_days": None,
            }
        return by_region[region]

    for r in records:
        row = ensure(r["tax_region"], r["jurisdiction_name"], r["jurisdiction_level"])
        row["records_count"] += 1
        row["accessibility_modes"].add(r["transparency_accessibility"])
        for field in row["field_reported_counts"]:
            if is_reported(r.get(field)):
                row["field_reported_counts"][field] += 1

    for c in clocks:
        row = ensure(c["tax_region"], c["jurisdiction"], c["jurisdiction_level"])
        row["clock_events_count"] += 1
        row["accessibility_modes"].add(c["transparency_accessibility"])
        if c.get("machine_readable"):
            row["machine_readable_events"] += 1
        row["clock_status_counts"][c["status"]] += 1
        lag = c.get("lag_days")
        if isinstance(lag, int) and lag > 0:
            if row["max_lag_days"] is None or lag > row["max_lag_days"]:
                row["max_lag_days"] = lag

    incomplete = any(c.get("collection_complete") is False for c in clocks)
    summary_rows = []
    for region in sorted(by_region.keys()):
        row = by_region[region]
        rec_n = row["records_count"]
        clk_n = row["clock_events_count"]
        field_pct = None if incomplete else {
            k: round((v / rec_n) * 100, 1) if rec_n > 0 else 0.0
            for k, v in row["field_reported_counts"].items()
        }
        summary_rows.append(
            {
                "tax_region": row["tax_region"],
                "jurisdiction_name": row["jurisdiction_name"],
                "jurisdiction_level": row["jurisdiction_level"],
                "records_count": rec_n,
                "clock_events_count": clk_n,
                "accessibility_modes": sorted(row["accessibility_modes"]),
                "machine_readable_share_pct": None if incomplete else (
                    round((row["machine_readable_events"] / clk_n) * 100, 1) if clk_n > 0 else 0.0
                ),
                "field_reported_counts": row["field_reported_counts"],
                "field_reported_pct": field_pct,
                "clock_status_counts": dict(row["clock_status_counts"]),
                "max_lag_days": None if incomplete else row["max_lag_days"],
            }
        )

    return {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "jurisdictions_count": len(summary_rows),
        "total_records": len(records),
        "total_clock_events": len(clocks),
        "collection_complete": not incomplete,
        "rankings_suppressed": incomplete,
        "jurisdictions": summary_rows,
    }


def write_agent_manifest(out_dir: str, checkpoint: Dict[str, Any], coverage: Dict[str, Any]) -> None:
    manifest = {
        "name": "public-ledger-tracker",
        "version": "0.2.0",
        "description": "Agent-first, cryptographically verifiable public-spending project tracker and neutral release-lag clock across US Federal, Indiana (State, Tippecanoe County, West Lafayette), Mexico, and high-impact state/metro slices.",
        "generated_at": checkpoint["created_at"],
        "neutral_evidence_policy": {
            "rule": "Report only measured dates, lag days, HTTP statuses, TLS outcomes, and missing fields (not_reported). Never assert intent, corruption, fraud, or misconduct in machine-readable records.",
            "verification_command": "python3 verify.py",
            "query_command": "python3 query.py --summary-json",
        },
        "update_cadence": "On-demand local run; intended for daily scheduled ingestion with changed-only snapshot storage.",
        "schemas": {
            "record": "schemas/record.schema.json",
            "clock_event": "schemas/clock_event.schema.json",
            "ledger_entry": "schemas/ledger_entry.schema.json",
        },
        "feeds": {
            "records_jsonl": "out/records.jsonl",
            "release_clock_jsonl": "out/release_clock.jsonl",
            "coverage_matrix_json": "out/coverage_matrix.json",
            "ledger_jsonl": "out/ledger.jsonl",
            "checkpoint_json": "out/checkpoint.json",
            "llms_txt": "out/llms.txt",
        },
        "verification": {
            "snapshot_count": checkpoint["snapshot_count"],
            "ledger_entry_count": checkpoint["ledger_entry_count"],
            "merkle_root_sha256": checkpoint["merkle_root_sha256"],
            "ots_ready_digest_sha256": checkpoint["ots_ready_digest_sha256"],
        },
        "jurisdictions_covered": [j["tax_region"] for j in coverage["jurisdictions"]],
    }
    with open(os.path.join(out_dir, "agent-manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)
        f.write("\n")


def write_llms_txt(out_dir: str, checkpoint: Dict[str, Any], coverage: Dict[str, Any]) -> None:
    lines = [
        "# Public Ledger Project & Release-Lag Tracker (Agent-First Guide)",
        "",
        "## Purpose",
        "Machine-readable, hash-chained public-spending records and neutral release-lag measurements across multi-level tax jurisdictions.",
        "",
        "## Quick Start for AI Agents",
        "- Discovery manifest: out/agent-manifest.json",
        "- Project and portal records (JSONL): out/records.jsonl (schema: schemas/record.schema.json)",
        "- Release-lag clock events (JSONL): out/release_clock.jsonl (schema: schemas/clock_event.schema.json)",
        "- Per-jurisdiction coverage matrix: out/coverage_matrix.json",
        "- Append-only SHA-256 ledger: out/ledger.jsonl (schema: schemas/ledger_entry.schema.json)",
        "- Merkle checkpoint: out/checkpoint.json",
        "",
        "## Verification & Query Commands",
        "- Verify every snapshot hash, ledger link, and Merkle root: python3 verify.py",
        "- Summary JSON: python3 query.py --summary-json",
        "- Filter late releases only: python3 query.py --late-only --limit 25",
        "- Filter by jurisdiction or tax region: python3 query.py --jurisdiction US-IN",
        "",
        "## Neutrality & Missing-Data Policy",
        "- Missing source fields are explicitly encoded as 'not_reported'.",
        "- Statuses ('late', 'on_time', 'no_date_recorded', 'non_machine_readable', 'observed', 'client_request_failed') record measured timing, labels, or this client's request outcome only, never intent.",
        "- Every record and clock event cites its source_url, snapshot_sha256, and ledger_index.",
        "",
        f"## Current Run Snapshot ({checkpoint['created_at']})",
        f"- Jurisdictions: {', '.join(j['tax_region'] for j in coverage['jurisdictions'])}",
        f"- Records: {coverage['total_records']} | Clock events: {coverage['total_clock_events']} | Snapshots: {checkpoint['snapshot_count']}",
        f"- Merkle root (SHA-256): {checkpoint['merkle_root_sha256']}",
        "",
    ]
    with open(os.path.join(out_dir, "llms.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


def _previous_checkpoint_digest(runs_root: str) -> Optional[str]:
    latest = os.path.join(os.path.dirname(runs_root), "latest.json")
    if not os.path.exists(latest):
        return None
    info = json.load(open(latest, "r", encoding="utf-8"))
    ckpt = os.path.join(runs_root, info.get("run_id", ""), "checkpoint.json")
    if not os.path.exists(ckpt):
        return None
    import hashlib
    return hashlib.sha256(open(ckpt, "rb").read()).hexdigest()


def main() -> int:
    t0 = time.time()
    runs_root = os.path.join(BASE, "out", "runs")
    os.makedirs(runs_root, exist_ok=True)
    previous_digest = _previous_checkpoint_digest(runs_root)
    run_id = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    partial_dir = os.path.join(runs_root, f".partial-{run_id}")
    final_dir = os.path.join(runs_root, run_id)
    if os.path.exists(final_dir):
        raise RuntimeError(f"run directory already exists: {final_dir}")
    ledger = HashChainedLedger(BASE, run_dir=partial_dir)
    ledger.reset_run_outputs()

    all_records: List[Dict[str, Any]] = []
    all_clocks: List[Dict[str, Any]] = []

    adapters = [
        ("federal_data_act", federal_data_act.run),
        ("indiana_stack", indiana_stack.run),
        ("mexico_slice", mexico_slice.run),
        ("high_impact_slices", high_impact_slices.run),
    ]

    for name, fn in adapters:
        t_a = time.time()
        recs, clks = fn(ledger)
        all_records.extend(recs)
        all_clocks.extend(clks)
        print(f"[adapter:{name}] records={len(recs)} clock_events={len(clks)} elapsed={time.time() - t_a:.1f}s")

    out_dir = ledger.out_dir
    records_path = os.path.join(out_dir, "records.jsonl")
    clock_path = os.path.join(out_dir, "release_clock.jsonl")
    coverage_path = os.path.join(out_dir, "coverage_matrix.json")
    with open(records_path, "w", encoding="utf-8") as f:
        for r in all_records:
            f.write(json.dumps(r, sort_keys=True) + "\n")

    with open(clock_path, "w", encoding="utf-8") as f:
        for c in all_clocks:
            f.write(json.dumps(c, sort_keys=True) + "\n")

    coverage = build_coverage_matrix(all_records, all_clocks)
    with open(coverage_path, "w", encoding="utf-8") as f:
        json.dump(coverage, f, indent=2)
        f.write("\n")

    os.rename(partial_dir, final_dir)
    ledger.relocate_run_dir(final_dir)
    out_dir = final_dir
    records_path = os.path.join(out_dir, "records.jsonl")
    clock_path = os.path.join(out_dir, "release_clock.jsonl")
    coverage_path = os.path.join(out_dir, "coverage_matrix.json")

    artifacts = {}
    for name, path, rows in (
        ("records.jsonl", records_path, len(all_records)),
        ("release_clock.jsonl", clock_path, len(all_clocks)),
        ("coverage_matrix.json", coverage_path, None),
        ("record.schema.json", os.path.join(BASE, "schemas", "record.schema.json"), None),
        ("clock_event.schema.json", os.path.join(BASE, "schemas", "clock_event.schema.json"), None),
        ("ledger_entry.schema.json", os.path.join(BASE, "schemas", "ledger_entry.schema.json"), None),
    ):
        artifacts[name] = ledger.record_artifact(name, path, rows)

    checkpoint = ledger.write_checkpoint(
        artifacts=artifacts,
        previous_checkpoint_sha256=previous_digest,
        run_id=run_id,
    )
    write_agent_manifest(out_dir, checkpoint, coverage)
    write_llms_txt(out_dir, checkpoint, coverage)
    with open(os.path.join(out_dir, "COMPLETE"), "w", encoding="utf-8") as f:
        f.write(run_id + "\n")
    with open(os.path.join(BASE, "out", "latest.json"), "w", encoding="utf-8") as f:
        json.dump({"run_id": run_id, "previous_checkpoint_sha256": previous_digest}, f, indent=2)
        f.write("\n")

    print(
        f"[done] total_records={len(all_records)} total_clock_events={len(all_clocks)} "
        f"snapshots={checkpoint['snapshot_count']} merkle_root={checkpoint['merkle_root_sha256'][:16]}... "
        f"elapsed={time.time() - t0:.1f}s"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
