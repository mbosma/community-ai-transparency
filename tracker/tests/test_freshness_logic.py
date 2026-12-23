#!/usr/bin/env python3
"""Offline tests for California pointer/file freshness and NYC fms_data_date handling."""
from __future__ import annotations

import json
import os
import sys
import unittest
from typing import Dict, Optional, Tuple

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from adapters.high_impact_slices import (  # noqa: E402
    build_ca_outputs,
    build_nyc_outputs,
    parse_pointer_csv,
    probe_storage_files,
    successor_vendor_filenames,
)
from tests.schema_helpers import validate_clock, validate_record  # noqa: E402

CA_FIXTURE = os.path.join(BASE, "tests", "fixtures", "ca_fiscal", "pointer_sample.csv")
NYC_MAY = os.path.join(BASE, "tests", "fixtures", "nyc", "period_202605.json")
NYC_SEP = os.path.join(BASE, "tests", "fixtures", "nyc", "period_202609.json")


def _snap(n: int = 0) -> Dict[str, object]:
    return {
        "source_url": "https://example.test/source",
        "snapshot_sha256": "b" * 64,
        "ledger_index": n,
        "observed_at": "2026-12-23T00:00:00+00:00",
        "http_status": 200,
    }


class CaliforniaFreshnessTests(unittest.TestCase):
    def test_successor_names_follow_fy_period(self) -> None:
        names = successor_vendor_filenames("Vendor_FY25P11.csv", limit=4)
        self.assertEqual(
            names,
            [
                "Vendor_FY25P12.csv",
                "Vendor_FY26P01.csv",
                "Vendor_FY26P02.csv",
                "Vendor_FY26P03.csv",
            ],
        )

    def test_index_and_newest_file_are_separate_and_not_stale_from_index(self) -> None:
        with open(CA_FIXTURE, "rb") as handle:
            rows = parse_pointer_csv(handle.read())
        self.assertEqual(rows[0]["FileName"], "Vendor_FY25P11.csv")
        self.assertEqual(rows[0]["UploadDate"], "2026-08-01")

        def fake_head(url: str) -> Tuple[Dict[str, str], Optional[int], Optional[str]]:
            if url.endswith("Vendor_FY25P12.csv") or url.endswith("Vendor_FY26P01.csv") or url.endswith(
                "Vendor_FY26P02.csv"
            ) or url.endswith("Vendor_FY26P03.csv"):
                return {"Last-Modified": "Sat, 05 Dec 2026 18:44:05 GMT", "Content-Length": "1"}, 200, None
            return {}, 404, "HTTP 404: Not Found"

        hits = probe_storage_files(successor_vendor_filenames(rows[0]["FileName"], limit=6), fake_head)
        self.assertEqual([h["filename"] for h in hits], [
            "Vendor_FY25P12.csv",
            "Vendor_FY26P01.csv",
            "Vendor_FY26P02.csv",
            "Vendor_FY26P03.csv",
        ])
        records, clocks = build_ca_outputs(
            rows,
            _snap(0),
            {"Last-Modified": "Sat, 01 Aug 2026 17:37:19 GMT"},
            hits,
            _snap(1),
        )
        ids = {c["id"]: c for c in clocks}
        self.assertIn("us-ca/open-fiscal/pointer-index-freshness", ids)
        self.assertIn("us-ca/open-fiscal/newest-storage-file-freshness", ids)
        index_clock = ids["us-ca/open-fiscal/pointer-index-freshness"]
        file_clock = ids["us-ca/open-fiscal/newest-storage-file-freshness"]
        self.assertEqual(index_clock["status"], "observed")
        self.assertEqual(file_clock["status"], "observed")
        self.assertNotEqual(index_clock["status"], "stale_file")
        self.assertNotEqual(file_clock["status"], "stale_file")
        self.assertIsNone(index_clock["lag_days"])
        self.assertIsNone(file_clock["lag_days"])
        self.assertEqual(index_clock["actual_publish_date"], "2026-08-01")
        self.assertEqual(file_clock["actual_publish_date"], "2026-12-05")
        self.assertIn("download-index date", index_clock["detail"])
        self.assertEqual(file_clock["period"], "Vendor_FY26P03.csv")
        for clock in clocks:
            self.assertEqual(validate_clock(clock), [], clock["id"])
        for record in records:
            self.assertEqual(validate_record(record), [], record["id"])


class NycFmsDateLabelTests(unittest.TestCase):
    def test_same_fms_date_label_does_not_create_stale_lag_when_dollars_change(self) -> None:
        with open(NYC_MAY, "r", encoding="utf-8") as handle:
            may_rows = json.load(handle)
        with open(NYC_SEP, "r", encoding="utf-8") as handle:
            sep_rows = json.load(handle)
        self.assertEqual(may_rows[0]["fms_data_date"][:10], sep_rows[0]["fms_data_date"][:10])
        self.assertNotEqual(may_rows[0]["total_budget"], sep_rows[0]["total_budget"])
        self.assertNotEqual(may_rows[0]["spend_to_date"], sep_rows[0]["spend_to_date"])

        records, clocks = build_nyc_outputs(sep_rows, _snap(0))
        self.assertEqual(len(clocks), 1)
        clock = clocks[0]
        self.assertEqual(clock["status"], "observed")
        self.assertNotEqual(clock["status"], "stale_file")
        self.assertIsNone(clock["lag_days"])
        self.assertEqual(clock["actual_publish_date"], "not_reported")
        self.assertIn("2026-05-18", clock["detail"])
        self.assertIn("not used as a financial-data lag measurement", clock["detail"])
        self.assertEqual(validate_clock(clock), [])
        self.assertEqual(records[0]["capital_budget_line"]["value"], 4476437417.0)
        self.assertEqual(records[0]["actual_progress"], "not_reported")
        self.assertEqual(validate_record(records[0]), [])


if __name__ == "__main__":
    unittest.main()
