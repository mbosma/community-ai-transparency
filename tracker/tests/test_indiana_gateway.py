#!/usr/bin/env python3
"""Offline unit tests for the Indiana Gateway bulk-file parser."""
from __future__ import annotations

import datetime as dt
import hashlib
import os
import sys
import unittest
from typing import Any, Dict, List, Optional, Tuple

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from adapters.indiana_gateway import (  # noqa: E402
    DOWNLOAD_PAGE,
    UNITS,
    emit_from_parsed_file,
    filter_unit_rows,
    ingest_gateway,
    parse_pipe_table,
    row_matches_unit,
)
from tests.schema_helpers import validate_clock, validate_record  # noqa: E402

FIXTURES = os.path.join(BASE, "tests", "fixtures", "indiana_gateway")


class FakeLedger:
    def __init__(self) -> None:
        self.entries: List[Dict[str, Any]] = []

    def record_snapshot(
        self,
        name: str,
        raw: bytes,
        source_url: str,
        http_status: Optional[int],
        headers: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        sha = hashlib.sha256(raw).hexdigest()
        entry = {
            "source_url": source_url,
            "snapshot_sha256": sha,
            "ledger_index": len(self.entries),
            "observed_at": "2026-12-23T00:00:00+00:00",
            "http_status": http_status,
            "name": name,
        }
        self.entries.append(entry)
        return entry


class FailingClient:
    def download(self, dataset: str, file_option: str, unit_type: str, year: str) -> Tuple[bytes, Dict[str, str], Optional[int], Optional[str]]:
        return b"", {}, 503, "HTTP 503: Service Unavailable"

    def download_with_retry(self, dataset: str, file_option: str, unit_type: str, year: str) -> Tuple[bytes, Dict[str, str], Optional[int], Optional[str]]:
        return self.download(dataset, file_option, unit_type, year)


def _read(name: str) -> bytes:
    with open(os.path.join(FIXTURES, name), "rb") as handle:
        return handle.read()


class ParsePipeTableTests(unittest.TestCase):
    def test_parses_form4b_header_and_rows(self) -> None:
        columns, rows, err = parse_pipe_table(_read("form4b_2026_sample.txt"))
        self.assertIsNone(err)
        self.assertIn("cnty_cd", columns)
        self.assertIn("unit_code", columns)
        self.assertGreaterEqual(len(rows), 4)
        self.assertEqual(rows[0]["year"], "2026")

    def test_rejects_html_and_malformed_payloads(self) -> None:
        _, _, html_err = parse_pipe_table(b"<!DOCTYPE html><html><body>error</body></html>")
        self.assertIsNotNone(html_err)
        _, _, bad_err = parse_pipe_table(_read("malformed.txt"))
        self.assertIsNotNone(bad_err)
        _, _, empty_err = parse_pipe_table(b"")
        self.assertIsNotNone(empty_err)


class UnitFilterTests(unittest.TestCase):
    def test_matches_west_lafayette_and_tippecanoe_only(self) -> None:
        _, rows, err = parse_pipe_table(_read("form4b_2026_sample.txt"))
        self.assertIsNone(err)
        wl = filter_unit_rows(rows, UNITS["west_lafayette"])
        tc = filter_unit_rows(rows, UNITS["tippecanoe_county"])
        self.assertTrue(wl)
        self.assertTrue(tc)
        self.assertTrue(all(r["unit_name"] == "WEST LAFAYETTE CIVIL CITY" for r in wl))
        self.assertTrue(all(r["unit_name"] == "TIPPECANOE COUNTY" for r in tc))
        adams = [r for r in rows if r.get("cnty_cd") == "01"]
        self.assertTrue(adams)
        self.assertFalse(any(row_matches_unit(r, UNITS["tippecanoe_county"]) for r in adams))

    def test_debt_file_uses_county_cd_fk(self) -> None:
        _, rows, err = parse_pipe_table(_read("afr_debt_2025_sample.txt"))
        self.assertIsNone(err)
        wl = filter_unit_rows(rows, UNITS["west_lafayette"])
        tc = filter_unit_rows(rows, UNITS["tippecanoe_county"])
        self.assertGreaterEqual(len(wl), 1)
        self.assertEqual(len(tc), 1)
        self.assertEqual(tc[0]["debt_description"], "Fairgrounds EDIT Bond")
        self.assertTrue(any("Metro FiberNet" in r["debt_description"] for r in wl))


class EmitAndSchemaTests(unittest.TestCase):
    def _snap(self) -> Dict[str, Any]:
        return {
            "source_url": DOWNLOAD_PAGE,
            "snapshot_sha256": "a" * 64,
            "ledger_index": 0,
            "observed_at": "2026-12-23T00:00:00+00:00",
            "http_status": 200,
        }

    def test_form1_emits_schema_valid_west_lafayette_line_items(self) -> None:
        _, rows, err = parse_pipe_table(_read("form1_2026_city_sample.txt"))
        self.assertIsNone(err)
        spec = {
            "file_id": "budget_form1_2026_city",
            "dataset": "Budget Data",
            "file_option": "Line-Item Budget Estimate (Form 1)",
            "unit_type": "City/Town",
            "year": "2026",
            "kind": "budget_form1",
            "local_name": "form1_2026_city_sample.txt",
        }
        records, clocks = emit_from_parsed_file(spec, rows, self._snap(), None, today=dt.date(2026, 12, 23))
        self.assertTrue(records)
        self.assertTrue(clocks)
        titles = " ".join(r["title"] for r in records)
        self.assertIn("Police-Salaries-Full Time Reg", titles)
        capital = [r for r in records if r["record_type"] == "capital_project"]
        self.assertTrue(capital)
        self.assertEqual(capital[0]["tax_region"], "US-IN-WEST-LAFAYETTE")
        for record in records:
            self.assertEqual(validate_record(record), [])
            self.assertEqual(record["source_url"], DOWNLOAD_PAGE)
        for clock in clocks:
            self.assertEqual(validate_clock(clock), [])
            self.assertNotIn("intent", (clock.get("detail") or "").lower())

    def test_county_form1_and_afr_debt_records(self) -> None:
        _, form1_rows, err = parse_pipe_table(_read("form1_2026_county_sample.txt"))
        self.assertIsNone(err)
        spec1 = {
            "file_id": "budget_form1_2026_county",
            "dataset": "Budget Data",
            "file_option": "Line-Item Budget Estimate (Form 1)",
            "unit_type": "County",
            "year": "2026",
            "kind": "budget_form1",
            "local_name": "form1_2026_county_sample.txt",
        }
        records, clocks = emit_from_parsed_file(spec1, form1_rows, self._snap(), None, today=dt.date(2026, 12, 23))
        self.assertTrue(any("BRIDGES" in r["title"] for r in records))
        self.assertTrue(all(r["tax_region"] == "US-IN-TIPPECANOE" for r in records))
        for record in records:
            self.assertEqual(validate_record(record), [])
        for clock in clocks:
            self.assertEqual(validate_clock(clock), [])

        _, debt_rows, err = parse_pipe_table(_read("afr_debt_2025_sample.txt"))
        self.assertIsNone(err)
        specd = {
            "file_id": "afr_debt_2025_all",
            "dataset": "Annual Financial Reports",
            "file_option": "Debt",
            "unit_type": "All",
            "year": "2025",
            "kind": "afr_debt",
            "local_name": "afr_debt_2025_sample.txt",
        }
        debt_records, debt_clocks = emit_from_parsed_file(specd, debt_rows, self._snap(), None, today=dt.date(2026, 12, 23))
        regions = {r["tax_region"] for r in debt_records}
        self.assertEqual(regions, {"US-IN-WEST-LAFAYETTE", "US-IN-TIPPECANOE"})
        for record in debt_records:
            self.assertEqual(validate_record(record), [])
        for clock in debt_clocks:
            self.assertEqual(validate_clock(clock), [])

    def test_header_only_or_unrelated_rows_mark_units_absent(self) -> None:
        _, rows, err = parse_pipe_table(_read("afr_debt_2026_header_only.txt"))
        self.assertIsNone(err)
        spec = {
            "file_id": "afr_debt_2026_all",
            "dataset": "Annual Financial Reports",
            "file_option": "Debt",
            "unit_type": "All",
            "year": "2026",
            "kind": "afr_debt",
            "local_name": "afr_debt_2026_header_only.txt",
        }
        records, clocks = emit_from_parsed_file(spec, rows, self._snap(), None, today=dt.date(2026, 12, 23))
        self.assertEqual(records, [])
        unit_clocks = [c for c in clocks if c["tax_region"] in ("US-IN-WEST-LAFAYETTE", "US-IN-TIPPECANOE")]
        self.assertEqual(len(unit_clocks), 2)
        for clock in unit_clocks:
            self.assertEqual(validate_clock(clock), [])
            self.assertEqual(clock["status"], "observed")
            self.assertIsNone(clock["lag_days"])


class IngestGatewayTests(unittest.TestCase):
    def test_offline_fixture_ingest_emits_both_units(self) -> None:
        ledger = FakeLedger()
        records, clocks = ingest_gateway(ledger, local_dir=FIXTURES, today=dt.date(2026, 12, 23))
        self.assertTrue(records)
        self.assertTrue(clocks)
        regions = {r["tax_region"] for r in records}
        self.assertIn("US-IN-WEST-LAFAYETTE", regions)
        self.assertIn("US-IN-TIPPECANOE", regions)
        wl_general = [
            r
            for r in records
            if r["tax_region"] == "US-IN-WEST-LAFAYETTE" and "fund 0101 GENERAL" in r["title"]
        ]
        self.assertTrue(wl_general)
        self.assertEqual(wl_general[0]["original_budget"]["value"], 22790934.0)
        tc_general = [
            r
            for r in records
            if r["tax_region"] == "US-IN-TIPPECANOE" and "fund 0101 GENERAL" in r["title"]
        ]
        self.assertTrue(tc_general)
        self.assertEqual(tc_general[0]["original_budget"]["value"], 73572369.0)
        for record in records:
            self.assertEqual(validate_record(record), [], record.get("id"))
        for clock in clocks:
            self.assertEqual(validate_clock(clock), [], clock.get("id"))

    def test_http_failure_does_not_raise(self) -> None:
        ledger = FakeLedger()
        records, clocks = ingest_gateway(
            ledger,
            client=FailingClient(),
            today=dt.date(2026, 12, 23),
            files=(
                {
                    "file_id": "budget_form4b_2026_all",
                    "dataset": "Budget Data",
                    "file_option": "Budget Estimate - Financial Statement - Tax Rate (Form 4B)",
                    "unit_type": "All",
                    "year": "2026",
                    "kind": "budget_form4b",
                    "local_name": "form4b_2026_sample.txt",
                },
            ),
        )
        self.assertEqual(records, [])
        self.assertTrue(clocks)
        for clock in clocks:
            self.assertEqual(validate_clock(clock), [])
            self.assertEqual(clock["status"], "client_request_failed")
            self.assertIsNone(clock["lag_days"])
            self.assertEqual(clock["http_status"], 503)

    def test_malformed_local_file_does_not_raise(self) -> None:
        ledger = FakeLedger()
        records, clocks = ingest_gateway(
            ledger,
            local_dir=FIXTURES,
            today=dt.date(2026, 12, 23),
            files=(
                {
                    "file_id": "malformed",
                    "dataset": "Budget Data",
                    "file_option": "Line-Item Budget Estimate (Form 1)",
                    "unit_type": "City/Town",
                    "year": "2026",
                    "kind": "budget_form1",
                    "local_name": "malformed.txt",
                },
            ),
        )
        self.assertEqual(records, [])
        self.assertTrue(clocks)
        for clock in clocks:
            self.assertEqual(validate_clock(clock), [])


if __name__ == "__main__":
    unittest.main()
