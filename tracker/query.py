#!/usr/bin/env python3
"""Agent-first CLI and importable query interface for Public Ledger outputs."""
import argparse
import json
import os
import sys
from collections import Counter
from typing import Any, Dict, List, Optional

BASE = os.path.dirname(os.path.abspath(__file__))


def output_dir() -> str:
    latest = os.path.join(BASE, "out", "latest.json")
    if os.path.exists(latest):
        info = json.load(open(latest, "r", encoding="utf-8"))
        run_dir = os.path.join(BASE, "out", "runs", info["run_id"])
        if os.path.isdir(run_dir):
            return run_dir
    return os.path.join(BASE, "out")


OUT = output_dir()


def load_jsonl(filename: str) -> List[Dict[str, Any]]:
    path = os.path.join(OUT, filename)
    if not os.path.exists(path):
        return []
    return [json.loads(line) for line in open(path, "r", encoding="utf-8") if line.strip()]


def query_clock(
    late_only: bool = False,
    jurisdiction: Optional[str] = None,
    status: Optional[str] = None,
    limit: Optional[int] = None,
) -> List[Dict[str, Any]]:
    events = load_jsonl("release_clock.jsonl")
    if late_only:
        events = [e for e in events if e.get("status") == "late"]
    if status:
        events = [e for e in events if e.get("status") == status]
    if jurisdiction:
        q = jurisdiction.lower()
        events = [
            e
            for e in events
            if q in str(e.get("tax_region", "")).lower()
            or q in str(e.get("jurisdiction", "")).lower()
            or q in str(e.get("entity", "")).lower()
        ]
    events.sort(key=lambda e: (-(e.get("lag_days") or -1), e.get("entity", "")))
    if limit is not None:
        events = events[:limit]
    return events


def query_records(jurisdiction: Optional[str] = None, limit: Optional[int] = None) -> List[Dict[str, Any]]:
    recs = load_jsonl("records.jsonl")
    if jurisdiction:
        q = jurisdiction.lower()
        recs = [
            r
            for r in recs
            if q in str(r.get("tax_region", "")).lower()
            or q in str(r.get("jurisdiction_name", "")).lower()
            or q in str(r.get("title", "")).lower()
        ]
    if limit is not None:
        recs = recs[:limit]
    return recs


def build_summary() -> Dict[str, Any]:
    records = load_jsonl("records.jsonl")
    clocks = load_jsonl("release_clock.jsonl")
    ckpt = json.load(open(os.path.join(OUT, "checkpoint.json"), "r", encoding="utf-8"))
    coverage = json.load(open(os.path.join(OUT, "coverage_matrix.json"), "r", encoding="utf-8"))
    status_counts = Counter(c.get("status") for c in clocks)
    rankings_suppressed = bool(coverage.get("rankings_suppressed"))
    top_late = [] if rankings_suppressed else sorted(
        [c for c in clocks if c.get("status") == "late" and isinstance(c.get("lag_days"), int) and c["lag_days"] > 0],
        key=lambda c: -c["lag_days"],
    )[:10]
    return {
        "generated_at": ckpt.get("created_at"),
        "merkle_root_sha256": ckpt.get("merkle_root_sha256"),
        "snapshot_count": ckpt.get("snapshot_count"),
        "ledger_entry_count": ckpt.get("ledger_entry_count"),
        "total_records": len(records),
        "total_clock_events": len(clocks),
        "clock_status_counts": dict(status_counts),
        "top_lag_events": [
            {
                "tax_region": c["tax_region"],
                "entity": c["entity"],
                "period": c["period"],
                "status": c["status"],
                "lag_days": c["lag_days"],
                "actual_publish_date": c.get("actual_publish_date", "not_reported"),
                "event_type": c.get("event_type", "not_reported"),
                "expected_due_date": c.get("expected_due_date", "not_reported"),
                "first_certification_date": c.get("first_certification_date", "not_reported"),
            }
            for c in top_late
        ],
        "jurisdictions": coverage.get("jurisdictions", []),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Query Public Ledger records and release-lag clock events.")
    ap.add_argument("--late-only", action="store_true", help="Return only clock events with status late.")
    ap.add_argument("--jurisdiction", type=str, default=None, help="Filter by tax_region, jurisdiction, or entity substring.")
    ap.add_argument("--status", type=str, default=None, help="Filter clock events by exact status.")
    ap.add_argument("--records", action="store_true", help="Query project/portal records instead of clock events.")
    ap.add_argument("--verify", action="store_true", help="Verify local snapshot hashes, hash chain, feeds, and checkpoint.")
    ap.add_argument("--summary-json", action="store_true", help="Output compact JSON summary across all jurisdictions.")
    ap.add_argument("--limit", type=int, default=20, help="Max rows to print (default: 20).")
    args = ap.parse_args()

    if args.verify:
        from verify import verify_all
        res = verify_all(BASE)
        print(json.dumps(res, indent=2))
        return 0 if res["ok"] else 1

    if args.summary_json:
        print(json.dumps(build_summary(), indent=2))
        return 0

    if args.records:
        out = query_records(jurisdiction=args.jurisdiction, limit=args.limit)
    else:
        out = query_clock(late_only=args.late_only, jurisdiction=args.jurisdiction, status=args.status, limit=args.limit)

    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
