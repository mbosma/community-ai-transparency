"""US Federal adapter: USAspending FY2026 DATA Act quarterly certification lag clock + major awards."""
import datetime as dt
import json
from typing import Any, Dict, List, Optional, Tuple

from ledger import HashChainedLedger
from adapters.clock_status import status_from_dates
from adapters.common import NR, fetch_raw, parse_iso_date, today_utc


def classify_certification(
    cert_raw: Any,
    due_str: str,
    today: Optional[dt.date] = None,
    q_label: str = "",
) -> Tuple[str, Optional[int], str, str]:
    today = today or today_utc()
    due_dt = parse_iso_date(due_str)
    cert_dt = parse_iso_date(cert_raw)
    if cert_dt is None:
        actual_str = NR
        if due_dt is not None and today > due_dt:
            return (
                "no_date_recorded",
                None,
                actual_str,
                f"No {q_label} certification_date recorded in the API response at snapshot time.",
            )
        return (
            "observed",
            None,
            actual_str,
            f"No {q_label} certification_date recorded in the API response at snapshot time.",
        )
    actual_str = cert_dt.isoformat()
    status, lag_days = status_from_dates(due_str, actual_str)
    if status == "late":
        detail = f"Certified {lag_days} calendar days after published quarterly certification due date ({due_str})."
    elif status == "on_time":
        detail = f"Certified on or before quarterly certification due date ({due_str})."
    else:
        detail = "Certification date recorded; quarterly due date not reported."
    return status, lag_days, actual_str, detail

FEATURED_AWARDS = [
    ("ASST_NON_NY-2024-015_069", "Hudson Tunnel Project (FTA grant NY-2024-015)"),
    ("ASST_NON_NJ-2021-001_069", "Portal North Bridge FFGA (FTA grant NJ-2021-001)"),
]


def run(ledger: HashChainedLedger) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    records: List[Dict[str, Any]] = []
    clocks: List[Dict[str, Any]] = []

    # 1. FY2026 submission periods (authoritative quarterly certification due dates)
    sp_url = "https://api.usaspending.gov/api/v2/references/submission_periods/"
    raw_sp, hdr_sp, st_sp, _ = fetch_raw(sp_url, timeout=45)
    ledger.record_snapshot("usaspending_submission_periods", raw_sp, sp_url, st_sp, hdr_sp)

    due_by_quarter: Dict[int, str] = {}
    if st_sp == 200:
        for p in json.loads(raw_sp).get("available_periods", []):
            if p.get("submission_fiscal_year") == 2026 and p.get("is_quarter"):
                due_by_quarter[int(p["submission_fiscal_month"])] = str(p.get("certification_due_date", NR))[:10]

    # 2. FY2026 agency publish/certification dates (all pages, all agencies)
    all_pages: List[Dict[str, Any]] = []
    all_agencies: List[Dict[str, Any]] = []
    last_hdr: Dict[str, str] = {}
    last_st: Any = None
    pg = 1
    while True:
        u = f"https://api.usaspending.gov/api/v2/reporting/agencies/publish_dates/?fiscal_year=2026&limit=10&page={pg}"
        raw_p, hdr_p, st_p, _ = fetch_raw(u, timeout=45)
        last_hdr, last_st = hdr_p, st_p
        if st_p != 200:
            break
        d = json.loads(raw_p)
        all_pages.append(d)
        all_agencies.extend(d.get("results", []))
        if not d.get("page_metadata", {}).get("hasNext"):
            break
        pg += 1

    pd_url = "https://api.usaspending.gov/api/v2/reporting/agencies/publish_dates/?fiscal_year=2026&limit=10&page=1..N"
    pd_snap = ledger.record_snapshot(
        "usaspending_fy2026_publish_dates_allpages",
        json.dumps(all_pages, sort_keys=True).encode("utf-8"),
        pd_url,
        last_st,
        last_hdr,
    )

    quarter_map = {3: "FY2026-Q1", 6: "FY2026-Q2", 9: "FY2026-Q3", 12: "FY2026-Q4"}
    for ag in all_agencies:
        toptier = ag.get("toptier_code", "unknown")
        name = ag.get("agency_name", "Unknown Federal Agency")
        per_by_month = {int(p["period"]): p for p in ag.get("periods", []) if p.get("period") is not None}
        for q_month, q_label in quarter_map.items():
            due_str = due_by_quarter.get(q_month, NR)
            p_info = per_by_month.get(q_month, {})
            sub_dates = p_info.get("submission_dates") or {}
            cert_raw = sub_dates.get("certification_date")
            status, lag_days, actual_str, detail = classify_certification(
                cert_raw, due_str, today=today_utc(), q_label=f"FY2026 {q_label}"
            )

            clocks.append(
                {
                    "id": f"us-fed/data-act/{toptier}/{q_label}",
                    "entity": name,
                    "jurisdiction": "United States (Federal)",
                    "jurisdiction_level": "federal",
                    "tax_region": "US-FED",
                    "period": q_label,
                    "expected_due_date": due_str,
                    "actual_publish_date": actual_str,
                    "lag_days": lag_days,
                    "status": status,
                    "transparency_accessibility": "api",
                    "machine_readable": True,
                    "http_status": last_st,
                    "detail": detail,
                    "source_url": pd_url,
                    "snapshot_sha256": pd_snap["snapshot_sha256"],
                    "ledger_index": pd_snap["ledger_index"],
                    "observed_at": pd_snap["observed_at"],
                }
            )

    # 3. Featured major federal awards (OC4IDS-aligned with explicit not_reported for missing fields)
    for award_id, label in FEATURED_AWARDS:
        a_url = f"https://api.usaspending.gov/api/v2/awards/{award_id}/"
        raw_a, hdr_a, st_a, _ = fetch_raw(a_url, timeout=45)
        a_snap = ledger.record_snapshot(f"usaspending_award_{award_id}", raw_a, a_url, st_a, hdr_a)

        t_url = "https://api.usaspending.gov/api/v2/transactions/"
        raw_t, hdr_t, st_t, _ = fetch_raw(
            t_url,
            body={"award_id": award_id, "limit": 100, "page": 1, "sort": "action_date", "order": "asc"},
            timeout=45,
        )
        t_snap = ledger.record_snapshot(f"usaspending_tx_{award_id}", raw_t, t_url, st_t, hdr_t)

        if st_a != 200:
            continue
        aw = json.loads(raw_a)
        tx = sorted(json.loads(raw_t).get("results", []), key=lambda x: x.get("action_date") or "") if st_t == 200 else []
        initial_ob = tx[0].get("federal_action_obligation", NR) if tx else NR
        total_ob = aw.get("total_obligation", NR)
        total_outlay = aw.get("total_outlay", NR)
        fin_share = (
            round(float(total_outlay) / float(total_ob), 4)
            if isinstance(total_outlay, (int, float)) and isinstance(total_ob, (int, float)) and total_ob > 0
            else NR
        )
        pop = aw.get("period_of_performance") or {}
        recip = aw.get("recipient") or {}

        records.append(
            {
                "id": f"us-fed/award/{award_id}",
                "schema_version": "oc4ids-aligned/0.2",
                "record_type": "federal_award",
                "jurisdiction_level": "federal",
                "jurisdiction_name": "United States (Federal)",
                "tax_region": "US-FED",
                "title": label,
                "original_budget": {
                    "value": initial_ob,
                    "currency": "USD",
                    "basis": "federal obligation on earliest USAspending transaction; not full multi-source project budget",
                },
                "current_cost": {
                    "value": total_ob,
                    "currency": "USD",
                    "basis": "total federal obligation to date on this award",
                    "outlays_to_date": total_outlay,
                },
                "contractors": {
                    "prime_recipient": recip.get("recipient_name", NR),
                    "recipient_uei": recip.get("recipient_uei", NR),
                    "construction_contractors": NR,
                    "subaward_count": aw.get("subaward_count", NR),
                },
                "completion_deadline": {
                    "value": pop.get("end_date") or NR,
                    "basis": "grant period of performance end_date, not construction completion date",
                },
                "actual_progress": {
                    "physical_percent": NR,
                    "phase": NR,
                    "financial_share_spent": fin_share,
                },
                "transparency_accessibility": "api",
                "machine_readable": True,
                "http_status": st_a,
                "notes": f"Award-level record ({len(tx)} transactions; tx snapshot {t_snap['snapshot_sha256'][:12]}). Physical progress and construction contractors are not reported in USAspending.",
                "source_url": a_url,
                "snapshot_sha256": a_snap["snapshot_sha256"],
                "ledger_index": a_snap["ledger_index"],
                "observed_at": a_snap["observed_at"],
            }
        )

    return records, clocks
