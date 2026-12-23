#!/usr/bin/env python3
"""Offline tests for default run scope, optional includes, and unread-source fields."""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from typing import Any, Dict, List, Optional, Tuple
from unittest import mock

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from adapters.clock_status import clock_invariant_errors, record_read_errors  # noqa: E402
from adapters.federal_data_act import run as run_federal  # noqa: E402
from adapters.indiana_gateway import emit_from_parsed_file  # noqa: E402
from adapters.indiana_stack import run as run_indiana  # noqa: E402
from ledger import HashChainedLedger  # noqa: E402
from run_mvp import (  # noqa: E402
    adapters_for_scope,
    build_coverage_matrix,
    main,
    parse_scope,
    write_agent_manifest,
    write_llms_txt,
)
from tests.schema_helpers import validate_clock, validate_record  # noqa: E402
from verify import verify_all  # noqa: E402

OPTIONAL_HOSTS = (
    "datos.gob.mx",
    "transparenciapresupuestaria.gob.mx",
    "adwoutputfilesadlsstore.blob.core.windows.net",
    "data.cityofnewyork.us",
    "data.cityofchicago.org",
)
OPTIONAL_MARKERS = (
    "MX-FED",
    "US-CA",
    "US-NY-NYC",
    "US-IL-CHICAGO",
    "Mexico",
    "California",
    "New York City",
    "Chicago",
)
FIXTURES = os.path.join(BASE, "tests", "fixtures", "indiana_gateway")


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


def _failed_fetch(url, body=None, headers=None, timeout=30, user_agent=None):
    diag = json.dumps({"url": url, "error_type": "URLError", "error": "timed out"}).encode("utf-8")
    return diag, {}, None, "URLError: timed out"


def _failed_head(url, timeout=20, user_agent=None):
    return {}, None, "URLError: timed out"


class FailingGatewayClient:
    def download(self, dataset, file_option, unit_type, year):
        return b"", {}, None, "URLError: timed out"

    def download_with_retry(self, dataset, file_option, unit_type, year, attempts=3):
        return self.download(dataset, file_option, unit_type, year)


def _clock_event(**overrides: Any) -> Dict[str, Any]:
    event = {
        "id": "example/clock",
        "entity": "Example",
        "jurisdiction": "Example",
        "jurisdiction_level": "city",
        "tax_region": "US-XX",
        "period": "probe",
        "expected_due_date": "not_reported",
        "actual_publish_date": "not_reported",
        "lag_days": None,
        "status": "client_request_failed",
        "transparency_accessibility": "client_fetch_failed",
        "machine_readable": None,
        "source_url": "https://example.test/source",
        "snapshot_sha256": "a" * 64,
        "ledger_index": 0,
        "observed_at": "2026-12-23T00:00:00+00:00",
        "detail": "Automated request from this client did not complete (timed out).",
    }
    event.update(overrides)
    return event


def _record(**overrides: Any) -> Dict[str, Any]:
    record = {
        "id": "example/record",
        "schema_version": "oc4ids-aligned/0.2",
        "record_type": "jurisdiction_portal_probe",
        "jurisdiction_level": "city",
        "jurisdiction_name": "Example",
        "tax_region": "US-XX",
        "title": "Example portal",
        "original_budget": "not_reported",
        "current_cost": "not_reported",
        "contractors": "not_reported",
        "completion_deadline": "not_reported",
        "actual_progress": "not_reported",
        "transparency_accessibility": "client_fetch_failed",
        "machine_readable": None,
        "source_url": "https://example.test/source",
        "snapshot_sha256": "a" * 64,
        "ledger_index": 0,
        "observed_at": "2026-12-23T00:00:00+00:00",
        "notes": "Automated request from this client did not complete (timed out).",
    }
    record.update(overrides)
    return record


class ScopeParseTests(unittest.TestCase):
    def test_default_scope_is_federal_and_indiana(self) -> None:
        self.assertEqual(parse_scope([]), ["federal", "indiana"])
        names = [name for name, _ in adapters_for_scope(parse_scope([]))]
        self.assertEqual(names, ["federal_data_act", "indiana_stack"])

    def test_include_adds_named_optional_places(self) -> None:
        scope = parse_scope(["mexico", "chicago"])
        self.assertEqual(scope, ["federal", "indiana", "mexico", "chicago"])
        names = [name for name, _ in adapters_for_scope(scope)]
        self.assertEqual(names, ["federal_data_act", "indiana_stack", "mexico_slice", "chicago"])

    def test_unknown_include_name_is_an_error(self) -> None:
        with self.assertRaises(ValueError) as raised:
            parse_scope(["paris"])
        self.assertIn("unknown scope name", str(raised.exception))
        self.assertEqual(main(["--include", "paris"]), 2)


class MachineReadableSchemaTests(unittest.TestCase):
    def test_failed_clock_requires_null_machine_readable(self) -> None:
        self.assertEqual(validate_clock(_clock_event()), [])
        self.assertEqual(clock_invariant_errors(_clock_event()), [])
        for value in (True, False):
            bad = _clock_event(machine_readable=value)
            self.assertTrue(validate_clock(bad), value)
            self.assertTrue(clock_invariant_errors(bad), value)

    def test_read_clock_keeps_boolean_machine_readable(self) -> None:
        observed = _clock_event(
            status="observed",
            transparency_accessibility="html_table",
            machine_readable=False,
        )
        self.assertEqual(validate_clock(observed), [])
        self.assertEqual(clock_invariant_errors(observed), [])
        self.assertTrue(validate_clock(dict(observed, machine_readable=None)))
        self.assertTrue(clock_invariant_errors(dict(observed, machine_readable=None)))

    def test_failed_record_requires_null_machine_readable(self) -> None:
        self.assertEqual(validate_record(_record()), [])
        self.assertEqual(record_read_errors(_record()), [])
        for value in (True, False):
            bad = _record(machine_readable=value)
            self.assertTrue(validate_record(bad), value)
            self.assertTrue(record_read_errors(bad), value)

    def test_read_record_keeps_boolean_machine_readable(self) -> None:
        read = _record(transparency_accessibility="html_table", machine_readable=False)
        self.assertEqual(validate_record(read), [])
        self.assertEqual(record_read_errors(read), [])
        self.assertTrue(validate_record(dict(read, machine_readable=None)))
        self.assertTrue(record_read_errors(dict(read, machine_readable=None)))


class FailedReadAdapterTests(unittest.TestCase):
    def test_unread_gateway_page_does_not_call_api_linked(self) -> None:
        def fetch(url, body=None, headers=None, timeout=30, user_agent=None):
            return b"", {}, None, "timed out"

        with mock.patch("adapters.indiana_stack.ingest_gateway", return_value=([], [])):
            _, clocks = run_indiana(FakeLedger(), fetch=fetch)
        gateway = [c for c in clocks if c["id"] == "us-in/gateway/local-gov-filings"]
        self.assertEqual(len(gateway), 1)
        self.assertEqual(gateway[0]["status"], "client_request_failed")
        self.assertIsNone(gateway[0]["machine_readable"])
        self.assertNotIn("linked", gateway[0]["detail"])
        self.assertIn("/public/api.aspx", gateway[0]["detail"])
        self.assertEqual(validate_clock(gateway[0]), [])

    def test_read_gateway_page_does_not_call_api_linked(self) -> None:
        def fetch(url, body=None, headers=None, timeout=30, user_agent=None):
            if "hub.mph.in.gov" in url:
                payload = {"result": {"results": []}}
                return json.dumps(payload).encode("utf-8"), {}, 200, None
            if "download.aspx" in url:
                return b"<html>2026 download form</html>", {}, 200, None
            return b"<html>api</html>", {}, 200, None

        old = os.environ.get("TRACKER_GATEWAY_DIR")
        os.environ["TRACKER_GATEWAY_DIR"] = FIXTURES
        try:
            with mock.patch("adapters.indiana_stack.ingest_gateway", return_value=([], [])):
                _, clocks = run_indiana(FakeLedger(), fetch=fetch)
        finally:
            if old is None:
                os.environ.pop("TRACKER_GATEWAY_DIR", None)
            else:
                os.environ["TRACKER_GATEWAY_DIR"] = old
        gateway = [c for c in clocks if c["id"] == "us-in/gateway/local-gov-filings"][0]
        self.assertEqual(gateway["status"], "observed")
        self.assertIs(gateway["machine_readable"], False)
        self.assertNotIn("linked", gateway["detail"])
        self.assertIn("a separate request for /public/api.aspx returned HTTP 200", gateway["detail"])

    def _federal_clocks(self, listing, award=(b"{}", 200, None)):
        def fetch(url, body=None, headers=None, timeout=30, user_agent=None):
            if "submission_periods" in url:
                payload = {
                    "available_periods": [
                        {
                            "submission_fiscal_year": 2026,
                            "is_quarter": True,
                            "submission_fiscal_quarter": 1,
                            "certification_due_date": "2026-02-17",
                        }
                    ]
                }
                return json.dumps(payload).encode("utf-8"), {}, 200, None
            if "publish_dates" in url:
                raw, status, error = listing(url)
                return raw, {}, status, error
            if "/awards/" in url:
                return award[0], {}, award[1], award[2]
            return json.dumps({"results": []}).encode("utf-8"), {}, 200, None

        _, clocks = run_federal(FakeLedger(), fetch=fetch)
        for clock in clocks:
            self.assertEqual(clock_invariant_errors(clock), [], clock["id"])
        return clocks

    def test_failed_federal_requests_state_the_request_outcome(self) -> None:
        for status, error, phrase in (
            (None, "timed out", "did not complete (timed out)"),
            (500, "HTTP 500", "returned HTTP 500"),
        ):
            clocks = self._federal_clocks(lambda url: (b"", status, error), award=(b"", status, error))
            listing = [c for c in clocks if c["id"] == "us-fed/data-act/publish-dates-listing"][0]
            probes = [c for c in clocks if c["id"].endswith("/probe")]
            self.assertTrue(probes)
            for row in [listing] + probes:
                self.assertEqual(row["status"], "client_request_failed")
                self.assertIsNone(row["machine_readable"])
                self.assertIn(phrase, row["detail"])
                self.assertNotIn("did not return", row["detail"])

    def test_empty_federal_listing_is_not_a_failed_request(self) -> None:
        payload = {"page_metadata": {"page": 1, "total": 0, "hasNext": False}, "results": []}
        clocks = self._federal_clocks(lambda url: (json.dumps(payload).encode("utf-8"), 200, None))
        listing = [c for c in clocks if c["id"] == "us-fed/data-act/publish-dates-listing"][0]
        self.assertEqual(listing["status"], "undetermined")
        self.assertIs(listing["machine_readable"], True)
        self.assertIs(listing["collection_complete"], False)
        self.assertIn("returned HTTP 200 with no agency rows", listing["detail"])

    def test_agency_rows_read_before_a_failed_page_stay_machine_readable(self) -> None:
        page1 = {
            "page_metadata": {"page": 1, "total": 2, "hasNext": True},
            "results": [{"toptier_code": "001", "agency_name": "Example Agency", "periods": []}],
        }

        def listing(url):
            if url.endswith("page=1"):
                return json.dumps(page1).encode("utf-8"), 200, None
            return b"", None, "timed out"

        clocks = self._federal_clocks(listing)
        rows = [c for c in clocks if c["id"].startswith("us-fed/data-act/001/")]
        self.assertTrue(rows)
        for row in rows:
            self.assertEqual(row["status"], "observed")
            self.assertIs(row["machine_readable"], True)
            self.assertIs(row["collection_complete"], False)

    def test_unread_gateway_file_has_null_machine_readable(self) -> None:
        spec = {
            "file_id": "budget_form4b_2026_all",
            "dataset": "Budget Data",
            "file_option": "Form 4B",
            "unit_type": "All",
            "year": "2026",
            "kind": "budget_form4b",
        }
        snap = FakeLedger().record_snapshot("x", b"", "https://gateway.ifionline.org/public/download.aspx", None)
        _, clocks = emit_from_parsed_file(spec, [], snap, parse_error=None, fetch_error="timed out")
        self.assertTrue(clocks)
        for clock in clocks:
            self.assertEqual(clock["status"], "client_request_failed")
            self.assertIsNone(clock["machine_readable"])
            self.assertEqual(validate_clock(clock), [])


class CoverageScopeTests(unittest.TestCase):
    def test_unrequested_places_are_omitted_from_outputs(self) -> None:
        records = [
            {
                "tax_region": "US-FED",
                "jurisdiction_name": "United States (Federal)",
                "jurisdiction_level": "federal",
                "record_type": "federal_award",
                "transparency_accessibility": "api",
            }
        ]
        clocks = [
            {
                "id": "us-fed/example",
                "tax_region": "US-FED",
                "jurisdiction": "United States (Federal)",
                "jurisdiction_level": "federal",
                "transparency_accessibility": "api",
                "machine_readable": True,
                "status": "observed",
                "lag_days": None,
            }
        ]
        coverage = build_coverage_matrix(records, clocks, scope=["federal", "indiana"])
        regions = [row["tax_region"] for row in coverage["jurisdictions"]]
        self.assertEqual(coverage["scope"], ["federal", "indiana"])
        self.assertEqual(regions, ["US-FED"])
        blob = json.dumps(coverage)
        for marker in OPTIONAL_MARKERS:
            self.assertNotIn(marker, blob)

        run_id = "test-scope-outputs"
        run_dir = os.path.join(BASE, "out", "runs", run_id)
        if os.path.exists(run_dir):
            shutil.rmtree(run_dir)
        os.makedirs(run_dir)
        try:
            write_agent_manifest(run_dir, run_id, coverage, scope=["federal", "indiana"])
            write_llms_txt(run_dir, run_id, coverage, scope=["federal", "indiana"])
            manifest = json.load(open(os.path.join(run_dir, "agent-manifest.json"), encoding="utf-8"))
            llms = open(os.path.join(run_dir, "llms.txt"), encoding="utf-8").read()
            self.assertEqual(manifest["scope"], ["federal", "indiana"])
            self.assertIn("federal, indiana", llms)
            combined = json.dumps(manifest) + llms
            for marker in OPTIONAL_MARKERS:
                self.assertNotIn(marker, combined)
        finally:
            shutil.rmtree(run_dir)


class VerifyFailedReadTests(unittest.TestCase):
    def _build_run(self, root: str, clock: Dict[str, Any], record: Dict[str, Any]) -> str:
        run_id = "run-failed-read"
        run_dir = os.path.join(root, "out", "runs", run_id)
        os.makedirs(os.path.join(root, "schemas"), exist_ok=True)
        for name in ("record.schema.json", "clock_event.schema.json", "ledger_entry.schema.json"):
            shutil.copy(os.path.join(BASE, "schemas", name), os.path.join(root, "schemas", name))
        ledger = HashChainedLedger(root, run_dir=run_dir)
        snap = ledger.record_snapshot("example", b"payload", "https://api.usaspending.gov/example", None, {})
        record = dict(record, snapshot_sha256=snap["snapshot_sha256"], ledger_index=snap["ledger_index"])
        clock = dict(clock, snapshot_sha256=snap["snapshot_sha256"], ledger_index=snap["ledger_index"])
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
            json.dump({"run_id": run_id}, handle)
        with open(llms_path, "w", encoding="utf-8") as handle:
            handle.write("guide\n")
        artifacts = {
            "records.jsonl": ledger.record_artifact("records.jsonl", records_path, 1),
            "release_clock.jsonl": ledger.record_artifact("release_clock.jsonl", clock_path, 1),
            "coverage_matrix.json": ledger.record_artifact("coverage_matrix.json", coverage_path, None),
            "agent-manifest.json": ledger.record_artifact("agent-manifest.json", manifest_path, None),
            "llms.txt": ledger.record_artifact("llms.txt", llms_path, None),
            "record.schema.json": ledger.record_artifact(
                "record.schema.json", os.path.join(root, "schemas", "record.schema.json")
            ),
            "clock_event.schema.json": ledger.record_artifact(
                "clock_event.schema.json", os.path.join(root, "schemas", "clock_event.schema.json")
            ),
            "ledger_entry.schema.json": ledger.record_artifact(
                "ledger_entry.schema.json", os.path.join(root, "schemas", "ledger_entry.schema.json")
            ),
        }
        ledger.write_checkpoint(artifacts=artifacts, run_id=run_id)
        return run_dir

    def test_verify_accepts_null_and_rejects_boolean_on_failed_event(self) -> None:
        root = tempfile.mkdtemp()
        try:
            run_dir = self._build_run(root, _clock_event(), _record())
            clean = verify_all(root, run_dir=run_dir)
            self.assertTrue(clean["ok"], clean["errors"])
            clock_path = os.path.join(run_dir, "release_clock.jsonl")
            original = open(clock_path, encoding="utf-8").read()
            for value in (True, False):
                clock = json.loads(original)
                clock["machine_readable"] = value
                with open(clock_path, "w", encoding="utf-8") as handle:
                    handle.write(json.dumps(clock) + "\n")
                result = verify_all(root, run_dir=run_dir)
                self.assertFalse(result["ok"], value)
                self.assertTrue(any("machine_readable" in err for err in result["errors"]), result["errors"])
            with open(clock_path, "w", encoding="utf-8") as handle:
                handle.write(original)
            record_path = os.path.join(run_dir, "records.jsonl")
            record = json.loads(open(record_path, encoding="utf-8").read())
            record["machine_readable"] = False
            with open(record_path, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(record) + "\n")
            self.assertFalse(verify_all(root, run_dir=run_dir)["ok"])
        finally:
            shutil.rmtree(root)


class DefaultRunScopeTests(unittest.TestCase):
    def _run_offline(self, argv: Optional[List[str]] = None) -> Tuple[int, List[str], str]:
        requested: List[str] = []

        class TrackingOpener:
            def open(self, req, timeout=30):
                url = req.full_url if hasattr(req, "full_url") else req.get_full_url()
                requested.append(url)
                raise TimeoutError("timed out")

        patches = [
            mock.patch("adapters.common._opener", return_value=TrackingOpener()),
            mock.patch("adapters.indiana_gateway.GatewayClient", FailingGatewayClient),
        ]
        old_gateway = os.environ.pop("TRACKER_GATEWAY_DIR", None)
        for patcher in patches:
            patcher.start()
        try:
            code = main(argv or [])
        finally:
            for patcher in patches:
                patcher.stop()
            if old_gateway is not None:
                os.environ["TRACKER_GATEWAY_DIR"] = old_gateway
        latest = json.load(open(os.path.join(BASE, "out", "latest.json"), encoding="utf-8"))
        run_dir = os.path.join(BASE, "out", "runs", latest["run_id"])
        return code, requested, run_dir

    def test_default_run_never_calls_optional_adapters_or_hosts(self) -> None:
        called = {"mexico": 0, "california": 0, "nyc": 0, "chicago": 0}

        def boom(name):
            def _inner(ledger):
                called[name] += 1
                raise AssertionError(f"optional adapter {name} was called")

            return _inner

        with mock.patch("run_mvp.mexico_slice.run", side_effect=boom("mexico")), mock.patch(
            "run_mvp.high_impact_slices.run_california", side_effect=boom("california")
        ), mock.patch("run_mvp.high_impact_slices.run_nyc", side_effect=boom("nyc")), mock.patch(
            "run_mvp.high_impact_slices.run_chicago", side_effect=boom("chicago")
        ):
            code, requested, run_dir = self._run_offline([])
        self.assertEqual(code, 0)
        self.assertEqual(called, {"mexico": 0, "california": 0, "nyc": 0, "chicago": 0})
        joined = " ".join(requested)
        for host in OPTIONAL_HOSTS:
            self.assertNotIn(host, joined)
        coverage = json.load(open(os.path.join(run_dir, "coverage_matrix.json"), encoding="utf-8"))
        manifest = json.load(open(os.path.join(run_dir, "agent-manifest.json"), encoding="utf-8"))
        llms = open(os.path.join(run_dir, "llms.txt"), encoding="utf-8").read()
        self.assertEqual(coverage["scope"], ["federal", "indiana"])
        self.assertEqual(manifest["scope"], ["federal", "indiana"])
        self.assertIn("Scope: federal, indiana", llms)
        blob = json.dumps(coverage) + json.dumps(manifest) + llms
        for marker in ("MX-FED", "US-CA", "US-NY-NYC", "US-IL-CHICAGO"):
            self.assertNotIn(marker, blob)
        regions = {row["tax_region"] for row in coverage["jurisdictions"]}
        self.assertTrue(regions <= {"US-FED", "US-IN", "US-IN-TIPPECANOE", "US-IN-WEST-LAFAYETTE"})
        for row in coverage["jurisdictions"]:
            self.assertNotEqual(row.get("records_count"), None)

    def test_include_runs_named_optional_place(self) -> None:
        code, requested, run_dir = self._run_offline(["--include", "mexico"])
        self.assertEqual(code, 0)
        joined = " ".join(requested)
        self.assertIn("datos.gob.mx", joined)
        self.assertNotIn("data.cityofchicago.org", joined)
        coverage = json.load(open(os.path.join(run_dir, "coverage_matrix.json"), encoding="utf-8"))
        self.assertEqual(coverage["scope"], ["federal", "indiana", "mexico"])
        regions = {row["tax_region"] for row in coverage["jurisdictions"]}
        self.assertIn("MX-FED", regions)
        self.assertNotIn("US-IL-CHICAGO", regions)

    def test_all_failed_default_requests_make_no_source_fact_claims(self) -> None:
        code, _, run_dir = self._run_offline([])
        self.assertEqual(code, 0)
        records = [
            json.loads(line)
            for line in open(os.path.join(run_dir, "records.jsonl"), encoding="utf-8")
            if line.strip()
        ]
        clocks = [
            json.loads(line)
            for line in open(os.path.join(run_dir, "release_clock.jsonl"), encoding="utf-8")
            if line.strip()
        ]
        texts = []
        for record in records:
            texts.append(record.get("notes") or "")
            if record.get("transparency_accessibility") == "client_fetch_failed":
                self.assertIsNone(record["machine_readable"])
                self.assertEqual(validate_record(record), [], record.get("id"))
        for clock in clocks:
            texts.append(clock.get("detail") or "")
            if clock.get("status") == "client_request_failed":
                self.assertIsNone(clock["machine_readable"])
                self.assertEqual(validate_clock(clock), [], clock.get("id"))
                self.assertEqual(clock_invariant_errors(clock), [], clock.get("id"))
        blob = "\n".join(texts)
        for phrase in (
            "linked",
            "did not return any agencies",
            "did not return the award record",
            "0 archive document links",
            "2026 option present",
            "is an ASP.NET WebForms page",
            "rows 0",
            "0 matching rows",
        ):
            self.assertNotIn(phrase, blob)
        coverage = json.load(open(os.path.join(run_dir, "coverage_matrix.json"), encoding="utf-8"))
        manifest = open(os.path.join(run_dir, "agent-manifest.json"), encoding="utf-8").read()
        llms = open(os.path.join(run_dir, "llms.txt"), encoding="utf-8").read()
        combined = json.dumps(coverage) + manifest + llms + blob
        for marker in ("MX-FED", "US-CA", "US-NY-NYC", "US-IL-CHICAGO"):
            self.assertNotIn(marker, combined)
        verified = verify_all(BASE, run_dir=run_dir)
        self.assertTrue(verified["ok"], verified["errors"])


if __name__ == "__main__":
    unittest.main()
