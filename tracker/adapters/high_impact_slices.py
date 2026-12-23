"""High-impact / high-visibility slices: CA Open FI$Cal, NYC Capital Projects, Chicago Contracts."""
import csv
import io
import json
from typing import Any, Dict, List, Tuple

from ledger import HashChainedLedger
from adapters.common import NR, fetch_raw, parse_iso_date, today_utc


def run(ledger: HashChainedLedger) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    records: List[Dict[str, Any]] = []
    clocks: List[Dict[str, Any]] = []
    today = today_utc()

    # 1. California Open FI$Cal monthly vendor transaction pointer CSV
    ca_url = "https://adwoutputfilesadlsstore.blob.core.windows.net/transparency/MonthlyVendorTransactionPointer/MonthlyVendorTransactionPointer.csv"
    raw_ca, hdr_ca, st_ca, _ = fetch_raw(ca_url, timeout=30)
    ca_snap = ledger.record_snapshot("ca_open_fiscal_pointer_csv", raw_ca, ca_url, st_ca, hdr_ca)

    if st_ca == 200:
        rows = list(csv.DictReader(io.StringIO(raw_ca.decode("utf-8-sig", errors="replace"))))
        newest = rows[0] if rows else {}
        fname = newest.get("FileName", NR)
        upload_str = newest.get("UploadDate", NR)
        upload_dt = parse_iso_date(upload_str)
        lag_days = (today - upload_dt).days if upload_dt else None

        clocks.append(
            {
                "id": "us-ca/open-fiscal/monthly-vendor-transactions",
                "entity": "California Open FI$Cal (Monthly Vendor Transactions)",
                "jurisdiction": "California (State)",
                "jurisdiction_level": "state",
                "tax_region": "US-CA",
                "period": str(fname),
                "expected_due_date": NR,
                "actual_publish_date": upload_dt.isoformat() if upload_dt else NR,
                "lag_days": lag_days,
                "status": "stale_file" if (lag_days is not None and lag_days > 60) else "on_time",
                "transparency_accessibility": "bulk_csv",
                "machine_readable": True,
                "http_status": st_ca,
                "detail": f"Pointer CSV lists {len(rows)} monthly files; newest file is {fname} with UploadDate {upload_str} ({lag_days} days before observation).",
                "source_url": ca_url,
                "snapshot_sha256": ca_snap["snapshot_sha256"],
                "ledger_index": ca_snap["ledger_index"],
                "observed_at": ca_snap["observed_at"],
            }
        )
        records.append(
            {
                "id": "us-ca/open-fiscal-checkbook",
                "schema_version": "oc4ids-aligned/0.2",
                "record_type": "checkbook_feed",
                "jurisdiction_level": "state",
                "jurisdiction_name": "California (State)",
                "tax_region": "US-CA",
                "title": f"California Open FI$Cal Monthly Vendor Checkbook (newest: {fname})",
                "original_budget": NR,
                "current_cost": NR,
                "contractors": NR,
                "completion_deadline": NR,
                "actual_progress": NR,
                "transparency_accessibility": "bulk_csv",
                "machine_readable": True,
                "http_status": st_ca,
                "notes": f"Bulk CSV pointer lists {len(rows)} monthly files; newest file {fname} ({newest.get('FileSize', NR)}) uploaded {upload_str}. Vendor payments only; no project budgets or deadlines.",
                "source_url": ca_url,
                "snapshot_sha256": ca_snap["snapshot_sha256"],
                "ledger_index": ca_snap["ledger_index"],
                "observed_at": ca_snap["observed_at"],
            }
        )

    # 2. New York City Capital Projects Dashboard (Socrata fb86-vt7u)
    nyc_url = "https://data.cityofnewyork.us/resource/fb86-vt7u.json?$where=reporting_period='202609'&$order=total_budget+DESC&$limit=5"
    raw_nyc, hdr_nyc, st_nyc, _ = fetch_raw(nyc_url, timeout=30)
    nyc_snap = ledger.record_snapshot("nyc_capital_projects_fb86_vt7u", raw_nyc, nyc_url, st_nyc, hdr_nyc)

    if st_nyc == 200:
        nyc_rows = json.loads(raw_nyc)
        fms_dates = [parse_iso_date(r.get("fms_data_date")) for r in nyc_rows if r.get("fms_data_date")]
        fms_dates = [d for d in fms_dates if d is not None]
        latest_fms = max(fms_dates) if fms_dates else None
        fms_lag = (today - latest_fms).days if latest_fms else None

        clocks.append(
            {
                "id": "us-ny-nyc/capital-projects-fms-freshness",
                "entity": "NYC Capital Projects Dashboard (FMS Financial Data)",
                "jurisdiction": "New York City, New York",
                "jurisdiction_level": "city",
                "tax_region": "US-NY-NYC",
                "period": "reporting_period-202609",
                "expected_due_date": NR,
                "actual_publish_date": latest_fms.isoformat() if latest_fms else NR,
                "lag_days": fms_lag,
                "status": "stale_file" if (fms_lag is not None and fms_lag > 90) else "on_time",
                "transparency_accessibility": "api",
                "machine_readable": True,
                "http_status": st_nyc,
                "detail": f"Socrata fb86-vt7u active reporting_period 202609 carries fms_data_date {latest_fms.isoformat() if latest_fms else NR} ({fms_lag} days before observation).",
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
                    "current_cost": {
                        "value": budget,
                        "currency": "USD",
                        "basis": "NYC Capital Projects Dashboard total_budget (FMS)",
                        "outlays_to_date": spend,
                    },
                    "contractors": NR,
                    "completion_deadline": NR,
                    "actual_progress": {
                        "physical_percent": NR,
                        "phase": r.get("current_phase") or NR,
                        "financial_share_spent": share,
                    },
                    "transparency_accessibility": "api",
                    "machine_readable": True,
                    "http_status": st_nyc,
                    "notes": f"Managing agency: {r.get('managing_agency', NR)}; Borough: {r.get('borough', NR)}; reporting_period: {r.get('reporting_period', NR)}; fms_data_date: {str(r.get('fms_data_date', NR))[:10]}. Contractors and physical percent complete not reported in this dataset.",
                    "source_url": nyc_url,
                    "snapshot_sha256": nyc_snap["snapshot_sha256"],
                    "ledger_index": nyc_snap["ledger_index"],
                    "observed_at": nyc_snap["observed_at"],
                }
            )

    # 3. City of Chicago Contracts (Socrata rsxa-ify5)
    chi_url = "https://data.cityofchicago.org/resource/rsxa-ify5.json?$where=award_amount>1000000&$order=approval_date+DESC&$limit=5"
    raw_chi, hdr_chi, st_chi, _ = fetch_raw(chi_url, timeout=30)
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
                "lag_days": app_lag,
                "status": "stale_file" if (app_lag is not None and app_lag > 60) else "on_time",
                "transparency_accessibility": "api",
                "machine_readable": True,
                "http_status": st_chi,
                "detail": f"Socrata rsxa-ify5 newest >$1M contract approval_date is {latest_app.isoformat() if latest_app else NR} ({app_lag} days before observation).",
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
                    "current_cost": {
                        "value": amt,
                        "currency": "USD",
                        "basis": f"Chicago contract award_amount (revision {rev})",
                        "outlays_to_date": NR,
                    },
                    "contractors": [r["vendor_name"]] if r.get("vendor_name") else NR,
                    "completion_deadline": {
                        "value": str(r.get("end_date"))[:10],
                        "basis": "contract end_date",
                    } if r.get("end_date") else NR,
                    "actual_progress": NR,
                    "transparency_accessibility": "api",
                    "machine_readable": True,
                    "http_status": st_chi,
                    "notes": f"Department: {r.get('department', NR)}; approval_date: {str(r.get('approval_date', NR))[:10]}; procurement_type: {r.get('procurement_type', NR)}. Actual spend and physical progress not reported in contract registry.",
                    "source_url": chi_url,
                    "snapshot_sha256": chi_snap["snapshot_sha256"],
                    "ledger_index": chi_snap["ledger_index"],
                    "observed_at": chi_snap["observed_at"],
                }
            )

    return records, clocks
