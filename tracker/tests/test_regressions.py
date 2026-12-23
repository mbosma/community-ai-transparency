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

from adapters.clock_status import clock_invariant_errors  # noqa: E402
from adapters.common import fetch_raw, host_allowed  # noqa: E402
from adapters.federal_calendar import federal_holidays, in_weekend_or_holiday_window, is_non_business_day  # noqa: E402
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
            history_required=True,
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
        cert_clocks = [c for c in clocks if c.get("event_type") == "certification"]
        self.assertTrue(cert_clocks)
        for clock in cert_clocks:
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
        manifest_path = os.path.join(run_dir, "agent-manifest.json")
        llms_path = os.path.join(run_dir, "llms.txt")
        with open(manifest_path, "w", encoding="utf-8") as handle:
            json.dump({"run_id": run_id, "feeds": {"records_jsonl": f"out/runs/{run_id}/records.jsonl"}}, handle)
        with open(llms_path, "w", encoding="utf-8") as handle:
            handle.write("guide\n")
        artifacts = {
            "records.jsonl": ledger.record_artifact("records.jsonl", records_path, 1),
            "release_clock.jsonl": ledger.record_artifact("release_clock.jsonl", clock_path, 1),
            "coverage_matrix.json": ledger.record_artifact("coverage_matrix.json", coverage_path, None),
            "agent-manifest.json": ledger.record_artifact("agent-manifest.json", manifest_path, None),
            "llms.txt": ledger.record_artifact("llms.txt", llms_path, None),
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


def _history_fetch(history_mode: str):
    def fetch(url, body=None, headers=None, timeout=30, user_agent=None):
        if "submission_periods" in url:
            payload = {
                "available_periods": [
                    {
                        "submission_fiscal_year": 2026,
                        "submission_fiscal_quarter": quarter,
                        "is_quarter": True,
                        "certification_due_date": due,
                    }
                    for quarter, due in (
                        (1, "2026-02-18T00:00:00Z"),
                        (2, "2026-05-16T00:00:00Z"),
                        (3, "2026-08-15T00:00:00Z"),
                        (4, "2026-11-17T00:00:00Z"),
                    )
                ]
            }
            return json.dumps(payload).encode(), {}, 200, None
        if "publish_dates" in url:
            agency = {
                "toptier_code": "999",
                "agency_name": "Example Agency",
                "periods": [
                    {
                        "period": month,
                        "quarter": quarter,
                        "quarterly": True,
                        "submission_dates": {
                            "publication_date": "2026-01-10",
                            "certification_date": cert,
                        },
                    }
                    for quarter, month, cert in (
                        (1, 3, "2026-03-01"),
                        (2, 6, "2026-02-01"),
                        (3, 9, "2026-07-01"),
                        (4, 12, "2026-10-01"),
                    )
                ],
            }
            missing = {
                "toptier_code": "998",
                "agency_name": "Example Missing Agency",
                "periods": [
                    {
                        "period": month,
                        "quarter": quarter,
                        "quarterly": True,
                        "submission_dates": {},
                    }
                    for quarter, month in ((1, 3), (2, 6), (3, 9), (4, 12))
                ],
            }
            return _page([agency, missing], 1, 2, False), {}, 200, None
        if "submission_history" in url:
            if history_mode == "all_503":
                return b'{"error":"unavailable"}', {}, 503, "HTTP 503"
            if history_mode == "page2_503":
                if "page=1" in url or url.endswith("limit=50"):
                    # collect_paginated always appends page=
                    pass
                if "page=2" in url:
                    return b'{"error":"unavailable"}', {}, 503, "HTTP 503"
                return _page(
                    [{"publication_date": "2026-01-10", "certification_date": "2026-03-01"}],
                    1,
                    2,
                    True,
                ), {}, 200, None
            if history_mode == "empty":
                return _page([], 1, 0, False), {}, 200, None
            return _page(
                [{"publication_date": "2026-01-10", "certification_date": "2026-01-15"}],
                1,
                1,
                False,
            ), {}, 200, None
        if "/awards/" in url or url.endswith("/transactions/"):
            return b"{}", {}, 404, "HTTP 404"
        return b"{}", {}, 404, "HTTP 404"

    return fetch


class HistoryFailureRunTests(unittest.TestCase):
    def _no_date_count(self, mode: str) -> tuple:
        ledger = FakeLedger()
        _, clocks = run_federal(ledger, fetch=_history_fetch(mode))
        missing = [c for c in clocks if c["status"] == "no_date_recorded"]
        return len(missing), clocks

    def test_failed_histories_do_not_increase_no_date_recorded(self) -> None:
        baseline, _ = self._no_date_count("ok")
        self.assertGreater(baseline, 0)
        for mode in ("all_503", "page2_503", "empty"):
            count, clocks = self._no_date_count(mode)
            self.assertEqual(count, baseline, mode)
            affected = [
                c
                for c in clocks
                if c["entity"] == "Example Agency" and c["period"] == "FY2026-Q1"
            ]
            self.assertEqual(len(affected), 1)
            self.assertIn(affected[0]["status"], ("client_request_failed", "observed"))
            self.assertIsNone(affected[0]["lag_days"])
            self.assertNotEqual(affected[0]["status"], "no_date_recorded")
            self.assertNotIn("No certification_date recorded", affected[0]["detail"])


class AgentFileTests(unittest.TestCase):
    def test_manifest_paths_exist_and_statuses_match_schema(self) -> None:
        from run_mvp import clock_status_enum, write_agent_manifest, write_llms_txt

        run_id = "test-manifest-paths"
        run_dir = os.path.join(BASE, "out", "runs", run_id)
        if os.path.exists(run_dir):
            shutil.rmtree(run_dir)
        os.makedirs(run_dir)
        try:
            for name in (
                "records.jsonl",
                "release_clock.jsonl",
                "coverage_matrix.json",
                "ledger.jsonl",
                "checkpoint.json",
            ):
                with open(os.path.join(run_dir, name), "w", encoding="utf-8") as handle:
                    handle.write("{}\n")
            coverage = {
                "jurisdictions": [{"tax_region": "US-FED"}],
                "total_records": 1,
                "total_clock_events": 1,
            }
            write_agent_manifest(run_dir, run_id, coverage)
            write_llms_txt(run_dir, run_id, coverage)
            manifest = json.load(open(os.path.join(run_dir, "agent-manifest.json"), encoding="utf-8"))
            self.assertEqual(manifest["clock_statuses"], clock_status_enum())
            self.assertIn("undetermined", manifest["clock_statuses"])
            self.assertNotIn("merkle_root_sha256", json.dumps(manifest))
            for rel in list(manifest["feeds"].values()) + list(manifest["schemas"].values()):
                self.assertTrue(os.path.exists(os.path.join(BASE, rel)), rel)
            llms = open(os.path.join(run_dir, "llms.txt"), encoding="utf-8").read()
            for status in clock_status_enum():
                self.assertIn(status, llms)
            self.assertIn(f"out/runs/{run_id}/records.jsonl", llms)
        finally:
            shutil.rmtree(run_dir)

    def test_empty_or_deleted_agent_files_fail_verification(self) -> None:
        helper = VerifierAndHistoryTests()
        root = tempfile.mkdtemp()
        try:
            run_dir = helper._build_run(root, "run-agent")
            self.assertTrue(verify_all(root, run_dir=run_dir)["ok"])
            for name in ("agent-manifest.json", "llms.txt"):
                path = os.path.join(run_dir, name)
                original = open(path, encoding="utf-8").read()
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write("")
                self.assertFalse(verify_all(root, run_dir=run_dir)["ok"], name)
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write(original)
                os.remove(path)
                self.assertFalse(verify_all(root, run_dir=run_dir)["ok"], name)
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write(original)
                self.assertTrue(verify_all(root, run_dir=run_dir)["ok"], name)
        finally:
            shutil.rmtree(root)


class SnapshotIdentityTests(unittest.TestCase):
    def test_listing_rows_resolve_to_the_page_containing_the_agency(self) -> None:
        root = tempfile.mkdtemp()
        try:
            ledger = HashChainedLedger(root, run_dir=os.path.join(root, "run"))

            def fetch(url, body=None, headers=None, timeout=30, user_agent=None):
                if "submission_periods" in url:
                    payload = {
                        "available_periods": [
                            {
                                "submission_fiscal_year": 2026,
                                "submission_fiscal_quarter": quarter,
                                "is_quarter": True,
                                "certification_due_date": due,
                            }
                            for quarter, due in (
                                (1, "2026-02-18T00:00:00Z"),
                                (2, "2026-05-16T00:00:00Z"),
                                (3, "2026-08-15T00:00:00Z"),
                                (4, "2026-11-17T00:00:00Z"),
                            )
                        ]
                    }
                    return json.dumps(payload).encode(), {}, 200, None
                if "publish_dates" in url:
                    if "page=1" in url:
                        agency = {
                            "toptier_code": "901",
                            "agency_name": "Example Agency One",
                            "periods": [
                                {
                                    "period": 3,
                                    "quarter": 1,
                                    "quarterly": True,
                                    "submission_dates": {
                                        "publication_date": "2026-02-10T12:00:00+00:00",
                                        "certification_date": "2026-02-10T12:00:00+00:00",
                                    },
                                }
                            ],
                        }
                        return _page([agency], 1, 2, True), {}, 200, None
                    agency = {
                        "toptier_code": "902",
                        "agency_name": "Example Agency Two",
                        "periods": [
                            {
                                "period": 3,
                                "quarter": 1,
                                "quarterly": True,
                                "submission_dates": {
                                    "publication_date": "2026-02-11T12:00:00+00:00",
                                    "certification_date": "2026-02-11T12:00:00+00:00",
                                },
                            }
                        ],
                    }
                    return _page([agency], 2, 2, False), {}, 200, None
                if "/awards/" in url or url.endswith("/transactions/"):
                    return b"{}", {}, 404, "HTTP 404"
                return b"{}", {}, 404, "HTTP 404"

            _, clocks = run_federal(ledger, fetch=fetch)
            by_entity = {}
            for clock in clocks:
                if clock["period"] == "FY2026-Q1":
                    by_entity[clock["entity"]] = clock
            self.assertEqual(set(by_entity), {"Example Agency One", "Example Agency Two"})
            entries = [json.loads(line) for line in open(ledger.log_path, encoding="utf-8") if line.strip()]
            by_index = {entry["index"]: entry for entry in entries}
            for entity, clock in by_entity.items():
                entry = by_index[clock["ledger_index"]]
                self.assertEqual(entry["payload_sha256"], clock["snapshot_sha256"])
                payload = open(os.path.join(root, entry["snapshot_path"]), encoding="utf-8").read()
                self.assertIn(entity, payload)
                other = "Example Agency Two" if entity == "Example Agency One" else "Example Agency One"
                self.assertNotIn(other, payload)
        finally:
            shutil.rmtree(root)


class TimezoneCertificationTests(unittest.TestCase):
    def _status(self, due: str, cert: str) -> tuple:
        return classify_certification_event(due, cert, cert, today=dt.date(2026, 12, 23))

    def test_evening_eastern_filing_on_due_date_is_undetermined(self) -> None:
        for due, cert in (
            ("2026-02-18", "2026-02-19T02:00:00+00:00"),
            ("2026-08-15", "2026-08-16T02:00:00+00:00"),
        ):
            status, lag, detail = self._status(due, cert)
            self.assertEqual(status, "undetermined", cert)
            self.assertIsNone(lag)
            self.assertIn("opposite sides", detail)

    def test_clearly_late_and_on_time_in_standard_and_daylight_time(self) -> None:
        late_cases = (
            ("2026-02-18", "2026-02-20T18:00:00+00:00"),
            ("2026-05-16", "2026-05-19T18:00:00+00:00"),
        )
        on_time_cases = (
            ("2026-02-18", "2026-02-18T18:00:00+00:00"),
            ("2026-05-16", "2026-05-15T18:00:00+00:00"),
        )
        for due, cert in late_cases:
            status, lag, _ = self._status(due, cert)
            self.assertEqual(status, "late", cert)
            self.assertGreater(lag, 0)
        for due, cert in on_time_cases:
            status, lag, _ = self._status(due, cert)
            self.assertEqual(status, "on_time", cert)
            self.assertLessEqual(lag, 0)


class CalendarTests(unittest.TestCase):
    def test_new_years_day_observed_on_prior_december_31(self) -> None:
        self.assertIn(dt.date(2021, 12, 31), federal_holidays(2021))
        self.assertTrue(is_non_business_day(dt.date(2021, 12, 31)))


def _periods_payload():
    return {
        "available_periods": [
            {
                "submission_fiscal_year": 2026,
                "submission_fiscal_quarter": quarter,
                "is_quarter": True,
                "certification_due_date": due,
            }
            for quarter, due in (
                (1, "2026-02-18T00:00:00Z"),
                (2, "2026-05-16T00:00:00Z"),
                (3, "2026-08-15T00:00:00Z"),
                (4, "2026-11-17T00:00:00Z"),
            )
        ]
    }


def _agency(code, name, cert, quarter=1, month=3):
    return {
        "toptier_code": code,
        "agency_name": name,
        "periods": [
            {
                "period": month,
                "quarter": quarter,
                "quarterly": True,
                "submission_dates": {
                    "publication_date": cert,
                    "certification_date": cert,
                },
            }
        ],
    }


class UnreadHistoryTests(unittest.TestCase):
    def _run(self, fetch):
        return run_federal(FakeLedger(), fetch=fetch)[1]

    def test_single_certification_has_no_later_text(self) -> None:
        def fetch(url, body=None, headers=None, timeout=30, user_agent=None):
            if "submission_periods" in url:
                return json.dumps(_periods_payload()).encode(), {}, 200, None
            if "publish_dates" in url:
                return _page([_agency("901", "Example Agency", "2026-03-01T12:00:00+00:00")], 1, 1, False), {}, 200, None
            if "submission_history" in url:
                return _page(
                    [{"publication_date": "2026-03-01T12:00:00+00:00", "certification_date": "2026-03-01T12:00:00+00:00"}],
                    1,
                    1,
                    False,
                ), {}, 200, None
            return b"{}", {}, 404, "HTTP 404"

        clocks = [c for c in self._run(fetch) if c["period"] == "FY2026-Q1"]
        self.assertEqual(len(clocks), 1)
        self.assertEqual(clocks[0]["status"], "late")
        self.assertNotIn("Later certification", clocks[0]["detail"])
        self.assertEqual(clocks[0]["submission_count"], 1)

    def test_real_later_certification_keeps_later_text(self) -> None:
        def fetch(url, body=None, headers=None, timeout=30, user_agent=None):
            if "submission_periods" in url:
                return json.dumps(_periods_payload()).encode(), {}, 200, None
            if "publish_dates" in url:
                return _page([_agency("901", "Example Agency", "2026-03-01T12:00:00+00:00")], 1, 1, False), {}, 200, None
            if "submission_history" in url:
                return _page(
                    [
                        {"publication_date": "2026-01-10T12:00:00+00:00", "certification_date": "2026-01-10T12:00:00+00:00"},
                        {"publication_date": "2026-03-01T12:00:00+00:00", "certification_date": "2026-03-01T12:00:00+00:00"},
                    ],
                    1,
                    2,
                    False,
                ), {}, 200, None
            return b"{}", {}, 404, "HTTP 404"

        clocks = [c for c in self._run(fetch) if c["period"] == "FY2026-Q1"]
        self.assertEqual(clocks[0]["status"], "on_time")
        self.assertIn("Later certification recorded on 2026-03-01", clocks[0]["detail"])
        self.assertEqual(clocks[0]["first_certification_date"], "2026-01-10")

    def test_monday_evening_eastern_filing_after_saturday_due_date(self) -> None:
        status, lag, detail = classify_certification_event(
            "2026-05-16",
            "2026-05-19T01:00:00+00:00",
            "2026-05-19",
            today=dt.date(2026, 12, 23),
        )
        self.assertEqual(status, "undetermined")
        self.assertIsNone(lag)
        self.assertTrue(detail.endswith("on or before the next business day in UTC or Eastern time; lateness is not determined."))

    def test_failed_history_does_not_report_first_dates(self) -> None:
        def fetch(url, body=None, headers=None, timeout=30, user_agent=None):
            if "submission_periods" in url:
                return json.dumps(_periods_payload()).encode(), {}, 200, None
            if "publish_dates" in url:
                return _page([_agency("901", "Example Agency", "2026-03-01T12:00:00+00:00")], 1, 1, False), {}, 200, None
            if "submission_history" in url:
                return b'{"error":"unavailable"}', {}, 503, "HTTP 503"
            return b"{}", {}, 404, "HTTP 404"

        clock = [c for c in self._run(fetch) if c["period"] == "FY2026-Q1"][0]
        self.assertEqual(clock["status"], "client_request_failed")
        self.assertEqual(clock["first_certification_date"], "not_reported")
        self.assertEqual(clock["first_publication_date"], "not_reported")
        self.assertEqual(clock["actual_publish_date"], "not_reported")
        self.assertIsNone(clock["submission_count"])
        self.assertEqual(clock["latest_certification_date"], "2026-03-01")
        self.assertIn("publish_dates", clock["source_url"])
        self.assertIn("The latest dates shown come from the cited listing page; first dates are not reported.", clock["detail"])

    def test_incomplete_listing_does_not_report_first_dates(self) -> None:
        def fetch(url, body=None, headers=None, timeout=30, user_agent=None):
            if "submission_periods" in url:
                return json.dumps(_periods_payload()).encode(), {}, 200, None
            if "publish_dates" in url and "page=1" in url:
                return _page([_agency("901", "Example Agency", "2026-03-01T12:00:00+00:00")], 1, 2, True), {}, 200, None
            if "publish_dates" in url:
                return b'{"error":"unavailable"}', {}, 503, "HTTP 503"
            return b"{}", {}, 404, "HTTP 404"

        clock = [c for c in self._run(fetch) if c["period"] == "FY2026-Q1"][0]
        self.assertNotIn(clock["status"], ("late", "on_time"))
        self.assertEqual(clock["first_certification_date"], "not_reported")
        self.assertEqual(clock["actual_publish_date"], "not_reported")
        self.assertIsNone(clock["submission_count"])
        self.assertIn("publish_dates", clock["source_url"])

    def test_on_time_listing_without_history_has_null_count_and_lag(self) -> None:
        def fetch(url, body=None, headers=None, timeout=30, user_agent=None):
            if "submission_periods" in url:
                return json.dumps(_periods_payload()).encode(), {}, 200, None
            if "publish_dates" in url:
                return _page([_agency("901", "Example Agency", "2026-02-10T15:00:00+00:00")], 1, 1, False), {}, 200, None
            if "submission_history" in url:
                raise AssertionError("history should not be requested")
            return b"{}", {}, 404, "HTTP 404"

        clock = [c for c in self._run(fetch) if c["period"] == "FY2026-Q1"][0]
        self.assertEqual(clock["status"], "on_time")
        self.assertIsNone(clock["lag_days"])
        self.assertIsNone(clock["submission_count"])
        self.assertEqual(clock["first_certification_date"], "not_reported")
        self.assertEqual(clock["first_publication_date"], "not_reported")
        self.assertEqual(clock["actual_publish_date"], "not_reported")
        self.assertEqual(clock["latest_certification_date"], "2026-02-10")
        self.assertNotIn("First certification", clock["detail"])
        self.assertIn("Listed certification", clock["detail"])
        self.assertEqual(clock_invariant_errors(clock), [])

    def test_on_time_invariant_cases(self) -> None:
        valid = {
            "id": "example/on-time",
            "event_type": "certification",
            "expected_due_date": "2026-02-18",
            "actual_publish_date": "not_reported",
            "first_certification_date": "not_reported",
            "latest_certification_date": "2026-02-10",
            "lag_days": None,
            "status": "on_time",
            "collection_complete": True,
        }
        self.assertEqual(clock_invariant_errors(valid), [])
        late_latest = dict(valid, latest_certification_date="2026-02-19")
        self.assertTrue(clock_invariant_errors(late_latest))
        missing_latest = dict(valid, latest_certification_date="not_reported")
        self.assertTrue(clock_invariant_errors(missing_latest))
        incomplete = dict(valid, collection_complete=False)
        self.assertTrue(clock_invariant_errors(incomplete))


class FailedSourceVisibilityTests(unittest.TestCase):
    def _assert_failed_row(self, clock: Dict[str, Any]) -> None:
        from adapters.clock_status import clock_invariant_errors
        from tests.schema_helpers import validate_clock

        self.assertEqual(clock["status"], "client_request_failed")
        self.assertEqual(validate_clock(clock), [])
        self.assertEqual(clock_invariant_errors(clock), [])
        self.assertNotIn("HTTP None", clock.get("detail") or "")

    def test_data_hub_timeout_leaves_a_failed_row(self) -> None:
        from adapters.indiana_stack import run as run_indiana

        def fetch(url, body=None, headers=None, timeout=30, user_agent=None):
            if "hub.mph.in.gov" in url:
                return b'{"error":"timeout"}', {}, None, "timed out"
            return b"<html>2026</html>", {}, 200, None

        old = os.environ.get("TRACKER_GATEWAY_DIR")
        os.environ["TRACKER_GATEWAY_DIR"] = os.path.join(BASE, "tests", "fixtures", "indiana_gateway")
        try:
            _, clocks = run_indiana(FakeLedger(), fetch=fetch)
        finally:
            if old is None:
                os.environ.pop("TRACKER_GATEWAY_DIR", None)
            else:
                os.environ["TRACKER_GATEWAY_DIR"] = old
        rows = [c for c in clocks if c["id"] == "us-in/data-hub/probe"]
        self.assertEqual(len(rows), 1)
        self._assert_failed_row(rows[0])
        self.assertIn("did not complete", rows[0]["detail"])
        self.assertIsNone(rows[0]["machine_readable"])
        self.assertEqual(rows[0]["transparency_accessibility"], "client_fetch_failed")

    def test_failed_listing_and_award_leave_failed_rows(self) -> None:
        def listing_fetch(url, body=None, headers=None, timeout=30, user_agent=None):
            if "submission_periods" in url:
                return json.dumps(_periods_payload()).encode(), {}, 200, None
            if "publish_dates" in url:
                return b'{"error":"unavailable"}', {}, None, "timed out"
            return b"{}", {}, 404, "HTTP 404"

        _, clocks = run_federal(FakeLedger(), fetch=listing_fetch)
        listing = [c for c in clocks if c["id"] == "us-fed/data-act/publish-dates-listing"]
        self.assertEqual(len(listing), 1)
        self._assert_failed_row(listing[0])
        self.assertFalse(listing[0]["collection_complete"])
        self.assertTrue(listing[0]["snapshot_sha256"])

        def award_fetch(url, body=None, headers=None, timeout=30, user_agent=None):
            if "submission_periods" in url:
                return json.dumps(_periods_payload()).encode(), {}, 200, None
            if "publish_dates" in url:
                return _page([_agency("901", "Example Agency", "2026-02-10T15:00:00+00:00")], 1, 1, False), {}, 200, None
            if "/awards/" in url:
                return b'{"error":"unavailable"}', {}, None, "timed out"
            if url.endswith("/transactions/"):
                return b'{"results":[]}', {}, 200, None
            return b"{}", {}, 404, "HTTP 404"

        records, clocks = run_federal(FakeLedger(), fetch=award_fetch)
        award_rows = [c for c in clocks if c["id"].endswith("/probe")]
        self.assertEqual(len(award_rows), 2)
        for row in award_rows:
            self._assert_failed_row(row)
        self.assertEqual(records, [])

        from run_mvp import build_coverage_matrix

        coverage = build_coverage_matrix([], listing + award_rows)
        self.assertEqual(
            coverage["failed_sources"],
            sorted(c["id"] for c in listing + award_rows),
        )
        self.assertFalse(coverage["collection_complete"])

    def _federal(self, periods=200, page2=None, transactions=200):
        def fetch(url, body=None, headers=None, timeout=30, user_agent=None):
            bad = b'{"error":"unavailable"}'
            if "submission_periods" in url:
                return (json.dumps(_periods_payload()).encode(), {}, 200, None) if periods == 200 else (bad, {}, periods, "HTTP 500")
            if "publish_dates" in url:
                agency = [_agency("901", "Example Agency", "2026-02-10T15:00:00+00:00")]
                if page2 is None:
                    return _page(agency, 1, 1, False), {}, 200, None
                if "page=1" in url:
                    return _page(agency, 1, 2, True), {}, 200, None
                return bad, {}, page2, "HTTP 503"
            if "/awards/" in url:
                return b'{"total_obligation": 5}', {}, 200, None
            if url.endswith("/transactions/"):
                return (b'{"results":[]}', {}, 200, None) if transactions == 200 else (bad, {}, transactions, "HTTP 500")
            return b"{}", {}, 404, "HTTP 404"

        return run_federal(FakeLedger(), fetch=fetch)

    def test_partial_federal_failures_leave_failed_rows(self) -> None:
        cases = (
            (dict(periods=500), "us-fed/data-act/submission-periods", 1),
            (dict(page2=503), "us-fed/data-act/publish-dates-listing", 1),
            (dict(transactions=500), "/transactions-probe", 2),
        )
        for kwargs, id_part, expected in cases:
            records, clocks = self._federal(**kwargs)
            rows = [c for c in clocks if c["id"].endswith(id_part)]
            self.assertEqual(len(rows), expected, id_part)
            for row in rows:
                self._assert_failed_row(row)
            if "transactions" in kwargs:
                self.assertEqual(len(records), 2)
                for record in records:
                    self.assertNotIn("0 transactions", record["notes"])
                    self.assertEqual(record["initial_award_obligation"], "not_reported")
            else:
                self.assertFalse([c for c in clocks if c["status"] in ("late", "on_time")])
        records, clocks = self._federal()
        self.assertFalse([c for c in clocks if c["status"] == "client_request_failed"])
        self.assertIn("0 transactions", records[0]["notes"])

    def test_failed_indiana_pages_make_no_content_claims(self) -> None:
        from unittest import mock

        from adapters.indiana_stack import run as run_indiana

        for status, error in ((None, "timed out"), (403, "HTTP 403"), (500, "HTTP 500")):
            def fetch(url, body=None, headers=None, timeout=30, user_agent=None):
                return b"", {}, status, error

            with mock.patch("adapters.indiana_stack.ingest_gateway", return_value=([], [])):
                records, clocks = run_indiana(FakeLedger(), fetch=fetch)
            text = json.dumps([records, clocks])
            self.assertNotIn("0 archive document links", text)
            self.assertNotIn("2026 option present", text)
            self.assertNotIn("is an ASP.NET WebForms page", text)
            self.assertNotIn("linked", text)
            for clock in clocks:
                self._assert_failed_row(clock)
                self.assertIsNone(clock["machine_readable"])
            for record in records:
                self.assertIsNone(record["machine_readable"])

    def test_unread_gateway_file_makes_no_row_count_claims(self) -> None:
        spec = {
            "file_id": "budget_form4b_2026_all",
            "dataset": "Budget Data",
            "file_option": "Budget Estimate - Financial Statement - Tax Rate (Form 4B)",
            "unit_type": "All",
            "year": "2026",
            "kind": "budget_form4b",
        }
        cases = (
            (None, "timed out", None, "client_request_failed"),
            (503, "HTTP 503", None, "client_request_failed"),
            (200, None, "HTML page returned", "non_machine_readable"),
        )
        for http_status, fetch_error, parse_error, expected in cases:
            snap = FakeLedger().record_snapshot("x", b"", "https://gateway.ifionline.org/", http_status)
            records, clocks = emit_from_parsed_file(
                spec, [], snap, parse_error=parse_error, fetch_error=fetch_error
            )
            self.assertEqual(records, [])
            self.assertEqual(len(clocks), 3)
            for clock in clocks:
                self.assertEqual(clock["status"], expected)
                self.assertNotIn("0 matching rows", clock["detail"])
                self.assertNotIn("rows 0", clock["detail"])
                self.assertIn("could not be read from this request", clock["detail"])

    def test_form1_lines_from_two_departments_stay_distinct(self) -> None:
        from adapters.indiana_gateway import UNITS, _records_for_unit, _with_unique_ids

        unit = UNITS["tippecanoe_county"]
        snap = FakeLedger().record_snapshot("x", b"x", "https://gateway.ifionline.org/", 200)
        line = {"fund_cd": "0101", "fund_description": "SAMPLE", "item_ref_code": "1110", "item_description": "FULL TIME"}
        rows = [
            dict(line, department_description="DEPARTMENT A", item_approved_amt="200"),
            dict(line, department_description="DEPARTMENT B", item_approved_amt="100"),
            dict(line, department_description="DEPARTMENT B", item_approved_amt="50"),
        ]
        records = _with_unique_ids(_records_for_unit({"kind": "budget_form1", "year": "2026"}, unit, rows, snap))
        self.assertEqual(len({r["id"] for r in records}), 4)
        self.assertIn("DEPARTMENT A", records[1]["title"])
        self.assertIn("DEPARTMENT B", records[2]["title"])

    def test_failed_california_storage_check_is_not_an_absence(self) -> None:
        from adapters.high_impact_slices import build_ca_outputs

        rows = [{"FileName": "Vendor_FY25P11.csv", "UploadDate": "2026-08-01"}]
        snap = FakeLedger().record_snapshot("ca", b"x", "https://example.invalid/", 200)
        good = {"filename": "Vendor_FY25P12.csv", "url": "https://example.invalid/a", "http_status": 200}
        for status, error in ((None, "timed out"), (500, "HTTP 500")):
            bad = {"filename": "Vendor_FY26P01.csv", "url": "https://example.invalid/b", "http_status": status, "error": error}
            for hits in ([bad], [good, bad]):
                records, clocks = build_ca_outputs(rows, snap, {}, hits, snap)
                self.assertNotIn("No successor file", json.dumps(clocks))
                failed = [c for c in clocks if c["id"] == "us-ca/open-fiscal/storage-probe"]
                self.assertEqual(len(failed), 1)
                self._assert_failed_row(failed[0])
                self.assertNotIn("observed by HEAD: Vendor_FY25P11.csv", records[0]["notes"])
        records, clocks = build_ca_outputs(rows, snap, {}, [], snap)
        self.assertIn("No successor file", json.dumps(clocks))
        self.assertNotIn("observed by HEAD: Vendor_FY25P11.csv", records[0]["notes"])

    def test_failed_requests_do_not_lower_coverage_scores(self) -> None:
        from run_mvp import build_coverage_matrix

        def clock(cid, status, readable):
            return {
                "id": cid, "tax_region": "T", "jurisdiction": "T", "jurisdiction_level": "city",
                "transparency_accessibility": "api", "machine_readable": readable, "status": status, "lag_days": None,
            }

        probe = {
            "id": "p", "record_type": "jurisdiction_portal_probe", "tax_region": "T", "jurisdiction_name": "T",
            "jurisdiction_level": "city", "transparency_accessibility": "client_fetch_failed",
        }
        failed = clock("f", "client_request_failed", False)
        only_failed = build_coverage_matrix([probe], [failed])
        self.assertIsNone(only_failed["jurisdictions"][0]["machine_readable_share_pct"])
        self.assertIsNone(only_failed["jurisdictions"][0]["field_reported_pct"])
        self.assertFalse(only_failed["all_sources_succeeded"])
        mixed = build_coverage_matrix([], [failed, clock("ok", "observed", True)])
        self.assertEqual(mixed["jurisdictions"][0]["machine_readable_share_pct"], 100.0)

    def test_on_time_without_collection_flag_is_rejected(self) -> None:
        event = {
            "id": "example/on-time", "event_type": "certification", "expected_due_date": "2026-02-18",
            "actual_publish_date": "not_reported", "first_certification_date": "not_reported",
            "latest_certification_date": "2026-02-10", "lag_days": None, "status": "on_time",
        }
        self.assertTrue(clock_invariant_errors(event))
        self.assertTrue(clock_invariant_errors(dict(event, collection_complete=None)))


if __name__ == "__main__":
    unittest.main()
