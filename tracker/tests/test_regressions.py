#!/usr/bin/env python3
"""Offline regression tests for certification dates, collections, verifier, and runs."""
from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import sys
import tempfile
import unittest

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from adapters.common import fetch_raw, host_allowed  # noqa: E402
from adapters.federal_calendar import in_weekend_or_holiday_window  # noqa: E402
from adapters.federal_data_act import (  # noqa: E402
    classify_certification_event,
    collect_paginated,
    run as run_federal,
    select_quarter_period,
)
from adapters.indiana_gateway import (  # noqa: E402
    emit_from_parsed_file,
    parse_pipe_table,
    validate_gateway_table,
)
from ledger import HashChainedLedger  # noqa: E402
from verify import verify_all  # noqa: E402


class FakeLedger:
    def __init__(self) -> None:
        self.n = 0

    def record_snapshot(self, name, raw, source_url, http_status, headers=None):
        self.n += 1
        import hashlib

        sha = hashlib.sha256(raw or b"").hexdigest()
        return {
            "source_url": source_url,
            "snapshot_sha256": sha,
            "ledger_index": self.n,
            "observed_at": "2026-12-23T00:00:00+00:00",
            "http_status": http_status,
        }


def _page(results, page, total, has_next):
    return json.dumps(
        {
            "page_metadata": {"page": page, "total": total, "hasNext": has_next, "limit": 10},
            "results": results,
        }
    ).encode("utf-8")


class FederalDateTests(unittest.TestCase):
    def test_first_certification_on_time_after_later_resubmission(self) -> None:
        status, lag, detail = classify_certification_event(
            "2026-02-18",
            "2026-01-28",
            "2026-05-15",
            today=dt.date(2026, 12, 23),
        )
        self.assertEqual(status, "on_time")
        self.assertLessEqual(lag, 0)
        self.assertIn("Later certification", detail)

    def test_history_failure_is_never_late(self) -> None:
        status, lag, _ = classify_certification_event(
            "2026-02-18",
            "2026-05-15",
            "2026-05-15",
            today=dt.date(2026, 12, 23),
            history_complete=False,
            history_error="HTTP 503",
        )
        self.assertEqual(status, "client_request_failed")
        self.assertIsNone(lag)

    def test_weekend_due_date_window_is_undetermined(self) -> None:
        due = dt.date(2026, 5, 16)
        first = dt.date(2026, 5, 18)
        self.assertTrue(in_weekend_or_holiday_window(due, first))
        status, lag, detail = classify_certification_event(
            "2026-05-16",
            "2026-05-18",
            "2026-05-18",
            today=dt.date(2026, 12, 23),
        )
        self.assertEqual(status, "undetermined")
        self.assertIsNone(lag)
        self.assertIn("weekend or federal-holiday", detail)

    def test_quarter_selection_ignores_input_order(self) -> None:
        monthly = {"period": 3, "quarter": 1, "quarterly": False, "submission_dates": {"certification_date": "2026-03-01"}}
        quarterly = {"period": 3, "quarter": 1, "quarterly": True, "submission_dates": {"certification_date": "2026-02-13"}}
        a = select_quarter_period([monthly, quarterly], 1)
        b = select_quarter_period([quarterly, monthly], 1)
        self.assertEqual(a, quarterly)
        self.assertEqual(b, quarterly)

    def test_incomplete_pagination_suppresses_late_status(self) -> None:
        calls = {"n": 0}

        def fetch(url, body=None, headers=None, timeout=30, user_agent=None):
            if "submission_periods" in url:
                payload = {
                    "available_periods": [
                        {
                            "submission_fiscal_year": 2026,
                            "submission_fiscal_quarter": 1,
                            "is_quarter": True,
                            "certification_due_date": "2026-02-18T00:00:00Z",
                        }
                    ]
                }
                return json.dumps(payload).encode(), {}, 200, None
            if "publish_dates" in url:
                calls["n"] += 1
                if calls["n"] == 1:
                    agency = {
                        "toptier_code": "999",
                        "agency_name": "Example Agency",
                        "periods": [
                            {
                                "period": 3,
                                "quarter": 1,
                                "quarterly": True,
                                "submission_dates": {
                                    "publication_date": "2026-03-01",
                                    "certification_date": "2026-03-01",
                                },
                            }
                        ],
                    }
                    return _page([agency], 1, 2, True), {}, 200, None
                return b'{"error":"unavailable"}', {}, 503, "HTTP 503"
            if "/awards/" in url or url.endswith("/transactions/"):
                return b"{}", {}, 404, "HTTP 404"
            return b"{}", {}, 404, "HTTP 404"

        ledger = FakeLedger()
        _, clocks = run_federal(ledger, fetch=fetch)
        self.assertTrue(clocks)
        for clock in clocks:
            self.assertNotIn(clock["status"], ("late", "on_time"))
            self.assertIsNone(clock["lag_days"])
            self.assertFalse(clock["collection_complete"])

    def test_repeated_page_and_changed_total_mark_incomplete(self) -> None:
        ledger = FakeLedger()

        def repeated(url, timeout=30):
            return _page([{"id": 1}], 1, 2, True), {}, 200, None

        result = collect_paginated(repeated, "https://api.usaspending.gov/api/v2/example/?limit=1", ledger, "rep")
        self.assertFalse(result["complete"])
        self.assertIn("repeated page", result["error"])

        state = {"n": 0}

        def changed(url, timeout=30):
            state["n"] += 1
            if state["n"] == 1:
                return _page([{"id": 1}], 1, 2, True), {}, 200, None
            return _page([{"id": 2}], 2, 3, False), {}, 200, None

        result = collect_paginated(changed, "https://api.usaspending.gov/api/v2/example/?limit=1", ledger, "chg")
        self.assertFalse(result["complete"])
        self.assertIn("total changed", result["error"])


class GatewayRuleTests(unittest.TestCase):
    def test_last_modified_does_not_change_unit_status(self) -> None:
        raw = (
            b"year|cnty_cd|unit_code|fund_cd|Total budget estimate_adopted\n"
            b"2026|79|0302|0101|10\n"
        )
        _, rows, err = parse_pipe_table(raw)
        self.assertIsNone(err)
        spec = {
            "file_id": "budget_form4b_2026_all",
            "dataset": "Budget Data",
            "file_option": "Form 4B",
            "unit_type": "All",
            "year": "2026",
            "kind": "budget_form4b",
        }
        snap = {
            "source_url": "https://gateway.ifionline.org/public/download.aspx",
            "snapshot_sha256": "a" * 64,
            "ledger_index": 0,
            "observed_at": "2026-12-23T00:00:00+00:00",
            "http_status": 200,
        }
        _, clocks_a = emit_from_parsed_file(spec, rows, snap, None, last_modified="Wed, 01 Jan 2020 00:00:00 GMT")
        _, clocks_b = emit_from_parsed_file(spec, rows, snap, None, last_modified="Tue, 01 Dec 2026 00:00:00 GMT")
        self.assertEqual([c["status"] for c in clocks_a], [c["status"] for c in clocks_b])
        for clock in clocks_a + clocks_b:
            self.assertNotIn(clock["status"], ("late", "on_time"))
            self.assertEqual(clock["expected_due_date"], "not_reported")
            self.assertIsNone(clock["lag_days"])

    def test_year_mismatch_and_blank_approved_amount(self) -> None:
        columns = ["year", "cnty_cd", "unit_code", "item_approved_amt", "item_description", "item_amt"]
        rows = [
            {"year": "2025", "cnty_cd": "79", "unit_code": "0302", "item_approved_amt": "9", "item_description": "Old", "item_amt": "9"},
            {"year": "2026", "cnty_cd": "79", "unit_code": "0302", "item_approved_amt": "", "item_description": "Blank", "item_amt": "50"},
        ]
        kept, err = validate_gateway_table("budget_form1", columns, rows, "2026")
        self.assertIsNone(err)
        self.assertEqual(len(kept), 1)
        spec = {
            "file_id": "budget_form1_2026_city",
            "dataset": "Budget Data",
            "file_option": "Form 1",
            "unit_type": "City/Town",
            "year": "2026",
            "kind": "budget_form1",
        }
        snap = {
            "source_url": "https://gateway.ifionline.org/public/download.aspx",
            "snapshot_sha256": "b" * 64,
            "ledger_index": 1,
            "observed_at": "2026-12-23T00:00:00+00:00",
            "http_status": 200,
        }
        records, _ = emit_from_parsed_file(spec, kept, snap, None)
        blank = [r for r in records if r["title"].endswith("Blank")]
        self.assertTrue(blank)
        self.assertEqual(blank[0]["current_budget"], "not_reported")

    def test_column_count_mismatch_is_rejected(self) -> None:
        raw = b"year|cnty_cd|unit_code|amount\n2026|79|0302\n"
        _, rows, err = parse_pipe_table(raw)
        self.assertIsNotNone(err)
        self.assertEqual(rows, [])


class FetchRuleTests(unittest.TestCase):
    def test_disallowed_host_and_http_are_rejected(self) -> None:
        self.assertFalse(host_allowed("http://api.usaspending.gov/"))
        self.assertFalse(host_allowed("https://example.com/"))
        raw, _, status, err = fetch_raw("https://example.com/")
        self.assertIsNone(status)
        self.assertIn("allow-list", err or "")
        self.assertIn(b"DisallowedURL", raw)


class VerifierAndHistoryTests(unittest.TestCase):
    def _build_run(self, root: str, run_id: str) -> str:
        run_dir = os.path.join(root, "out", "runs", run_id)
        os.makedirs(os.path.join(root, "schemas"), exist_ok=True)
        for name in ("record.schema.json", "clock_event.schema.json", "ledger_entry.schema.json"):
            shutil.copy(os.path.join(BASE, "schemas", name), os.path.join(root, "schemas", name))
        ledger = HashChainedLedger(root, run_dir=run_dir)
        snap = ledger.record_snapshot("example", b"payload", "https://api.usaspending.gov/example", 200, {})
        record = {
            "id": "example/record",
            "snapshot_sha256": snap["snapshot_sha256"],
            "ledger_index": snap["ledger_index"],
        }
        clock = {
            "id": "example/clock",
            "expected_due_date": "2026-02-18",
            "actual_publish_date": "2026-02-13",
            "first_certification_date": "2026-02-13",
            "event_type": "certification",
            "lag_days": -5,
            "status": "on_time",
            "snapshot_sha256": snap["snapshot_sha256"],
            "ledger_index": snap["ledger_index"],
            "collection_complete": True,
        }
        records_path = os.path.join(run_dir, "records.jsonl")
        clock_path = os.path.join(run_dir, "release_clock.jsonl")
        coverage_path = os.path.join(run_dir, "coverage_matrix.json")
        with open(records_path, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")
        with open(clock_path, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(clock) + "\n")
        with open(coverage_path, "w", encoding="utf-8") as handle:
            json.dump({"ok": True}, handle)
        artifacts = {
            "records.jsonl": ledger.record_artifact("records.jsonl", records_path, 1),
            "release_clock.jsonl": ledger.record_artifact("release_clock.jsonl", clock_path, 1),
            "coverage_matrix.json": ledger.record_artifact("coverage_matrix.json", coverage_path, None),
            "record.schema.json": ledger.record_artifact("record.schema.json", os.path.join(root, "schemas", "record.schema.json")),
            "clock_event.schema.json": ledger.record_artifact("clock_event.schema.json", os.path.join(root, "schemas", "clock_event.schema.json")),
            "ledger_entry.schema.json": ledger.record_artifact("ledger_entry.schema.json", os.path.join(root, "schemas", "ledger_entry.schema.json")),
        }
        ledger.write_checkpoint(artifacts=artifacts, run_id=run_id)
        return run_dir

    def test_clean_run_verifies_and_tamper_cases_fail(self) -> None:
        root = tempfile.mkdtemp()
        try:
            run_dir = self._build_run(root, "run-a")
            clean = verify_all(root, run_dir=run_dir)
            self.assertTrue(clean["ok"], clean["errors"])

            clock_path = os.path.join(run_dir, "release_clock.jsonl")
            original_clock = open(clock_path, encoding="utf-8").read()
            clock = json.loads(original_clock)
            clock["lag_days"] = 999
            clock["status"] = "late"
            with open(clock_path, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(clock) + "\n")
            self.assertFalse(verify_all(root, run_dir=run_dir)["ok"])
            with open(clock_path, "w", encoding="utf-8") as handle:
                handle.write(original_clock)

            clock = json.loads(original_clock)
            clock["ledger_index"] = 999
            with open(clock_path, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(clock) + "\n")
            self.assertFalse(verify_all(root, run_dir=run_dir)["ok"])
            with open(clock_path, "w", encoding="utf-8") as handle:
                handle.write(original_clock)

            with open(os.path.join(run_dir, "records.jsonl"), "w", encoding="utf-8") as handle:
                handle.write("")
            with open(clock_path, "w", encoding="utf-8") as handle:
                handle.write("")
            self.assertFalse(verify_all(root, run_dir=run_dir)["ok"])
        finally:
            shutil.rmtree(root)

    def test_removed_row_and_swapped_hash_fail(self) -> None:
        root = tempfile.mkdtemp()
        try:
            run_dir = self._build_run(root, "run-b")
            records_path = os.path.join(run_dir, "records.jsonl")
            with open(records_path, "w", encoding="utf-8") as handle:
                handle.write("")
            self.assertFalse(verify_all(root, run_dir=run_dir)["ok"])

            run_dir = self._build_run(root, "run-c")
            ledger_path = os.path.join(run_dir, "ledger.jsonl")
            lines = open(ledger_path, encoding="utf-8").read().splitlines()
            entry = json.loads(lines[0])
            entry["payload_sha256"] = "c" * 64
            lines[0] = json.dumps(entry, sort_keys=True)
            with open(ledger_path, "w", encoding="utf-8") as handle:
                handle.write("\n".join(lines) + "\n")
            self.assertFalse(verify_all(root, run_dir=run_dir)["ok"])
        finally:
            shutil.rmtree(root)

    def test_two_runs_and_interrupted_third_keep_history(self) -> None:
        root = tempfile.mkdtemp()
        try:
            first = self._build_run(root, "run-1")
            second = self._build_run(root, "run-2")
            self.assertTrue(os.path.exists(os.path.join(first, "checkpoint.json")))
            self.assertTrue(os.path.exists(os.path.join(second, "checkpoint.json")))
            partial = os.path.join(root, "out", "runs", ".partial-run-3")
            os.makedirs(partial)
            with open(os.path.join(partial, "ledger.jsonl"), "w", encoding="utf-8") as handle:
                handle.write("{}\n")
            self.assertTrue(os.path.isdir(first))
            self.assertTrue(os.path.isdir(second))
            self.assertFalse(os.path.exists(os.path.join(root, "out", "runs", "run-3", "COMPLETE")))
            self.assertTrue(verify_all(root, run_dir=first)["ok"])
            self.assertTrue(verify_all(root, run_dir=second)["ok"])
        finally:
            shutil.rmtree(root)


if __name__ == "__main__":
    unittest.main()
