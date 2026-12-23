#!/usr/bin/env python3
"""Offline tests for fetch-failure, lag, certification, and clock invariants."""
from __future__ import annotations

import datetime as dt
import os
import sys
import unittest
from typing import Any, Dict, List, Optional, Tuple

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from adapters.clock_status import (  # noqa: E402
    clock_invariant_errors,
    compute_lag_days,
    fetch_failure_reason,
    status_from_dates,
)
from adapters.federal_data_act import classify_certification_event  # noqa: E402
from adapters.high_impact_slices import build_ca_outputs, parse_pointer_csv  # noqa: E402
from adapters.indiana_gateway import emit_from_parsed_file, ingest_gateway, parse_pipe_table  # noqa: E402
from tests.schema_helpers import validate_clock  # noqa: E402

FIXTURES = os.path.join(BASE, "tests", "fixtures", "indiana_gateway")
CA_FIXTURE = os.path.join(BASE, "tests", "fixtures", "ca_fiscal", "pointer_sample.csv")
DEBT_SPEC = {
    "file_id": "afr_debt_2025_all",
    "dataset": "Annual Financial Reports",
    "file_option": "Debt",
    "unit_type": "All",
    "year": "2025",
    "kind": "afr_debt",
    "local_name": "afr_debt_2025_sample.txt",
}


def _snap(status: Optional[int] = 200) -> Dict[str, Any]:
    return {
        "source_url": "https://gateway.ifionline.org/public/download.aspx",
        "snapshot_sha256": "c" * 64,
        "ledger_index": 0,
        "observed_at": "2026-12-23T00:00:00+00:00",
        "http_status": status,
    }


class FakeLedger:
    def __init__(self) -> None:
        self.n = 0

    def record_snapshot(self, name, raw, source_url, http_status, headers=None):
        entry = {
            "source_url": source_url,
            "snapshot_sha256": "d" * 64,
            "ledger_index": self.n,
            "observed_at": "2026-12-23T00:00:00+00:00",
            "http_status": http_status,
        }
        self.n += 1
        return entry


class ScriptedClient:
    def __init__(self, raw: bytes, status: Optional[int], err: Optional[str], headers: Optional[Dict[str, str]] = None):
        self.raw = raw
        self.status = status
        self.err = err
        self.headers = headers or {}

    def download_with_retry(self, dataset, file_option, unit_type, year):
        return self.raw, self.headers, self.status, self.err


def _assert_clocks(test: unittest.TestCase, clocks: List[Dict[str, Any]]) -> None:
    for clock in clocks:
        test.assertEqual(validate_clock(clock), [], clock.get("id"))
        test.assertEqual(clock_invariant_errors(clock), [], clock.get("id"))


class FetchFailureTests(unittest.TestCase):
    def _emit(self, status, err, raw, headers=None, parse_error=None, rows=None):
        clocks_rows = rows if rows is not None else []
        return emit_from_parsed_file(
            DEBT_SPEC,
            clocks_rows,
            _snap(status),
            parse_error,
            today=dt.date(2026, 12, 23),
            last_modified=None,
            fetch_error=err,
            raw=raw,
            headers=headers or {},
        )

    def test_no_http_response_is_client_failure_without_lag(self) -> None:
        records, clocks = self._emit(None, "URLError: timed out", b"", parse_error="header is not pipe-delimited")
        self.assertEqual(records, [])
        self.assertTrue(clocks)
        for clock in clocks:
            self.assertEqual(clock["status"], "client_request_failed")
            self.assertEqual(clock["transparency_accessibility"], "client_fetch_failed")
            self.assertIsNone(clock["lag_days"])
            self.assertIn("timed out", clock["detail"])
        _assert_clocks(self, clocks)

    def test_timeout_ingest_records_error_text(self) -> None:
        ledger = FakeLedger()
        records, clocks = ingest_gateway(
            ledger,
            client=ScriptedClient(b"", None, "TimeoutError: timed out"),
            today=dt.date(2026, 12, 23),
            files=(DEBT_SPEC,),
        )
        self.assertEqual(records, [])
        self.assertEqual(len(clocks), 3)
        for clock in clocks:
            self.assertEqual(clock["status"], "client_request_failed")
            self.assertIsNone(clock["lag_days"])
            self.assertIn("TimeoutError", clock["detail"])
        _assert_clocks(self, clocks)

    def test_non_200_is_client_failure(self) -> None:
        records, clocks = self._emit(503, "HTTP 503: Service Unavailable", b"unavailable")
        self.assertEqual(records, [])
        for clock in clocks:
            self.assertEqual(clock["status"], "client_request_failed")
            self.assertIsNone(clock["lag_days"])
        _assert_clocks(self, clocks)

    def test_empty_body_is_client_failure(self) -> None:
        self.assertEqual(fetch_failure_reason(200, None, b"", {}), "empty body")
        records, clocks = self._emit(200, None, b"")
        for clock in clocks:
            self.assertEqual(clock["status"], "client_request_failed")
            self.assertIsNone(clock["lag_days"])
        _assert_clocks(self, clocks)

    def test_truncated_body_is_client_failure(self) -> None:
        raw = b"year|cnty_description|county_cd_fk\n2025|Sample County|79"
        reason = fetch_failure_reason(200, None, raw, {"Content-Length": "800"})
        self.assertIn("incomplete body", reason or "")
        records, clocks = self._emit(200, None, raw, headers={"Content-Length": "800"})
        for clock in clocks:
            self.assertEqual(clock["status"], "client_request_failed")
            self.assertIsNone(clock["lag_days"])
            self.assertIn("incomplete body", clock["detail"])
        _assert_clocks(self, clocks)

    def test_html_with_200_is_non_machine_readable_without_lag(self) -> None:
        raw = b"<!DOCTYPE html><html><body>download form</body></html>"
        _, _, parse_error = parse_pipe_table(raw)
        self.assertIsNotNone(parse_error)
        records, clocks = self._emit(200, None, raw, parse_error=parse_error)
        self.assertEqual(records, [])
        for clock in clocks:
            self.assertEqual(clock["status"], "non_machine_readable")
            self.assertIsNone(clock["lag_days"])
        _assert_clocks(self, clocks)


class DateAndScheduleTests(unittest.TestCase):
    def test_present_file_with_no_publish_date_is_observed(self) -> None:
        with open(os.path.join(FIXTURES, "afr_debt_2025_sample.txt"), "rb") as handle:
            _, rows, err = parse_pipe_table(handle.read())
        self.assertIsNone(err)
        records, clocks = emit_from_parsed_file(
            DEBT_SPEC, rows, _snap(200), None, today=dt.date(2026, 12, 23), last_modified=None, raw=b"year|x\n", headers={}
        )
        self.assertTrue(records)
        for clock in clocks:
            self.assertEqual(clock["status"], "observed")
            self.assertIsNone(clock["lag_days"])
            self.assertEqual(clock["actual_publish_date"], "not_reported")
        _assert_clocks(self, clocks)

    def test_missing_due_date_does_not_yield_on_time(self) -> None:
        status, lag = status_from_dates("not_reported", "2026-02-13")
        self.assertEqual(status, "observed")
        self.assertIsNone(lag)
        fed_status, fed_lag, _ = classify_certification_event("not_reported", "2026-02-13", "2026-02-13", today=dt.date(2026, 12, 23))
        self.assertEqual(fed_status, "observed")
        self.assertIsNone(fed_lag)

    def test_missing_certification_before_and_after_due_date(self) -> None:
        before, lag_b, _ = classify_certification_event("2026-12-31", "not_reported", "not_reported", today=dt.date(2026, 12, 23))
        after, lag_a, detail = classify_certification_event("2026-02-18", "not_reported", "not_reported", today=dt.date(2026, 12, 23))
        self.assertEqual(before, "observed")
        self.assertIsNone(lag_b)
        self.assertEqual(after, "no_date_recorded")
        self.assertIsNone(lag_a)
        self.assertIn("API response", detail)

    def test_old_dataset_without_schedule_is_observed_and_lag_null(self) -> None:
        with open(CA_FIXTURE, "rb") as handle:
            rows = parse_pointer_csv(handle.read())
        snap = _snap(200)
        _, clocks = build_ca_outputs(rows, snap, {"Last-Modified": "Sat, 01 Aug 2026 17:37:19 GMT"}, [], snap)
        for clock in clocks:
            self.assertEqual(clock["status"], "observed")
            self.assertIsNone(clock["lag_days"])
            self.assertEqual(clock["expected_due_date"], "not_reported")
        _assert_clocks(self, clocks)

    def test_lag_only_when_both_dates_exist(self) -> None:
        self.assertIsNone(compute_lag_days("2026-02-18", "not_reported"))
        self.assertIsNone(compute_lag_days("not_reported", "2026-02-13"))
        self.assertEqual(compute_lag_days("2026-02-18", "2026-02-13"), -5)
        status, lag = status_from_dates("2026-02-18", "2026-02-20")
        self.assertEqual((status, lag), ("late", 2))


class InvariantTests(unittest.TestCase):
    def test_fixture_clocks_obey_lag_and_status_invariants(self) -> None:
        ledger = FakeLedger()
        _, clocks = ingest_gateway(ledger, local_dir=FIXTURES, today=dt.date(2026, 12, 23))
        self.assertTrue(clocks)
        _assert_clocks(self, clocks)
        for clock in clocks:
            self.assertNotEqual(clock["status"], "never_published")
            self.assertNotEqual(clock["status"], "stale_file")
            self.assertNotEqual(clock.get("transparency_accessibility"), "blocked_or_broken")

    def test_clock_invariant_helper_rejects_on_time_without_dates(self) -> None:
        bad = {
            "id": "example",
            "expected_due_date": "not_reported",
            "actual_publish_date": "not_reported",
            "lag_days": None,
            "status": "on_time",
            "transparency_accessibility": "api",
        }
        self.assertTrue(clock_invariant_errors(bad))


if __name__ == "__main__":
    unittest.main()
