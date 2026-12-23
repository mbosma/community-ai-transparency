"""Neutral clock-status helpers. Lag is computed only from two source dates."""
from __future__ import annotations

import datetime as dt
from typing import Any, Dict, Optional, Tuple

from adapters.common import NR, parse_iso_date


def is_real_date(value: Any) -> bool:
    if not value or value == NR:
        return False
    return parse_iso_date(str(value)) is not None


def compute_lag_days(expected_due_date: Any, actual_date: Any) -> Optional[int]:
    due = parse_iso_date(str(expected_due_date) if expected_due_date else None)
    published = parse_iso_date(str(actual_date) if actual_date else None)
    if due is None or published is None:
        return None
    return (published - due).days


def status_from_dates(expected_due_date: Any, actual_date: Any) -> Tuple[str, Optional[int]]:
    lag = compute_lag_days(expected_due_date, actual_date)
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
        if expected is not None and raw is not None and len(raw) < expected:
            return f"incomplete body: received {len(raw)} of {expected} bytes"
    return None


def measured_actual_date(event: Dict[str, Any]) -> Any:
    if event.get("event_type") == "certification":
        return event.get("first_certification_date") or event.get("actual_publish_date")
    return event.get("actual_publish_date")


def clock_invariant_errors(event: Dict[str, Any]) -> list:
    errors = []
    due_ok = is_real_date(event.get("expected_due_date"))
    actual = measured_actual_date(event)
    pub_ok = is_real_date(actual)
    lag = event.get("lag_days")
    status = event.get("status")
    if lag is not None and not (due_ok and pub_ok):
        errors.append(f"{event.get('id')}: lag_days set without both source dates")
    if lag is not None and due_ok and pub_ok:
        expected = compute_lag_days(event.get("expected_due_date"), actual)
        if lag != expected:
            errors.append(f"{event.get('id')}: lag_days {lag} != computed {expected}")
    if status == "late" and not (isinstance(lag, int) and lag > 0):
        errors.append(f"{event.get('id')}: late without lag_days > 0")
    latest_ok = is_real_date(event.get("latest_certification_date"))
    listing_on_time = (
        event.get("event_type") == "certification"
        and not pub_ok
        and lag is None
        and due_ok
        and latest_ok
        and compute_lag_days(event.get("expected_due_date"), event.get("latest_certification_date")) is not None
        and compute_lag_days(event.get("expected_due_date"), event.get("latest_certification_date")) <= 0
        and event.get("collection_complete") is True
    )
    if status == "on_time" and not listing_on_time and not (due_ok and pub_ok and isinstance(lag, int) and lag <= 0):
        errors.append(f"{event.get('id')}: on_time without both dates and lag_days <= 0")
    if status == "late" and not pub_ok:
        errors.append(f"{event.get('id')}: late without a real first certification date")
    if status in ("late", "on_time") and event.get("collection_complete") is False:
        errors.append(f"{event.get('id')}: late/on_time emitted from an incomplete collection")
    if status == "undetermined" and lag is not None:
        errors.append(f"{event.get('id')}: undetermined status must have null lag")
    if status == "never_published":
        errors.append(f"{event.get('id')}: never_published is not a generated status")
    if event.get("transparency_accessibility") == "blocked_or_broken":
        errors.append(f"{event.get('id')}: blocked_or_broken is not a generated accessibility value")
    if str(event.get("id", "")).startswith("us-in/gateway/") and status in ("late", "on_time"):
        errors.append(f"{event.get('id')}: Gateway bulk-file rows cannot be late or on_time")
    if status == "client_request_failed":
        if "machine_readable" not in event or event.get("machine_readable") is not None:
            errors.append(f"{event.get('id')}: client_request_failed must have null machine_readable")
    elif "machine_readable" in event and not isinstance(event.get("machine_readable"), bool):
        errors.append(f"{event.get('id')}: machine_readable must be boolean when the source was read")
    return errors


def record_read_errors(record: Dict[str, Any]) -> list:
    errors = []
    failed = record.get("transparency_accessibility") == "client_fetch_failed"
    if failed:
        if "machine_readable" not in record or record.get("machine_readable") is not None:
            errors.append(f"{record.get('id')}: failed source request must have null machine_readable")
    elif "machine_readable" in record and not isinstance(record.get("machine_readable"), bool):
        errors.append(f"{record.get('id')}: machine_readable must be boolean when the source was read")
    return errors
