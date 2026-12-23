"""Indiana stack adapter: Indiana State (Data Hub + Gateway), Tippecanoe County, and West Lafayette."""
import json
import re
from typing import Any, Dict, List, Tuple

from ledger import HashChainedLedger
from adapters.common import NR, fetch_raw, parse_iso_date, request_outcome_text, today_utc
from adapters.indiana_gateway import ingest_gateway


def run(ledger: HashChainedLedger, fetch=fetch_raw) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    records: List[Dict[str, Any]] = []
    clocks: List[Dict[str, Any]] = []
    today = today_utc()

    # 1. Indiana State: Indiana Data Hub CKAN API (Indiana Transparency Portal datasets)
    hub_url = "https://hub.mph.in.gov/api/3/action/package_search?q=transparency&rows=20"
    raw_hub, hdr_hub, st_hub, err_hub = fetch(hub_url, timeout=30)
    hub_snap = ledger.record_snapshot("indiana_data_hub_transparency", raw_hub, hub_url, st_hub, hdr_hub)

    if st_hub == 200:
        data = json.loads(raw_hub)
        results = data.get("result", {}).get("results", [])
        for pkg in results[:6]:
            title = pkg.get("title", "Untitled Indiana Dataset")
            org = (pkg.get("organization") or {}).get("title") or "State of Indiana"
            mod_raw = pkg.get("metadata_modified") or NR
            mod_dt = parse_iso_date(mod_raw)
            age_days = (today - mod_dt).days if mod_dt else None
            resources = pkg.get("resources") or []
            fmt = (resources[0].get("format") or "UNKNOWN").upper() if resources else "NONE"
            res_url = resources[0].get("url") if resources else hub_url
            status = "observed"
            acc = "bulk_csv" if fmt in ("CSV", "JSON") else "html_table"

            clocks.append(
                {
                    "id": f"us-in/data-hub/{pkg.get('name', pkg.get('id', 'pkg'))}",
                    "entity": f"{org}: {title}",
                    "jurisdiction": "Indiana (State)",
                    "jurisdiction_level": "state",
                    "tax_region": "US-IN",
                    "period": "catalog-metadata-freshness",
                    "expected_due_date": NR,
                    "actual_publish_date": mod_dt.isoformat() if mod_dt else NR,
                    "lag_days": None,
                    "status": status,
                    "transparency_accessibility": acc,
                    "machine_readable": fmt in ("CSV", "JSON", "XLSX"),
                    "http_status": st_hub,
                    "detail": f"Indiana Data Hub CKAN dataset ({fmt}); metadata_modified {mod_dt.isoformat() if mod_dt else NR} ({age_days} days before observation).",
                    "source_url": res_url or hub_url,
                    "snapshot_sha256": hub_snap["snapshot_sha256"],
                    "ledger_index": hub_snap["ledger_index"],
                    "observed_at": hub_snap["observed_at"],
                }
            )

        records.append(
            {
                "id": "us-in/state-transparency-hub",
                "schema_version": "oc4ids-aligned/0.2",
                "record_type": "checkbook_feed",
                "jurisdiction_level": "state",
                "jurisdiction_name": "Indiana (State)",
                "tax_region": "US-IN",
                "title": f"Indiana Transparency Portal via Indiana Data Hub ({len(results)} cataloged datasets)",
                "original_budget": NR,
                "current_cost": NR,
                "contractors": NR,
                "completion_deadline": NR,
                "actual_progress": NR,
                "transparency_accessibility": "api",
                "machine_readable": True,
                "http_status": st_hub,
                "notes": "CKAN metadata API returns live state financial datasets (Local Government Distributions, Assets Data, Purchase/Travel Card Data, Agency Cash Balance, COVID-19 Funds Transparency); project-level capital budgets and schedules are not reported in this feed.",
                "source_url": hub_url,
                "snapshot_sha256": hub_snap["snapshot_sha256"],
                "ledger_index": hub_snap["ledger_index"],
                "observed_at": hub_snap["observed_at"],
            }
        )
    else:
        outcome = request_outcome_text(st_hub, err_hub)
        clocks.append(
            {
                "id": "us-in/data-hub/probe",
                "entity": "Indiana Data Hub",
                "jurisdiction": "Indiana (State)",
                "jurisdiction_level": "state",
                "tax_region": "US-IN",
                "period": "catalog-probe",
                "expected_due_date": NR,
                "actual_publish_date": NR,
                "lag_days": None,
                "status": "client_request_failed",
                "transparency_accessibility": "client_fetch_failed",
                "machine_readable": None,
                "http_status": st_hub,
                "detail": f"Automated request from this client to the Indiana Data Hub CKAN API {outcome}.",
                "source_url": hub_url,
                "snapshot_sha256": hub_snap["snapshot_sha256"],
                "ledger_index": hub_snap["ledger_index"],
                "observed_at": hub_snap["observed_at"],
            }
        )

    # 2. Indiana Gateway (Statewide local gov financial filings covering West Lafayette & Tippecanoe County)
    gw_dl_url = "https://gateway.ifionline.org/public/download.aspx"
    raw_gw, hdr_gw, st_gw, err_gw = fetch(gw_dl_url, timeout=30)
    gw_snap = ledger.record_snapshot("indiana_gateway_download", raw_gw, gw_dl_url, st_gw, hdr_gw)

    gw_api_url = "https://gateway.ifionline.org/public/api.aspx"
    raw_gw_api, hdr_gw_api, st_gw_api, err_gw_api = fetch(gw_api_url, timeout=20)
    gw_api_snap = ledger.record_snapshot("indiana_gateway_api_probe", raw_gw_api, gw_api_url, st_gw_api, hdr_gw_api)

    gw_html = raw_gw.decode("utf-8", errors="ignore")
    has_2026 = "2026" in gw_html
    clocks.append(
        {
            "id": "us-in/gateway/local-gov-filings",
            "entity": "Indiana Gateway for Government Units (Statewide Local Filings)",
            "jurisdiction": "Indiana (Statewide Local Units: Counties, Cities, Schools)",
            "jurisdiction_level": "state",
            "tax_region": "US-IN",
            "period": "2026-portal-availability",
            "expected_due_date": NR,
            "actual_publish_date": NR,
            "lag_days": None,
            "status": "observed" if st_gw == 200 else "client_request_failed",
            "transparency_accessibility": "html_table" if st_gw == 200 else "client_fetch_failed",
            "machine_readable": False if st_gw == 200 else None,
            "http_status": st_gw,
            "detail": (
                (
                    f"Download portal {request_outcome_text(st_gw, err_gw)} (2026 option present: {has_2026}) is an ASP.NET WebForms page; "
                    f"a separate request for /public/api.aspx {request_outcome_text(st_gw_api, err_gw_api)} (snapshot {gw_api_snap['snapshot_sha256'][:12]}). "
                    "Pipe-delimited AFR, budget, and debt files are retrieved by posting the public download form."
                )
                if st_gw == 200
                else (
                    f"Automated request from this client to the Gateway download portal {request_outcome_text(st_gw, err_gw)}; "
                    f"/public/api.aspx {request_outcome_text(st_gw_api, err_gw_api)} (snapshot {gw_api_snap['snapshot_sha256'][:12]})."
                )
            ),
            "source_url": gw_dl_url,
            "snapshot_sha256": gw_snap["snapshot_sha256"],
            "ledger_index": gw_snap["ledger_index"],
            "observed_at": gw_snap["observed_at"],
        }
    )

    # 3. Tippecanoe County, IN (County Transparency & Budget Archive probe)
    tipp_url = "https://www.tippecanoe.in.gov/Archive.aspx?AMID=40"
    raw_tipp, hdr_tipp, st_tipp, err_tipp = fetch(tipp_url, timeout=30)
    tipp_snap = ledger.record_snapshot("tippecanoe_county_budget_archive", raw_tipp, tipp_url, st_tipp, hdr_tipp)
    tipp_html = raw_tipp.decode("utf-8", errors="ignore")
    adid_matches = sorted(set(re.findall(r"Archive\.aspx\?ADID=(\d+)", tipp_html, flags=re.IGNORECASE)))

    records.append(
        {
            "id": "us-in-tippecanoe/budget-transparency-portal",
            "schema_version": "oc4ids-aligned/0.2",
            "record_type": "jurisdiction_portal_probe",
            "jurisdiction_level": "county",
            "jurisdiction_name": "Tippecanoe County, Indiana",
            "tax_region": "US-IN-TIPPECANOE",
            "title": "Tippecanoe County Budget Archive & Transparency Portal",
            "original_budget": NR,
            "current_cost": NR,
            "contractors": NR,
            "completion_deadline": NR,
            "actual_progress": NR,
            "transparency_accessibility": "pdf_only" if st_tipp == 200 else "client_fetch_failed",
            "machine_readable": False if st_tipp == 200 else None,
            "http_status": st_tipp,
            "notes": (
                (
                    f"Automated request from this client {request_outcome_text(st_tipp, err_tipp)} with {len(adid_matches)} archive document links. "
                    "Statewide local filings are also published through Indiana Gateway bulk files."
                )
                if st_tipp == 200
                else (
                    f"Automated request from this client {request_outcome_text(st_tipp, err_tipp)}. "
                    "Archive document links could not be read from this request. "
                    "Statewide local filings are also published through Indiana Gateway bulk files."
                )
            ),
            "source_url": tipp_url,
            "snapshot_sha256": tipp_snap["snapshot_sha256"],
            "ledger_index": tipp_snap["ledger_index"],
            "observed_at": tipp_snap["observed_at"],
        }
    )
    clocks.append(
        {
            "id": "us-in-tippecanoe/transparency-accessibility",
            "entity": "Tippecanoe County, Indiana",
            "jurisdiction": "Tippecanoe County, Indiana",
            "jurisdiction_level": "county",
            "tax_region": "US-IN-TIPPECANOE",
            "period": "portal-probe",
            "expected_due_date": NR,
            "actual_publish_date": NR,
            "lag_days": None,
            "status": "observed" if st_tipp == 200 else "client_request_failed",
            "transparency_accessibility": "pdf_only" if st_tipp == 200 else "client_fetch_failed",
            "machine_readable": False if st_tipp == 200 else None,
            "http_status": st_tipp,
            "detail": (
                (
                    f"Automated request from this client to the Tippecanoe County budget archive {request_outcome_text(st_tipp, err_tipp)} "
                    f"with {len(adid_matches)} archive document links in the response body."
                )
                if st_tipp == 200
                else (
                    f"Automated request from this client to the Tippecanoe County budget archive {request_outcome_text(st_tipp, err_tipp)}. "
                    "Archive document links could not be read from this request."
                )
            ),
            "source_url": tipp_url,
            "snapshot_sha256": tipp_snap["snapshot_sha256"],
            "ledger_index": tipp_snap["ledger_index"],
            "observed_at": tipp_snap["observed_at"],
        }
    )

    # 4. West Lafayette, IN (City portal probe)
    wl_url = "https://www.westlafayette.in.gov/"
    raw_wl, hdr_wl, st_wl, err_wl = fetch(wl_url, timeout=20)
    wl_snap = ledger.record_snapshot("west_lafayette_city_portal", raw_wl, wl_url, st_wl, hdr_wl)

    records.append(
        {
            "id": "us-in-west-lafayette/city-portal",
            "schema_version": "oc4ids-aligned/0.2",
            "record_type": "jurisdiction_portal_probe",
            "jurisdiction_level": "city",
            "jurisdiction_name": "West Lafayette, Indiana",
            "tax_region": "US-IN-WEST-LAFAYETTE",
            "title": "City of West Lafayette Public Web Portal",
            "original_budget": NR,
            "current_cost": NR,
            "contractors": NR,
            "completion_deadline": NR,
            "actual_progress": NR,
            "transparency_accessibility": "html_table" if st_wl == 200 else "client_fetch_failed",
            "machine_readable": False if st_wl == 200 else None,
            "http_status": st_wl,
            "notes": (
                f"Automated request from this client {request_outcome_text(st_wl, err_wl or 'ok')}. "
                "This records the client request outcome only. West Lafayette budget, disbursement, and debt line items are read from Indiana Gateway bulk files."
            ),
            "source_url": wl_url,
            "snapshot_sha256": wl_snap["snapshot_sha256"],
            "ledger_index": wl_snap["ledger_index"],
            "observed_at": wl_snap["observed_at"],
        }
    )
    clocks.append(
        {
            "id": "us-in-west-lafayette/transparency-accessibility",
            "entity": "City of West Lafayette, Indiana",
            "jurisdiction": "West Lafayette, Indiana",
            "jurisdiction_level": "city",
            "tax_region": "US-IN-WEST-LAFAYETTE",
            "period": "portal-probe",
            "expected_due_date": NR,
            "actual_publish_date": NR,
            "lag_days": None,
            "status": "observed" if st_wl == 200 else "client_request_failed",
            "transparency_accessibility": "html_table" if st_wl == 200 else "client_fetch_failed",
            "machine_readable": False if st_wl == 200 else None,
            "http_status": st_wl,
            "detail": (
                f"Automated request from this client to westlafayette.in.gov {request_outcome_text(st_wl, err_wl or 'response received')}. "
                "This records the client request outcome only. Municipal line items are taken from Indiana Gateway bulk files."
            ),
            "source_url": wl_url,
            "snapshot_sha256": wl_snap["snapshot_sha256"],
            "ledger_index": wl_snap["ledger_index"],
            "observed_at": wl_snap["observed_at"],
        }
    )

    # 5. Indiana Gateway bulk pipe-delimited files for West Lafayette and Tippecanoe County
    try:
        gw_records, gw_clocks = ingest_gateway(ledger)
        records.extend(gw_records)
        clocks.extend(gw_clocks)
    except Exception as exc:
        clocks.append(
            {
                "id": "us-in/gateway/bulk-ingest-error",
                "entity": "Indiana Gateway bulk file ingest",
                "jurisdiction": "Indiana (Statewide Local Units: Counties, Cities, Schools)",
                "jurisdiction_level": "state",
                "tax_region": "US-IN",
                "period": "bulk-ingest",
                "expected_due_date": NR,
                "actual_publish_date": NR,
                "lag_days": None,
                "status": "client_request_failed",
                "transparency_accessibility": "client_fetch_failed",
                "machine_readable": None,
                "http_status": None,
                "detail": f"Gateway bulk ingest failed without stopping the remaining pipeline: {type(exc).__name__}: {exc}",
                "source_url": gw_dl_url,
                "snapshot_sha256": gw_snap["snapshot_sha256"],
                "ledger_index": gw_snap["ledger_index"],
                "observed_at": gw_snap["observed_at"],
            }
        )

    return records, clocks
