"""Minimal stdlib JSON Schema checks for tracker records and clock events."""
from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Optional

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def load_schema(name: str) -> Dict[str, Any]:
    path = os.path.join(BASE, "schemas", name)
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def validate_record(record: Dict[str, Any], schema: Optional[Dict[str, Any]] = None) -> List[str]:
    schema = schema or load_schema("record.schema.json")
    errors: List[str] = []
    for field in schema.get("required", []):
        if field not in record:
            errors.append(f"missing required field {field}")
    if record.get("schema_version") != "oc4ids-aligned/0.2":
        errors.append("schema_version must be oc4ids-aligned/0.2")
    enums = {
        "record_type": schema["properties"]["record_type"]["enum"],
        "jurisdiction_level": schema["properties"]["jurisdiction_level"]["enum"],
        "transparency_accessibility": schema["properties"]["transparency_accessibility"]["enum"],
    }
    for field, allowed in enums.items():
        if field in record and record[field] not in allowed:
            errors.append(f"{field} {record[field]!r} not in enum")
    if "machine_readable" in record:
        failed = record.get("transparency_accessibility") == "client_fetch_failed"
        value = record["machine_readable"]
        if failed:
            if value is not None:
                errors.append("machine_readable must be null when the source request failed")
        elif not isinstance(value, bool):
            errors.append("machine_readable must be boolean")
    sha = record.get("snapshot_sha256")
    if not isinstance(sha, str) or not SHA256_RE.match(sha):
        errors.append("snapshot_sha256 must be 64 lowercase hex chars")
    if not isinstance(record.get("ledger_index"), int) or record.get("ledger_index") < 0:
        errors.append("ledger_index must be a non-negative integer")
    source = record.get("source_url")
    if not isinstance(source, str) or "://" not in source:
        errors.append("source_url must be a URI")
    for money_field in ("original_budget", "current_cost"):
        value = record.get(money_field)
        if value == "not_reported":
            continue
        if not isinstance(value, dict) or "value" not in value or "currency" not in value or "basis" not in value:
            errors.append(f"{money_field} must be not_reported or a money object")
        elif value.get("value") != "not_reported" and not _is_number(value.get("value")):
            errors.append(f"{money_field}.value must be a number or not_reported")
    return errors


def validate_clock(event: Dict[str, Any], schema: Optional[Dict[str, Any]] = None) -> List[str]:
    schema = schema or load_schema("clock_event.schema.json")
    errors: List[str] = []
    for field in schema.get("required", []):
        if field not in event:
            errors.append(f"missing required field {field}")
    enums = {
        "jurisdiction_level": schema["properties"]["jurisdiction_level"]["enum"],
        "status": schema["properties"]["status"]["enum"],
        "transparency_accessibility": schema["properties"]["transparency_accessibility"]["enum"],
    }
    for field, allowed in enums.items():
        if field in event and event[field] not in allowed:
            errors.append(f"{field} {event[field]!r} not in enum")
    if "machine_readable" in event:
        failed = event.get("status") == "client_request_failed"
        value = event["machine_readable"]
        if failed:
            if value is not None:
                errors.append("machine_readable must be null when status is client_request_failed")
        elif not isinstance(value, bool):
            errors.append("machine_readable must be boolean")
    lag = event.get("lag_days")
    if lag is not None and not isinstance(lag, int):
        errors.append("lag_days must be integer or null")
    sha = event.get("snapshot_sha256")
    if not isinstance(sha, str) or not SHA256_RE.match(sha):
        errors.append("snapshot_sha256 must be 64 lowercase hex chars")
    source = event.get("source_url")
    if not isinstance(source, str) or "://" not in source:
        errors.append("source_url must be a URI")
    return errors
