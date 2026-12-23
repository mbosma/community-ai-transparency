#!/usr/bin/env python3
"""Run Public Ledger MVP adapters and emit agent-first outputs plus a Merkle checkpoint.

A plain run requests the default federal and Indiana sources. Optional places
run only when named with --include.
"""
import argparse
import datetime as dt
import json
import os
import sys
import time
from collections import defaultdict
from typing import Any, Dict, List, Optional, Sequence

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from ledger import HashChainedLedger
from adapters import federal_data_act, indiana_stack, mexico_slice, high_impact_slices
from adapters.common import NR

DEFAULT_SCOPE = ("federal", "indiana")
OPTIONAL_SCOPE = ("mexico", "california", "nyc", "chicago")
SCOPE_LABELS = {
    "federal": "US Federal",
    "indiana": "Indiana (State, Tippecanoe County, West Lafayette)",
    "mexico": "Mexico",
    "california": "California",
    "nyc": "New York City",
    "chicago": "Chicago",
}
SCOPE_TAX_REGIONS = {
    "federal": ("US-FED",),
    "indiana": ("US-IN", "US-IN-TIPPECANOE", "US-IN-WEST-LAFAYETTE"),
    "mexico": ("MX-FED",),
    "california": ("US-CA",),
    "nyc": ("US-NY-NYC",),
    "chicago": ("US-IL-CHICAGO",),
}


def parse_scope(include: Optional[Sequence[str]] = None) -> List[str]:
    scope = list(DEFAULT_SCOPE)
    for name in include or ():
        if name not in OPTIONAL_SCOPE:
            known = ", ".join(OPTIONAL_SCOPE)
            raise ValueError(f"unknown scope name {name!r}; optional names are: {known}")
        if name not in scope:
            scope.append(name)
    return scope


def adapters_for_scope(scope: Sequence[str]):
    adapters = []
    if "federal" in scope:
        adapters.append(("federal_data_act", federal_data_act.run))
    if "indiana" in scope:
        adapters.append(("indiana_stack", indiana_stack.run))
    if "mexico" in scope:
        adapters.append(("mexico_slice", mexico_slice.run))
    if "california" in scope:
        adapters.append(("california", high_impact_slices.run_california))
    if "nyc" in scope:
        adapters.append(("nyc", high_impact_slices.run_nyc))
    if "chicago" in scope:
        adapters.append(("chicago", high_impact_slices.run_chicago))
    return adapters


def allowed_tax_regions(scope: Sequence[str]) -> set:
    regions = set()
    for name in scope:
        regions.update(SCOPE_TAX_REGIONS[name])
    return regions


def scope_description(scope: Sequence[str]) -> str:
    labels = [SCOPE_LABELS[name] for name in scope]
    return (
        "Agent-first, hash-chained public-spending project tracker (edits are detectable "
        "against a retained checkpoint) and neutral release-lag clock for this run's scope: "
        + ", ".join(labels)
        + "."
    )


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


def build_coverage_matrix(
    records: List[Dict[str, Any]],
    clocks: List[Dict[str, Any]],
    scope: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    by_region: Dict[str, Dict[str, Any]] = {}

    def ensure(region: str, name: str, level: str) -> Dict[str, Any]:
        if region not in by_region:
            by_region[region] = {
                "tax_region": region,
                "jurisdiction_name": name,
                "jurisdiction_level": level,
                "records_count": 0,
                "data_records_count": 0,
                "clock_events_count": 0,
                "observed_clock_events": 0,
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
        if r.get("record_type") != "jurisdiction_portal_probe":
            row["data_records_count"] += 1
        row["accessibility_modes"].add(r["transparency_accessibility"])
        for field in row["field_reported_counts"]:
            if is_reported(r.get(field)):
                row["field_reported_counts"][field] += 1

    for c in clocks:
        row = ensure(c["tax_region"], c["jurisdiction"], c["jurisdiction_level"])
        row["clock_events_count"] += 1
        row["accessibility_modes"].add(c["transparency_accessibility"])
        if c.get("status") != "client_request_failed":
            row["observed_clock_events"] += 1
            if c.get("machine_readable"):
                row["machine_readable_events"] += 1
        row["clock_status_counts"][c["status"]] += 1
        lag = c.get("lag_days")
        if isinstance(lag, int) and lag > 0:
            if row["max_lag_days"] is None or lag > row["max_lag_days"]:
                row["max_lag_days"] = lag

    incomplete = any(c.get("collection_complete") is False for c in clocks)
    allowed = allowed_tax_regions(scope) if scope is not None else None
    summary_rows = []
    for region in sorted(by_region.keys()):
        if allowed is not None and region not in allowed:
            continue
        row = by_region[region]
        rec_n = row["records_count"]
        data_rec_n = row["data_records_count"]
        clk_n = row["clock_events_count"]
        obs_clk_n = row["observed_clock_events"]
        field_pct = None if (incomplete or data_rec_n == 0) else {
            k: round((v / data_rec_n) * 100, 1)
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
                "machine_readable_share_pct": None if (incomplete or obs_clk_n == 0) else (
                    round((row["machine_readable_events"] / obs_clk_n) * 100, 1)
                ),
                "field_reported_counts": row["field_reported_counts"],
                "field_reported_pct": field_pct,
                "clock_status_counts": dict(row["clock_status_counts"]),
                "max_lag_days": None if incomplete else row["max_lag_days"],
            }
        )

    coverage = {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "jurisdictions_count": len(summary_rows),
        "total_records": len(records),
        "total_clock_events": len(clocks),
        "collection_complete": not incomplete,
        "all_sources_succeeded": not any(c.get("status") == "client_request_failed" for c in clocks),
        "rankings_suppressed": incomplete,
        "failed_sources": sorted(
            c["id"] for c in clocks if c.get("status") == "client_request_failed" and c.get("id")
        ),
        "jurisdictions": summary_rows,
    }
    if scope is not None:
        coverage["scope"] = list(scope)
    return coverage


def clock_status_enum() -> List[str]:
    schema_path = os.path.join(BASE, "schemas", "clock_event.schema.json")
    schema = json.load(open(schema_path, "r", encoding="utf-8"))
    return list(schema["properties"]["status"]["enum"])


def run_feed_paths(run_id: str) -> Dict[str, str]:
    prefix = f"out/runs/{run_id}"
    return {
        "records_jsonl": f"{prefix}/records.jsonl",
        "release_clock_jsonl": f"{prefix}/release_clock.jsonl",
        "coverage_matrix_json": f"{prefix}/coverage_matrix.json",
        "ledger_jsonl": f"{prefix}/ledger.jsonl",
        "checkpoint_json": f"{prefix}/checkpoint.json",
        "agent_manifest_json": f"{prefix}/agent-manifest.json",
        "llms_txt": f"{prefix}/llms.txt",
    }


def write_agent_manifest(
    out_dir: str,
    run_id: str,
    coverage: Dict[str, Any],
    scope: Optional[Sequence[str]] = None,
) -> None:
    feeds = run_feed_paths(run_id)
    run_scope = list(scope if scope is not None else coverage.get("scope") or [])
    manifest = {
        "name": "public-ledger-tracker",
        "version": "0.2.0",
        "description": scope_description(run_scope) if run_scope else (
            "Agent-first, hash-chained public-spending project tracker (edits are detectable "
            "against a retained checkpoint) and neutral release-lag clock."
        ),
        "run_id": run_id,
        "scope": run_scope,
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
        "feeds": feeds,
        "clock_statuses": clock_status_enum(),
        "jurisdictions_covered": [j["tax_region"] for j in coverage["jurisdictions"]],
    }
    with open(os.path.join(out_dir, "agent-manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)
        f.write("\n")


def write_llms_txt(
    out_dir: str,
    run_id: str,
    coverage: Dict[str, Any],
    scope: Optional[Sequence[str]] = None,
) -> None:
    feeds = run_feed_paths(run_id)
    statuses = ", ".join(f"'{status}'" for status in clock_status_enum())
    run_scope = list(scope if scope is not None else coverage.get("scope") or [])
    scope_text = ", ".join(run_scope) if run_scope else "not_reported"
    jurisdiction_text = ", ".join(j["tax_region"] for j in coverage["jurisdictions"]) or "none"
    lines = [
        "# Public Ledger Project & Release-Lag Tracker (Agent-First Guide)",
        "",
        "## Purpose",
        "Machine-readable, hash-chained public-spending records and neutral release-lag measurements for the sources requested in this run.",
        "",
        "## Quick Start for AI Agents",
        f"- Discovery manifest: {feeds['agent_manifest_json']}",
        f"- Project and portal records (JSONL): {feeds['records_jsonl']} (schema: schemas/record.schema.json)",
        f"- Release-lag clock events (JSONL): {feeds['release_clock_jsonl']} (schema: schemas/clock_event.schema.json)",
        f"- Per-jurisdiction coverage matrix: {feeds['coverage_matrix_json']}",
        f"- Per-run SHA-256 hash-chained log: {feeds['ledger_jsonl']} (schema: schemas/ledger_entry.schema.json)",
        f"- Merkle checkpoint: {feeds['checkpoint_json']}",
        "",
        "## Verification & Query Commands",
        "- Verify every snapshot hash, ledger link, and Merkle root: python3 verify.py",
        "- Verification detects edits relative to a retained checkpoint. It does not prove when a source published something.",
        "- Summary JSON: python3 query.py --summary-json",
        "- Filter events with status late (federal: first certification after the listed due date, not late publication): python3 query.py --late-only --limit 25",
        "- Filter by jurisdiction or tax region: python3 query.py --jurisdiction US-IN",
        "",
        "## Neutrality & Missing-Data Policy",
        "- Missing source fields are explicitly encoded as 'not_reported'.",
        f"- Statuses ({statuses}) record measured timing, labels, or this client's request outcome only, never intent.",
        "- Every record and clock event cites its source_url, snapshot_sha256, and ledger_index.",
        "",
        f"## Current Run ({run_id})",
        f"- Scope: {scope_text}",
        f"- Jurisdictions: {jurisdiction_text}",
        f"- Records: {coverage['total_records']} | Clock events: {coverage['total_clock_events']}",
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


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Run the default federal and Indiana sources. "
            "Add optional places with --include mexico|california|nyc|chicago."
        )
    )
    parser.add_argument(
        "--include",
        action="append",
        default=[],
        metavar="NAME",
        help="Also run an optional place: mexico, california, nyc, or chicago. Repeat to add more than one.",
    )
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    try:
        scope = parse_scope(args.include)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    t0 = time.time()
    print(f"[scope] {', '.join(scope)}")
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

    adapters = adapters_for_scope(scope)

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

    coverage = build_coverage_matrix(all_records, all_clocks, scope=scope)
    with open(coverage_path, "w", encoding="utf-8") as f:
        json.dump(coverage, f, indent=2)
        f.write("\n")

    os.rename(partial_dir, final_dir)
    ledger.relocate_run_dir(final_dir)
    out_dir = final_dir
    records_path = os.path.join(out_dir, "records.jsonl")
    clock_path = os.path.join(out_dir, "release_clock.jsonl")
    coverage_path = os.path.join(out_dir, "coverage_matrix.json")

    write_agent_manifest(out_dir, run_id, coverage, scope=scope)
    write_llms_txt(out_dir, run_id, coverage, scope=scope)

    artifacts = {}
    for name, path, rows in (
        ("records.jsonl", records_path, len(all_records)),
        ("release_clock.jsonl", clock_path, len(all_clocks)),
        ("coverage_matrix.json", coverage_path, None),
        ("agent-manifest.json", os.path.join(out_dir, "agent-manifest.json"), None),
        ("llms.txt", os.path.join(out_dir, "llms.txt"), None),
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
    with open(os.path.join(out_dir, "COMPLETE"), "w", encoding="utf-8") as f:
        f.write(run_id + "\n")
    with open(os.path.join(BASE, "out", "latest.json"), "w", encoding="utf-8") as f:
        json.dump({"run_id": run_id, "previous_checkpoint_sha256": previous_digest}, f, indent=2)
        f.write("\n")

    print(
        f"[done] scope={','.join(scope)} total_records={len(all_records)} total_clock_events={len(all_clocks)} "
        f"snapshots={checkpoint['snapshot_count']} merkle_root={checkpoint['merkle_root_sha256'][:16]}... "
        f"elapsed={time.time() - t0:.1f}s"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
