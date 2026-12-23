"""High-impact slices: CA Open FI$Cal, NYC Capital Projects, Chicago Contracts."""
from __future__ import annotations

import csv
import datetime as dt
import io
import json
import re
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from ledger import HashChainedLedger
from adapters.common import NR, fetch_head, fetch_raw, parse_iso_date, request_outcome_text, today_utc

CA_POINTER_URL = (
    "https://adwoutputfilesadlsstore.blob.core.windows.net/transparency/"
    "MonthlyVendorTransactionPointer/MonthlyVendorTransactionPointer.csv"
)
CA_FILES_BASE = (
    "https://adwoutputfilesadlsstore.blob.core.windows.net/transparency/"
    "MonthlyVendorTransactionFiles/"
)
NYC_URL = (
    "https://data.cityofnewyork.us/resource/fb86-vt7u.json"
    "?$where=reporting_period='202609'&$order=total_budget+DESC&$limit=5"
)
VENDOR_NAME_RE = re.compile(r"^Vendor_FY(\d+)P(\d+)\.csv$", re.IGNORECASE)


def parse_http_or_iso_date(value: Optional[str]) -> Optional[dt.date]:
    iso = parse_iso_date(value)
    if iso:
        return iso
    if not value or value == NR:
        return None
    try:
        return parsedate_to_datetime(str(value)).date()
    except (TypeError, ValueError, IndexError):
        return None

HeadFn = Callable[[str], Tuple[Dict[str, str], Optional[int], Optional[str]]]


def parse_pointer_csv(raw: bytes) -> List[Dict[str, str]]:
    text = raw.decode("utf-8-sig", errors="replace")
    return list(csv.DictReader(io.StringIO(text)))


def newest_pointer_row(rows: Sequence[Dict[str, str]]) -> Dict[str, str]:
    return dict(rows[0]) if rows else {}


def successor_vendor_filenames(filename: str, limit: int = 12) -> List[str]:
    match = VENDOR_NAME_RE.match(filename or "")
    if not match:
        return []
    fy = int(match.group(1))
    period = int(match.group(2))
    names: List[str] = []
    for _ in range(limit):
        period += 1
        if period > 12:
            fy += 1
            period = 1
        names.append(f"Vendor_FY{fy}P{period:02d}.csv")
    return names


def probe_storage_files(
    filenames: Sequence[str],
    head_fn: HeadFn,
    base_url: str = CA_FILES_BASE,
) -> List[Dict[str, Any]]:
    found: List[Dict[str, Any]] = []
    for name in filenames:
        url = base_url + name
        headers, status, err = head_fn(url)
        if status == 200:
            found.append(
                {
                    "filename": name,
                    "url": url,
                    "http_status": status,
                    "last_modified": headers.get("Last-Modified") or headers.get("last-modified") or NR,
                    "content_length": headers.get("Content-Length") or headers.get("content-length") or NR,
                }
            )
        elif status == 404:
            break
        else:
            found.append(
                {
                    "filename": name,
                    "url": url,
                    "http_status": status,
                    "last_modified": NR,
                    "content_length": NR,
                    "error": err or NR,
                }
            )
            break
    return found


def build_ca_outputs(
    rows: Sequence[Dict[str, str]],
    pointer_snap: Dict[str, Any],
    pointer_headers: Dict[str, str],
    storage_hits: Sequence[Dict[str, Any]],
    storage_snap: Optional[Dict[str, Any]] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    records: List[Dict[str, Any]] = []
    clocks: List[Dict[str, Any]] = []
    newest = newest_pointer_row(rows)
    fname = newest.get("FileName", NR)
    upload_str = newest.get("UploadDate", NR)
    pointer_lm = pointer_headers.get("Last-Modified") or pointer_headers.get("last-modified") or NR
    index_date = parse_http_or_iso_date(pointer_lm) or parse_iso_date(upload_str)
    clocks.append(
        {
            "id": "us-ca/open-fiscal/pointer-index-freshness",
            "entity": "California Open FI$Cal Monthly Vendor Transaction Pointer",
            "jurisdiction": "California (State)",
            "jurisdiction_level": "state",
            "tax_region": "US-CA",
            "period": "pointer-index",
            "expected_due_date": NR,
            "actual_publish_date": index_date.isoformat() if index_date else NR,
            "lag_days": None,
            "status": "observed",
            "transparency_accessibility": "bulk_csv",
            "machine_readable": True,
            "http_status": pointer_snap.get("http_status"),
            "detail": (
                f"Pointer CSV lists {len(rows)} monthly files; newest listed file is {fname}. "
                f"Pointer UploadDate {upload_str}; pointer Last-Modified {pointer_lm}. "
                "UploadDate is the download-index date, not a measurement of vendor-file contents."
            ),
            "source_url": CA_POINTER_URL,
            "snapshot_sha256": pointer_snap["snapshot_sha256"],
            "ledger_index": pointer_snap["ledger_index"],
            "observed_at": pointer_snap["observed_at"],
        }
    )

    newest_storage = None
    failed_hit = None
    for hit in storage_hits:
        if hit.get("http_status") == 200:
            newest_storage = hit
        else:
            failed_hit = hit
    file_snap = storage_snap or pointer_snap
    if newest_storage:
        file_lm = newest_storage.get("last_modified") or NR
        file_dt = parse_http_or_iso_date(file_lm)
        clocks.append(
            {
                "id": "us-ca/open-fiscal/newest-storage-file-freshness",
                "entity": "California Open FI$Cal Monthly Vendor Transaction Files",
                "jurisdiction": "California (State)",
                "jurisdiction_level": "state",
                "tax_region": "US-CA",
                "period": str(newest_storage.get("filename") or NR),
                "expected_due_date": NR,
                "actual_publish_date": file_dt.isoformat() if file_dt else NR,
                "lag_days": None,
                "status": "observed",
                "transparency_accessibility": "bulk_csv",
                "machine_readable": True,
                "http_status": newest_storage.get("http_status"),
                "detail": (
                    f"Storage probe found {sum(1 for h in storage_hits if h.get('http_status') == 200)} "
                    f"file(s) after the pointer's newest listed name. Newest observed storage file "
                    f"{newest_storage.get('filename')} Last-Modified {file_lm}."
                ),
                "source_url": newest_storage.get("url") or CA_FILES_BASE,
                "snapshot_sha256": file_snap["snapshot_sha256"],
                "ledger_index": file_snap["ledger_index"],
                "observed_at": file_snap["observed_at"],
            }
        )
    elif not failed_hit:
        clocks.append(
            {
                "id": "us-ca/open-fiscal/newest-storage-file-freshness",
                "entity": "California Open FI$Cal Monthly Vendor Transaction Files",
                "jurisdiction": "California (State)",
                "jurisdiction_level": "state",
                "tax_region": "US-CA",
                "period": str(fname),
                "expected_due_date": NR,
                "actual_publish_date": NR,
                "lag_days": None,
                "status": "observed",
                "transparency_accessibility": "bulk_csv",
                "machine_readable": True,
                "http_status": pointer_snap.get("http_status"),
                "detail": (
                    f"No successor file after pointer listing {fname} returned HTTP 200 on the same storage prefix."
                ),
                "source_url": CA_FILES_BASE,
                "snapshot_sha256": file_snap["snapshot_sha256"],
                "ledger_index": file_snap["ledger_index"],
                "observed_at": file_snap["observed_at"],
            }
        )

    if failed_hit:
        hit_error = failed_hit.get("error")
        outcome = request_outcome_text(
            failed_hit.get("http_status"), hit_error if hit_error and hit_error != NR else None
        )
        clocks.append(
            {
                "id": "us-ca/open-fiscal/storage-probe",
                "entity": "California Open FI$Cal Monthly Vendor Transaction Files",
                "jurisdiction": "California (State)",
                "jurisdiction_level": "state",
                "tax_region": "US-CA",
                "period": str(failed_hit.get("filename") or NR),
                "expected_due_date": NR,
                "actual_publish_date": NR,
                "lag_days": None,
                "status": "client_request_failed",
                "transparency_accessibility": "client_fetch_failed",
                "machine_readable": None,
                "http_status": failed_hit.get("http_status"),
                "detail": (
                    f"Automated request from this client for storage file {failed_hit.get('filename')} {outcome}. "
                    "Whether this or a later file exists was not determined."
                ),
                "source_url": failed_hit.get("url") or CA_FILES_BASE,
                "snapshot_sha256": file_snap["snapshot_sha256"],
                "ledger_index": file_snap["ledger_index"],
                "observed_at": file_snap["observed_at"],
            }
        )

    if newest_storage:
        storage_note = f"Newest storage file observed by HEAD: {newest_storage.get('filename')}. "
    elif failed_hit:
        storage_note = "The storage check for later files did not complete. "
    else:
        storage_note = "No later storage file was observed by HEAD. "
    records.append(
        {
            "id": "us-ca/open-fiscal-checkbook",
            "schema_version": "oc4ids-aligned/0.2",
            "record_type": "checkbook_feed",
            "jurisdiction_level": "state",
            "jurisdiction_name": "California (State)",
            "tax_region": "US-CA",
            "title": f"California Open FI$Cal Monthly Vendor Checkbook (pointer newest: {fname})",
            "original_budget": NR,
            "current_cost": NR,
            "contractors": NR,
            "completion_deadline": NR,
            "actual_progress": NR,
            "transparency_accessibility": "bulk_csv",
            "machine_readable": True,
            "http_status": pointer_snap.get("http_status"),
            "notes": (
                f"Pointer CSV lists {len(rows)} monthly files; newest listed file {fname} "
                f"({newest.get('FileSize', NR)}), UploadDate {upload_str}. "
                f"{storage_note}"
                "Vendor payments only; no project budgets or deadlines."
            ),
            "source_url": CA_POINTER_URL,
            "snapshot_sha256": pointer_snap["snapshot_sha256"],
            "ledger_index": pointer_snap["ledger_index"],
            "observed_at": pointer_snap["observed_at"],
        }
    )
    return records, clocks


def build_nyc_outputs(
    nyc_rows: Sequence[Dict[str, Any]],
    nyc_snap: Dict[str, Any],
    nyc_url: str = NYC_URL,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    records: List[Dict[str, Any]] = []
    clocks: List[Dict[str, Any]] = []
    fms_labels = sorted({str(r.get("fms_data_date") or "")[:10] for r in nyc_rows if r.get("fms_data_date")})
    periods = sorted({str(r.get("reporting_period") or NR) for r in nyc_rows})
    clocks.append(
        {
            "id": "us-ny-nyc/capital-projects-fms-date-label",
            "entity": "NYC Capital Projects Dashboard (fb86-vt7u)",
            "jurisdiction": "New York City, New York",
            "jurisdiction_level": "city",
            "tax_region": "US-NY-NYC",
            "period": ",".join(periods) if periods else "reporting_period",
            "expected_due_date": NR,
            "actual_publish_date": NR,
            "lag_days": None,
            "status": "observed",
            "transparency_accessibility": "api",
            "machine_readable": True,
            "http_status": nyc_snap.get("http_status"),
            "detail": (
                f"Socrata fb86-vt7u returned {len(nyc_rows)} rows. "
                f"Observed fms_data_date label(s): {', '.join(fms_labels) if fms_labels else NR}. "
                "The fms_data_date field is recorded as labeled and is not used as a financial-data lag measurement."
            ),
            "source_url": nyc_url,
            "snapshot_sha256": nyc_snap["snapshot_sha256"],
            "ledger_index": nyc_snap["ledger_index"],
            "observed_at": nyc_snap["observed_at"],
        }
    )
    for r in nyc_rows:
        fms_id = r.get("fms_id", "unknown")
        pid = r.get("pid", "nopid")
        budget = float(r["total_budget"]) if r.get("total_budget") is not None else NR
        spend = float(r["spend_to_date"]) if r.get("spend_to_date") is not None else NR
        share = round(spend / budget, 4) if isinstance(budget, float) and isinstance(spend, float) and budget > 0 else NR
        records.append(
            {
                "id": f"us-ny-nyc/capital/{fms_id}-{pid}",
                "schema_version": "oc4ids-aligned/0.2",
                "record_type": "capital_project",
                "jurisdiction_level": "city",
                "jurisdiction_name": "New York City, New York",
                "tax_region": "US-NY-NYC",
                "title": r.get("fms_project_name") or r.get("agency_project_name") or fms_id,
                "original_budget": NR,
                "current_cost": NR,
                "capital_budget_line": {
                    "value": budget,
                    "currency": "USD",
                    "basis": "NYC Capital Projects Dashboard total_budget (FMS)",
                },
                "spend_to_date": spend,
                "contractors": NR,
                "completion_deadline": NR,
                "actual_progress": NR,
                "transparency_accessibility": "api",
                "machine_readable": True,
                "http_status": nyc_snap.get("http_status"),
                "notes": (
                    f"Managing agency: {r.get('managing_agency', NR)}; Borough: {r.get('borough', NR)}; "
                    f"reporting_period: {r.get('reporting_period', NR)}; "
                    f"fms_data_date label: {str(r.get('fms_data_date', NR))[:10]}. "
                    "Contractors and physical percent complete not reported in this dataset."
                ),
                "source_url": nyc_url,
                "snapshot_sha256": nyc_snap["snapshot_sha256"],
                "ledger_index": nyc_snap["ledger_index"],
                "observed_at": nyc_snap["observed_at"],
            }
        )
    return records, clocks


def run_california(ledger: HashChainedLedger) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    records: List[Dict[str, Any]] = []
    clocks: List[Dict[str, Any]] = []

    raw_ca, hdr_ca, st_ca, err_ca = fetch_raw(CA_POINTER_URL, timeout=30)
    ca_snap = ledger.record_snapshot("ca_open_fiscal_pointer_csv", raw_ca, CA_POINTER_URL, st_ca, hdr_ca)
    if st_ca == 200:
        rows = parse_pointer_csv(raw_ca)
        newest = newest_pointer_row(rows)
        successors = successor_vendor_filenames(str(newest.get("FileName") or ""))
        storage_hits = probe_storage_files(successors, fetch_head)
        probe_payload = json.dumps(storage_hits, sort_keys=True).encode("utf-8")
        storage_snap = ledger.record_snapshot(
            "ca_open_fiscal_storage_head_probe",
            probe_payload,
            CA_FILES_BASE,
            200,
            {},
        )
        ca_records, ca_clocks = build_ca_outputs(rows, ca_snap, hdr_ca, storage_hits, storage_snap)
        records.extend(ca_records)
        clocks.extend(ca_clocks)
    else:
        clocks.append(
            {
                "id": "us-ca/open-fiscal/pointer-index-freshness",
                "entity": "California Open FI$Cal Monthly Vendor Transaction Pointer",
                "jurisdiction": "California (State)",
                "jurisdiction_level": "state",
                "tax_region": "US-CA",
                "period": "pointer-index",
                "expected_due_date": NR,
                "actual_publish_date": NR,
                "lag_days": None,
                "status": "client_request_failed",
                "transparency_accessibility": "client_fetch_failed",
                "machine_readable": None,
                "http_status": st_ca,
                "detail": (
                    f"Automated request from this client for the pointer CSV "
                    f"{request_outcome_text(st_ca, err_ca or NR)}."
                ),
                "source_url": CA_POINTER_URL,
                "snapshot_sha256": ca_snap["snapshot_sha256"],
                "ledger_index": ca_snap["ledger_index"],
                "observed_at": ca_snap["observed_at"],
            }
        )
    return records, clocks


def run_nyc(ledger: HashChainedLedger) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    records: List[Dict[str, Any]] = []
    clocks: List[Dict[str, Any]] = []

    raw_nyc, hdr_nyc, st_nyc, err_nyc = fetch_raw(NYC_URL, timeout=30)
    nyc_snap = ledger.record_snapshot("nyc_capital_projects_fb86_vt7u", raw_nyc, NYC_URL, st_nyc, hdr_nyc)
    if st_nyc == 200:
        nyc_rows = json.loads(raw_nyc)
        nyc_records, nyc_clocks = build_nyc_outputs(nyc_rows, nyc_snap, NYC_URL)
        records.extend(nyc_records)
        clocks.extend(nyc_clocks)
    else:
        clocks.append(
            {
                "id": "us-ny-nyc/capital-projects-fms-date-label",
                "entity": "NYC Capital Projects Dashboard (fb86-vt7u)",
                "jurisdiction": "New York City, New York",
                "jurisdiction_level": "city",
                "tax_region": "US-NY-NYC",
                "period": "reporting_period-202609",
                "expected_due_date": NR,
                "actual_publish_date": NR,
                "lag_days": None,
                "status": "client_request_failed",
                "transparency_accessibility": "client_fetch_failed",
                "machine_readable": None,
                "http_status": st_nyc,
                "detail": f"Automated request from this client {request_outcome_text(st_nyc, err_nyc or NR)}.",
                "source_url": NYC_URL,
                "snapshot_sha256": nyc_snap["snapshot_sha256"],
                "ledger_index": nyc_snap["ledger_index"],
                "observed_at": nyc_snap["observed_at"],
            }
        )
    return records, clocks


def run_chicago(ledger: HashChainedLedger) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    records: List[Dict[str, Any]] = []
    clocks: List[Dict[str, Any]] = []
    today = today_utc()

    chi_url = "https://data.cityofchicago.org/resource/rsxa-ify5.json?$where=award_amount>1000000&$order=approval_date+DESC&$limit=5"
    raw_chi, hdr_chi, st_chi, err_chi = fetch_raw(chi_url, timeout=30)
    chi_snap = ledger.record_snapshot("chicago_contracts_rsxa_ify5", raw_chi, chi_url, st_chi, hdr_chi)

    if st_chi == 200:
        chi_rows = json.loads(raw_chi)
        app_dates = [parse_iso_date(r.get("approval_date")) for r in chi_rows if r.get("approval_date")]
        app_dates = [d for d in app_dates if d is not None]
        latest_app = max(app_dates) if app_dates else None
        app_lag = (today - latest_app).days if latest_app else None

        clocks.append(
            {
                "id": "us-il-chicago/contracts-freshness",
                "entity": "City of Chicago Procurement Contracts (rsxa-ify5)",
                "jurisdiction": "Chicago, Illinois",
                "jurisdiction_level": "city",
                "tax_region": "US-IL-CHICAGO",
                "period": "latest-approval-date",
                "expected_due_date": NR,
                "actual_publish_date": latest_app.isoformat() if latest_app else NR,
                "lag_days": None,
                "status": "observed",
                "transparency_accessibility": "api",
                "machine_readable": True,
                "http_status": st_chi,
                "detail": (
                    f"Socrata rsxa-ify5 newest >$1M contract approval_date is "
                    f"{latest_app.isoformat() if latest_app else NR} ({app_lag} days before observation)."
                ),
                "source_url": chi_url,
                "snapshot_sha256": chi_snap["snapshot_sha256"],
                "ledger_index": chi_snap["ledger_index"],
                "observed_at": chi_snap["observed_at"],
            }
        )

        for r in chi_rows:
            po = r.get("purchase_order_contract_number", "unknown")
            rev = r.get("revision_number", "0")
            amt = float(r["award_amount"]) if r.get("award_amount") is not None else NR
            records.append(
                {
                    "id": f"us-il-chicago/contract/{po}-rev{rev}",
                    "schema_version": "oc4ids-aligned/0.2",
                    "record_type": "contract",
                    "jurisdiction_level": "city",
                    "jurisdiction_name": "Chicago, Illinois",
                    "tax_region": "US-IL-CHICAGO",
                    "title": r.get("purchase_order_description") or f"Chicago PO {po}",
                    "original_budget": NR,
                    "current_cost": NR,
                    "contract_award_value": {
                        "value": amt,
                        "currency": "USD",
                        "basis": f"Chicago contract award_amount (revision {rev})",
                    },
                    "contract_end_date": str(r.get("end_date"))[:10] if r.get("end_date") else NR,
                    "contractors": [r["vendor_name"]] if r.get("vendor_name") else NR,
                    "completion_deadline": NR,
                    "actual_progress": NR,
                    "transparency_accessibility": "api",
                    "machine_readable": True,
                    "http_status": st_chi,
                    "notes": (
                        f"Department: {r.get('department', NR)}; approval_date: {str(r.get('approval_date', NR))[:10]}; "
                        f"procurement_type: {r.get('procurement_type', NR)}. "
                        "Actual spend and physical progress not reported in contract registry."
                    ),
                    "source_url": chi_url,
                    "snapshot_sha256": chi_snap["snapshot_sha256"],
                    "ledger_index": chi_snap["ledger_index"],
                    "observed_at": chi_snap["observed_at"],
                }
            )
    else:
        clocks.append(
            {
                "id": "us-il-chicago/contracts-freshness",
                "entity": "City of Chicago Procurement Contracts (rsxa-ify5)",
                "jurisdiction": "Chicago, Illinois",
                "jurisdiction_level": "city",
                "tax_region": "US-IL-CHICAGO",
                "period": "latest-approval-date",
                "expected_due_date": NR,
                "actual_publish_date": NR,
                "lag_days": None,
                "status": "client_request_failed",
                "transparency_accessibility": "client_fetch_failed",
                "machine_readable": None,
                "http_status": st_chi,
                "detail": f"Automated request from this client {request_outcome_text(st_chi, err_chi or NR)}.",
                "source_url": chi_url,
                "snapshot_sha256": chi_snap["snapshot_sha256"],
                "ledger_index": chi_snap["ledger_index"],
                "observed_at": chi_snap["observed_at"],
            }
        )

    return records, clocks


def run(ledger: HashChainedLedger) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    records: List[Dict[str, Any]] = []
    clocks: List[Dict[str, Any]] = []
    for fn in (run_california, run_nyc, run_chicago):
        recs, clks = fn(ledger)
        records.extend(recs)
        clocks.extend(clks)
    return records, clocks
