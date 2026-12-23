"""Neutral clock-status helpers. Lag is computed only from two source dates."""
from __future__ import annotations

import datetime as dt
from typing import Any, Dict, Optional, Tuple

from adapters.common import NR, parse_iso_date

REAL_DATE_LEN = 10


def is_real_date(value: Any) -> bool:
    if not value or value == NR:
        return False
    return parse_iso_date(str(value)) is not None


def compute_lag_days(expected_due_date: Any, actual_publish_date: Any) -> Optional[int]:
    due = parse_iso_date(str(expected_due_date) if expected_due_date else None)
    published = parse_iso_date(str(actual_publish_date) if actual_publish_date else None)
    if due is None or published is None:
        return None
    return (published - due).days


def status_from_dates(expected_due_date: Any, actual_publish_date: Any) -> Tuple[str, Optional[int]]:
    lag = compute_lag_days(expected_due_date, actual_publish_date)
    if lag is None:
        return "observed", None
    if lag > 0:
        return "late", lag
    return "on_time", lag


def fetch_failure_reason(
    http_status: Optional[int],
    fetch_error: Optional[str] = None,
    raw: Optional[bytes] = None,
    headers: Optional[Dict[str, str]] = None,
) -> Optional[str]:
    if fetch_error:
        return fetch_error
    if http_status is None:
        return "no HTTP response"
    if http_status != 200:
        return f"HTTP {http_status}"
    if raw is not None and raw == b"":
        return "empty body"
    headers = headers or {}
    length_raw = headers.get("Content-Length") or headers.get("content-length")
    if length_raw:
        try:
            expected = int(length_raw)
        except ValueError:
            expected = None
        if expected is not None and len(raw) < expected:
            return f"incomplete body: received {len(raw)} of {expected} bytes"
    return None


def clock_invariant_errors(event: Dict[str, Any]) -> list:
    errors = []
    due_ok = is_real_date(event.get("expected_due_date"))
    pub_ok = is_real_date(event.get("actual_publish_date"))
    lag = event.get("lag_days")
    status = event.get("status")
    if lag is not None and not (due_ok and pub_ok):
        errors.append(f"{event.get('id')}: lag_days set without both source dates")
    if lag is not None and due_ok and pub_ok:
        expected = compute_lag_days(event.get("expected_due_date"), event.get("actual_publish_date"))
        if lag != expected:
            errors.append(f"{event.get('id')}: lag_days {lag} != computed {expected}")
    if status == "late" and not (isinstance(lag, int) and lag > 0):
        errors.append(f"{event.get('id')}: late without lag_days > 0")
    if status == "on_time" and not (due_ok and pub_ok and isinstance(lag, int) and lag <= 0):
        errors.append(f"{event.get('id')}: on_time without both dates and lag_days <= 0")
    if status == "never_published":
        errors.append(f"{event.get('id')}: never_published is not a generated status")
    if event.get("transparency_accessibility") == "blocked_or_broken":
        errors.append(f"{event.get('id')}: blocked_or_broken is not a generated accessibility value")
    return errors
