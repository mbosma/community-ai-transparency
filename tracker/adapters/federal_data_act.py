"""US Federal adapter: DATA Act certification clock and featured awards."""
from __future__ import annotations

import datetime as dt
import json
from typing import Any, Callable, Dict, List, Optional, Tuple

from ledger import HashChainedLedger
from adapters.clock_status import status_from_dates
from adapters.common import NR, fetch_raw, parse_iso_date, today_utc
from adapters.federal_calendar import in_weekend_or_holiday_window

FEATURED_AWARDS = [
    ("ASST_NON_NY-2024-015_069", "Hudson Tunnel Project (FTA grant NY-2024-015)"),
    ("ASST_NON_NJ-2021-001_069", "Portal North Bridge FFGA (FTA grant NJ-2021-001)"),
]
QUARTER_MONTHS = {1: 3, 2: 6, 3: 9, 4: 12}
FetchFn = Callable[..., Tuple[bytes, Dict[str, str], Optional[int], Optional[str]]]


def _date_only(value: Any) -> Optional[str]:
    parsed = parse_iso_date(str(value) if value else None)
    return parsed.isoformat() if parsed else None


def select_quarter_period(periods: List[Dict[str, Any]], quarter: int) -> Dict[str, Any]:
    """Pick the quarterly period for a quarter. Input order cannot change the result."""
    month = QUARTER_MONTHS[quarter]
    quarterly = [p for p in periods if p.get("quarter") == quarter and p.get("quarterly") is True]
    if quarterly:
        quarterly.sort(key=lambda p: (int(p.get("period") or 0), str(p.get("quarterly"))))
        return quarterly[0]
    month_matches = [p for p in periods if int(p.get("period") or 0) == month]
    month_matches.sort(key=lambda p: (0 if p.get("quarterly") else 1, int(p.get("period") or 0)))
    return month_matches[0] if month_matches else {}


def due_dates_from_periods(payload: Dict[str, Any], fiscal_year: int = 2026) -> Dict[int, str]:
    due: Dict[int, str] = {}
    for p in payload.get("available_periods", []):
        if p.get("submission_fiscal_year") == fiscal_year and p.get("is_quarter") is True:
            quarter = int(p.get("submission_fiscal_quarter") or 0)
            if quarter:
                due[quarter] = str(p.get("certification_due_date", NR))[:10]
    return due


def collect_paginated(
    fetch: FetchFn,
    base_url: str,
    ledger: HashChainedLedger,
    snapshot_prefix: str,
    timeout: int = 45,
) -> Dict[str, Any]:
    pages: List[Dict[str, Any]] = []
    results: List[Dict[str, Any]] = []
    seen_pages = set()
    expected_total = None
    complete = True
    error = None
    page = 1
    last_status = None
    while True:
        url = f"{base_url}&page={page}" if "?" in base_url else f"{base_url}?page={page}"
        raw, headers, status, err = fetch(url, timeout=timeout)
        last_status = status
        ledger.record_snapshot(f"{snapshot_prefix}_page_{page}", raw, url, status, headers)
        if status != 200:
            complete = False
            error = err or f"HTTP {status}"
            break
        try:
            payload = json.loads(raw)
        except Exception as exc:
            complete = False
            error = f"invalid JSON: {exc}"
            break
        meta = payload.get("page_metadata") or {}
        page_no = meta.get("page", page)
        if page_no in seen_pages:
            complete = False
            error = f"repeated page {page_no}"
            break
        seen_pages.add(page_no)
        total = meta.get("total")
        if expected_total is None:
            expected_total = total
        elif total != expected_total:
            complete = False
            error = f"page_metadata.total changed from {expected_total} to {total}"
            break
        pages.append(payload)
        results.extend(payload.get("results", []))
        if not meta.get("hasNext"):
            break
        page += 1
    if complete and expected_total is not None and len(results) != int(expected_total):
        complete = False
        error = f"collected {len(results)} results but page_metadata.total is {expected_total}"
    return {
        "pages": pages,
        "results": results,
        "complete": complete,
        "error": error,
        "expected_total": expected_total,
        "last_status": last_status,
    }


def fetch_submission_history(
    fetch: FetchFn,
    ledger: HashChainedLedger,
    toptier: str,
    fiscal_year: int,
    period: int,
) -> Dict[str, Any]:
    base = (
        f"https://api.usaspending.gov/api/v2/reporting/agencies/"
        f"{toptier}/{fiscal_year}/{period}/submission_history/?limit=50"
    )
    collected = collect_paginated(fetch, base, ledger, f"usaspending_history_{toptier}_{period}")
    pubs = []
    certs = []
    for row in collected["results"]:
        pub = _date_only(row.get("publication_date"))
        cert = _date_only(row.get("certification_date"))
        if pub:
            pubs.append(pub)
        if cert:
            certs.append(cert)
    collected["first_publication_date"] = min(pubs) if pubs else NR
    collected["latest_publication_date"] = max(pubs) if pubs else NR
    collected["first_certification_date"] = min(certs) if certs else NR
    collected["latest_certification_date"] = max(certs) if certs else NR
    collected["submission_count"] = len(collected["results"])
    return collected


def classify_certification_event(
    due_str: str,
    first_cert: str,
    latest_cert: str,
    today: Optional[dt.date] = None,
    history_complete: bool = True,
    history_error: Optional[str] = None,
    collection_complete: bool = True,
    history_required: bool = False,
) -> Tuple[str, Optional[int], str]:
    today = today or today_utc()
    due_dt = parse_iso_date(due_str)
    first_dt = parse_iso_date(first_cert)
    if not collection_complete:
        return "observed", None, "Agency collection is incomplete; lateness is not computed."
    if history_required and not history_complete:
        status = "client_request_failed" if history_error else "observed"
        return status, None, f"Submission history incomplete ({history_error or 'unknown'}); lateness is not computed."
    if first_dt is None:
        if due_dt is not None and today > due_dt:
            return "no_date_recorded", None, "No certification_date recorded in the API response at snapshot time."
        return "observed", None, "No certification_date recorded in the API response at snapshot time."
    if due_dt and in_weekend_or_holiday_window(due_dt, first_dt):
        return (
            "undetermined",
            None,
            f"First certification {first_cert} falls after a weekend or federal-holiday due date "
            f"{due_str} and on or before the next business day; lateness is not determined.",
        )
    status, lag = status_from_dates(due_str, first_cert)
    if status == "late":
        detail = f"First certification {first_cert} is {lag} calendar days after due date {due_str}."
    elif status == "on_time":
        detail = f"First certification {first_cert} is on or before due date {due_str}."
    else:
        detail = "Certification date recorded; due date not reported."
    if latest_cert not in (None, NR, first_cert):
        detail += f" Later certification recorded on {latest_cert}; later submissions are not treated as lateness."
    return status, lag, detail


def run(
    ledger: HashChainedLedger,
    fetch: FetchFn = fetch_raw,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    records: List[Dict[str, Any]] = []
    clocks: List[Dict[str, Any]] = []
    today = today_utc()

    sp_url = "https://api.usaspending.gov/api/v2/references/submission_periods/"
    raw_sp, hdr_sp, st_sp, _ = fetch(sp_url, timeout=45)
    ledger.record_snapshot("usaspending_submission_periods", raw_sp, sp_url, st_sp, hdr_sp)
    due_by_quarter: Dict[int, str] = {}
    if st_sp == 200:
        due_by_quarter = due_dates_from_periods(json.loads(raw_sp), 2026)

    collected = collect_paginated(
        fetch,
        "https://api.usaspending.gov/api/v2/reporting/agencies/publish_dates/?fiscal_year=2026&limit=10",
        ledger,
        "usaspending_fy2026_publish_dates",
    )
    collection_complete = bool(collected["complete"] and st_sp == 200)

    for ag in collected["results"]:
        toptier = ag.get("toptier_code", "unknown")
        name = ag.get("agency_name", "Unknown Federal Agency")
        periods = ag.get("periods") or []
        for quarter, month in QUARTER_MONTHS.items():
            q_label = f"FY2026-Q{quarter}"
            due_str = due_by_quarter.get(quarter, NR)
            p_info = select_quarter_period(periods, quarter)
            sub_dates = p_info.get("submission_dates") or {}
            latest_pub = _date_only(sub_dates.get("publication_date")) or NR
            latest_cert = _date_only(sub_dates.get("certification_date")) or NR
            first_pub = latest_pub
            first_cert = latest_cert
            submission_count = 1 if latest_cert != NR else 0
            history_complete = True
            history_error = None
            history_required = False
            listing_cert = latest_cert
            source_url = "https://api.usaspending.gov/api/v2/reporting/agencies/publish_dates/?fiscal_year=2026&limit=10"
            snap_sha = None
            ledger_index = None
            observed_at = None
            due_dt = parse_iso_date(due_str)
            latest_dt = parse_iso_date(latest_cert)
            if collection_complete and due_dt and latest_dt and latest_dt > due_dt:
                history_required = True
                history = fetch_submission_history(fetch, ledger, str(toptier), 2026, month)
                history_complete = bool(history["complete"])
                history_error = history.get("error")
                if history_complete and (
                    history["submission_count"] == 0 or history["first_certification_date"] == NR
                ):
                    history_complete = False
                    history_error = history_error or "history has no certification date"
                if history_complete:
                    first_pub = history["first_publication_date"]
                    first_cert = history["first_certification_date"]
                    latest_pub = history["latest_publication_date"] if history["latest_publication_date"] != NR else latest_pub
                    latest_cert = history["latest_certification_date"] if history["latest_certification_date"] != NR else latest_cert
                    submission_count = history["submission_count"]
                else:
                    first_cert = listing_cert
                    latest_cert = listing_cert
                source_url = (
                    f"https://api.usaspending.gov/api/v2/reporting/agencies/"
                    f"{toptier}/2026/{month}/submission_history/?limit=50"
                )
            status, lag_days, detail = classify_certification_event(
                due_str,
                first_cert,
                latest_cert,
                today=today,
                history_complete=history_complete,
                history_error=history_error,
                collection_complete=collection_complete,
                history_required=history_required,
            )
            # Snapshot identity is filled after the loop from the first page if needed.
            clocks.append(
                {
                    "id": f"us-fed/data-act/{toptier}/{q_label}",
                    "entity": name,
                    "jurisdiction": "United States (Federal)",
                    "jurisdiction_level": "federal",
                    "tax_region": "US-FED",
                    "period": q_label,
                    "event_type": "certification",
                    "expected_due_date": due_str,
                    "actual_publish_date": first_pub if first_pub else NR,
                    "first_publication_date": first_pub if first_pub else NR,
                    "first_certification_date": first_cert if first_cert else NR,
                    "latest_publication_date": latest_pub if latest_pub else NR,
                    "latest_certification_date": latest_cert if latest_cert else NR,
                    "submission_count": submission_count,
                    "lag_days": lag_days,
                    "status": status,
                    "transparency_accessibility": "api",
                    "machine_readable": collection_complete,
                    "http_status": collected.get("last_status"),
                    "collection_complete": collection_complete,
                    "detail": detail,
                    "source_url": source_url,
                    "snapshot_sha256": snap_sha,
                    "ledger_index": ledger_index,
                    "observed_at": observed_at,
                }
            )

    # Attach ledger identity from the first successful publish-dates page snapshot.
    # The ledger records snapshots in order; locate the first publish-dates page.
    # Callers verify hashes later. Use the most recent matching snapshot via a second pass over files.
    _attach_snapshot_identity(ledger, clocks)

    for award_id, label in FEATURED_AWARDS:
        a_url = f"https://api.usaspending.gov/api/v2/awards/{award_id}/"
        raw_a, hdr_a, st_a, _ = fetch(a_url, timeout=45)
        a_snap = ledger.record_snapshot(f"usaspending_award_{award_id}", raw_a, a_url, st_a, hdr_a)
        t_url = "https://api.usaspending.gov/api/v2/transactions/"
        raw_t, hdr_t, st_t, _ = fetch(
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
                "original_budget": NR,
                "current_cost": NR,
                "initial_award_obligation": initial_ob,
                "award_obligations_to_date": total_ob,
                "award_outlays_to_date": total_outlay,
                "award_performance_end": pop.get("end_date") or NR,
                "contractors": {
                    "prime_recipient": recip.get("recipient_name", NR),
                    "recipient_uei": recip.get("recipient_uei", NR),
                    "construction_contractors": NR,
                    "subaward_count": aw.get("subaward_count", NR),
                },
                "completion_deadline": NR,
                "actual_progress": NR,
                "transparency_accessibility": "api",
                "machine_readable": True,
                "http_status": st_a,
                "notes": (
                    f"Award-level record ({len(tx)} transactions; tx snapshot {t_snap['snapshot_sha256'][:12]}). "
                    "Physical progress is not reported in USAspending."
                ),
                "source_url": a_url,
                "snapshot_sha256": a_snap["snapshot_sha256"],
                "ledger_index": a_snap["ledger_index"],
                "observed_at": a_snap["observed_at"],
            }
        )
    return records, clocks


def _attach_snapshot_identity(ledger: HashChainedLedger, clocks: List[Dict[str, Any]]) -> None:
    entries = []
    log_path = getattr(ledger, "log_path", None)
    if not log_path:
        return
    try:
        with open(log_path, "r", encoding="utf-8") as handle:
            entries = [json.loads(line) for line in handle if line.strip()]
    except OSError:
        return
    snapshots = [entry for entry in entries if entry.get("entry_type") == "snapshot"]
    first_publish = next((entry for entry in snapshots if "publish_dates" in str(entry.get("source_url"))), None)
    for clock in clocks:
        source = str(clock.get("source_url") or "")
        entry = next((item for item in reversed(snapshots) if str(item.get("source_url", "")).startswith(source.split("&page=")[0])), None)
        if entry is None:
            entry = first_publish
        if not entry:
            continue
        clock["snapshot_sha256"] = entry.get("payload_sha256")
        clock["ledger_index"] = entry.get("index")
        clock["observed_at"] = entry.get("logged_at")
        clock["http_status"] = entry.get("http_status")
