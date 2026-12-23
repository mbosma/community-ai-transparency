"""Indiana Gateway bulk pipe-delimited downloader and parser.

Downloads official public files from https://gateway.ifionline.org/public/download.aspx
(or reads local copies) and extracts West Lafayette and Tippecanoe County budget,
expenditure, fund, and debt line items. Stdlib only.
"""
from __future__ import annotations

import datetime as dt
import http.cookiejar
import os
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from adapters.clock_status import fetch_failure_reason
from adapters.common import DEFAULT_UA, MAX_RESPONSE_BYTES, NR, parse_iso_date, today_utc

DOWNLOAD_PAGE = "https://gateway.ifionline.org/public/download.aspx"
HELP_PAGE = "https://gateway.ifionline.org/public/help.aspx"
LAYOUT_AFR = "https://gateway.ifionline.org/guides/downloads/FileLayoutDocumentation_AFR.xls"
LAYOUT_BUDGET = "https://gateway.ifionline.org/guides/downloads/FileLayoutDocumentation_budgets.xls"

TIPPECANOE_COUNTY_CODE = "79"
WEST_LAFAYETTE_UNIT_CODE = "0302"
TIPPECANOE_UNIT_CODE = "0000"

UNITS = {
    "west_lafayette": {
        "key": "west_lafayette",
        "county_code": TIPPECANOE_COUNTY_CODE,
        "unit_code": WEST_LAFAYETTE_UNIT_CODE,
        "unit_type": "3",
        "unit_name": "WEST LAFAYETTE CIVIL CITY",
        "sboa_id": "79-002.00",
        "jurisdiction_name": "West Lafayette, Indiana",
        "jurisdiction_level": "city",
        "tax_region": "US-IN-WEST-LAFAYETTE",
        "id_prefix": "us-in-west-lafayette",
    },
    "tippecanoe_county": {
        "key": "tippecanoe_county",
        "county_code": TIPPECANOE_COUNTY_CODE,
        "unit_code": TIPPECANOE_UNIT_CODE,
        "unit_type": "1",
        "unit_name": "TIPPECANOE COUNTY",
        "sboa_id": "79-000.00",
        "jurisdiction_name": "Tippecanoe County, Indiana",
        "jurisdiction_level": "county",
        "tax_region": "US-IN-TIPPECANOE",
        "id_prefix": "us-in-tippecanoe",
    },
}

# Live files requested from the Gateway download form.
LIVE_FILES = (
    {
        "file_id": "budget_form4b_2026_all",
        "dataset": "Budget Data",
        "file_option": "Budget Estimate - Financial Statement - Tax Rate (Form 4B)",
        "unit_type": "All",
        "year": "2026",
        "kind": "budget_form4b",
        "local_name": "form4b_2026_sample.txt",
    },
    {
        "file_id": "budget_form1_2026_city",
        "dataset": "Budget Data",
        "file_option": "Line-Item Budget Estimate (Form 1)",
        "unit_type": "City/Town",
        "year": "2026",
        "kind": "budget_form1",
        "local_name": "form1_2026_city_sample.txt",
    },
    {
        "file_id": "budget_form1_2026_county",
        "dataset": "Budget Data",
        "file_option": "Line-Item Budget Estimate (Form 1)",
        "unit_type": "County",
        "year": "2026",
        "kind": "budget_form1",
        "local_name": "form1_2026_county_sample.txt",
    },
    {
        "file_id": "afr_disb_2025_city",
        "dataset": "Annual Financial Reports",
        "file_option": "Disbursements by Fund",
        "unit_type": "City/Town",
        "year": "2025",
        "kind": "afr_disbursements",
        "local_name": "afr_disb_2025_city_sample.txt",
    },
    {
        "file_id": "afr_disb_2025_county",
        "dataset": "Annual Financial Reports",
        "file_option": "Disbursements by Fund",
        "unit_type": "County",
        "year": "2025",
        "kind": "afr_disbursements",
        "local_name": "afr_disb_2025_county_sample.txt",
    },
    {
        "file_id": "afr_debt_2025_all",
        "dataset": "Annual Financial Reports",
        "file_option": "Debt",
        "unit_type": "All",
        "year": "2025",
        "kind": "afr_debt",
        "local_name": "afr_debt_2025_sample.txt",
    },
)

LINE_ITEM_LIMIT = 5
FUND_ITEM_LIMIT = 8
DEBT_ITEM_LIMIT = 8


class _FormParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.fields: Dict[str, str] = {}
        self.selects: Dict[str, List[Tuple[str, bool]]] = {}
        self._select: Optional[str] = None

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        data = {k: (v or "") for k, v in attrs}
        if tag == "input":
            name = data.get("name")
            if not name:
                return
            input_type = (data.get("type") or "text").lower()
            if input_type in ("submit", "button", "image"):
                return
            self.fields[name] = data.get("value") or ""
        elif tag == "select":
            self._select = data.get("name") or None
            if self._select:
                self.selects[self._select] = []
        elif tag == "option" and self._select:
            selected = "selected" in data
            self.selects[self._select].append((data.get("value") or "", selected))

    def handle_endtag(self, tag: str) -> None:
        if tag == "select":
            self._select = None

    def selected_fields(self) -> Dict[str, str]:
        fields = dict(self.fields)
        for name, options in self.selects.items():
            chosen = ""
            for value, selected in options:
                if selected:
                    chosen = value
                    break
            if not chosen and options:
                chosen = options[0][0]
            fields[name] = chosen
        return fields


def parse_form(html: str) -> Tuple[Dict[str, str], Dict[str, List[str]]]:
    parser = _FormParser()
    parser.feed(html)
    options = {name: [value for value, _ in opts] for name, opts in parser.selects.items()}
    return parser.selected_fields(), options


def parse_pipe_table(raw: bytes) -> Tuple[List[str], List[Dict[str, str]], Optional[str]]:
    """Parse a Gateway pipe-delimited payload.

    Returns (columns, rows, error). error is set when the payload is not a usable table.
    """
    if not raw:
        return [], [], "empty payload"
    text = raw.decode("utf-8-sig", errors="replace")
    stripped = text.lstrip()
    if stripped.startswith("<") or stripped.lower().startswith("<!doctype"):
        return [], [], "payload is HTML rather than a pipe-delimited table"
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return [], [], "no rows"
    header = lines[0]
    if "|" not in header:
        return [], [], "header is not pipe-delimited"
    columns = [c.strip() for c in header.split("|")]
    if columns and columns[-1] == "":
        columns = columns[:-1]
    if len(columns) < 4:
        return [], [], "too few columns"
    rows: List[Dict[str, str]] = []
    for line in lines[1:]:
        parts = line.split("|")
        if parts and parts[-1] == "":
            parts = parts[:-1]
        if len(parts) != len(columns):
            return columns, [], f"row column count {len(parts)} does not match header count {len(columns)}"
        row = {columns[i]: parts[i].strip() for i in range(len(columns))}
        rows.append(row)
    return columns, rows, None


REQUIRED_HEADERS = {
    "budget_form4b": ("year", "cnty_cd", "unit_code", "fund_cd", "Total budget estimate_adopted"),
    "budget_form1": ("year", "cnty_cd", "unit_code", "item_approved_amt", "item_description"),
    "afr_disbursements": ("year", "cnty_cd", "unit_code", "amount"),
    "afr_debt": ("year", "county_cd_fk", "unit_code", "end_principal_bal"),
}


def validate_gateway_table(kind: str, columns: List[str], rows: List[Dict[str, str]], year: str) -> Tuple[List[Dict[str, str]], Optional[str]]:
    required = REQUIRED_HEADERS.get(kind, ())
    missing = [name for name in required if name not in columns]
    if missing:
        return [], f"missing required headers: {', '.join(missing)}"
    kept = []
    for row in rows:
        row_year = (row.get("year") or "").strip()
        if row_year and row_year != str(year):
            continue
        kept.append(row)
    return kept, None


def _county_code(row: Dict[str, str]) -> str:
    for key in ("cnty_cd", "county_cd_fk", "county_number", "county_cd"):
        val = (row.get(key) or "").strip()
        if val:
            return val.zfill(2) if val.isdigit() else val
    return ""


def _unit_code(row: Dict[str, str]) -> str:
    val = (row.get("unit_code") or "").strip()
    if val.isdigit():
        return val.zfill(4)
    return val


def row_matches_unit(row: Dict[str, str], unit: Dict[str, str]) -> bool:
    return _county_code(row) == unit["county_code"] and _unit_code(row) == unit["unit_code"]


def filter_unit_rows(rows: Iterable[Dict[str, str]], unit: Dict[str, str]) -> List[Dict[str, str]]:
    return [row for row in rows if row_matches_unit(row, unit)]


def parse_amount(value: Any) -> Optional[float]:
    if value is None:
        return None
    text = str(value).strip().replace(",", "").replace("$", "")
    if not text or text == NR:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def money(value: Optional[float], basis: str) -> Any:
    if value is None:
        return NR
    return {"value": round(value, 2), "currency": "USD", "basis": basis}


def slug(text: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return cleaned[:80] or "item"


def expected_month_window(kind: str, year: int) -> str:
    """Gateway public calendar gives months, not day-level deadlines."""
    if kind.startswith("budget"):
        return f"{year - 1}-11"
    if kind.startswith("afr"):
        return f"{year + 1}-03"
    return NR


def expected_due_date(kind: str, year: int) -> str:
    del kind, year
    return NR


def _header_lookup(headers: Optional[Dict[str, str]], name: str) -> Optional[str]:
    if not headers:
        return None
    for key, value in headers.items():
        if key.lower() == name.lower():
            return value
    return None


def parse_http_date(value: Optional[str]) -> Optional[dt.date]:
    if not value:
        return None
    iso = parse_iso_date(value)
    if iso:
        return iso
    for fmt in ("%a, %d %b %Y %H:%M:%S %Z", "%a, %d %b %Y %H:%M:%S GMT"):
        try:
            return dt.datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    return None


class GatewayClient:
    """Cookie-aware ASP.NET form client for the public Gateway download page."""

    def __init__(self, timeout: int = 120, user_agent: str = DEFAULT_UA) -> None:
        self.timeout = timeout
        self.user_agent = user_agent
        self.cookie_jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.cookie_jar),
            urllib.request.HTTPSHandler(context=ssl.create_default_context()),
        )
        self.fields: Dict[str, str] = {}
        self.options: Dict[str, List[str]] = {}

    def _request(
        self, data: Optional[Dict[str, str]] = None
    ) -> Tuple[bytes, Dict[str, str], Optional[int], Optional[str]]:
        headers = {
            "User-Agent": self.user_agent,
            "Accept": "*/*",
            "Referer": DOWNLOAD_PAGE,
        }
        body = None
        if data is not None:
            body = urllib.parse.urlencode(data).encode("utf-8")
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            headers["Origin"] = "https://gateway.ifionline.org"
        req = urllib.request.Request(DOWNLOAD_PAGE, data=body, headers=headers)
        try:
            with self.opener.open(req, timeout=self.timeout) as resp:
                final_url = resp.geturl()
                parsed = urllib.parse.urlparse(final_url)
                if parsed.scheme != "https" or (parsed.hostname or "").lower() != "gateway.ifionline.org":
                    return b"", {}, None, f"redirect to disallowed host: {final_url}"
                chunks = []
                total = 0
                while True:
                    chunk = resp.read(64 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_RESPONSE_BYTES:
                        return b"", dict(resp.headers), int(resp.status), f"response exceeded {MAX_RESPONSE_BYTES} bytes"
                    chunks.append(chunk)
                return b"".join(chunks), dict(resp.headers), int(resp.status), None
        except urllib.error.HTTPError as exc:
            raw = b""
            try:
                raw = exc.read()
            except Exception:
                pass
            return raw, dict(exc.headers or {}), int(exc.code), f"HTTP {exc.code}: {exc.reason}"
        except Exception as exc:
            diag = {"url": DOWNLOAD_PAGE, "error_type": type(exc).__name__, "error": str(exc)}
            payload = str(diag).encode("utf-8")
            return payload, {}, None, f"{type(exc).__name__}: {exc}"

    def load_form(self) -> Tuple[Optional[int], Optional[str], bytes, Dict[str, str]]:
        raw, headers, status, err = self._request()
        if status == 200 and raw:
            html = raw.decode("utf-8", errors="replace")
            self.fields, self.options = parse_form(html)
        return status, err, raw, headers

    def select_dataset(self, dataset: str) -> Tuple[Optional[int], Optional[str]]:
        if not self.fields:
            status, err, _, _ = self.load_form()
            if status != 200:
                return status, err
        fields = dict(self.fields)
        fields["__EVENTTARGET"] = "ctl00$ContentPlaceHolder1$RadComboBox1"
        fields["__EVENTARGUMENT"] = ""
        fields["ctl00$ContentPlaceHolder1$RadComboBox1"] = dataset
        raw, headers, status, err = self._request(fields)
        if status == 200 and raw and b"<html" in raw[:200].lower():
            self.fields, self.options = parse_form(raw.decode("utf-8", errors="replace"))
            return status, err
        if status == 200 and raw:
            # Some responses omit the html tag but still contain the form.
            text = raw.decode("utf-8", errors="replace")
            if "aspnetForm" in text:
                self.fields, self.options = parse_form(text)
                return status, None
        return status, err or "dataset change did not return the download form"

    def download(
        self, dataset: str, file_option: str, unit_type: str, year: str
    ) -> Tuple[bytes, Dict[str, str], Optional[int], Optional[str]]:
        status, err = self.select_dataset(dataset)
        if status != 200:
            return b"", {}, status, err
        fields = dict(self.fields)
        fields["__EVENTTARGET"] = ""
        fields["__EVENTARGUMENT"] = ""
        fields["ctl00$ContentPlaceHolder1$RadComboBox1"] = dataset
        fields["ctl00$ContentPlaceHolder1$RadComboBox2"] = file_option
        fields["ctl00$ContentPlaceHolder1$DropDownListUnitType"] = unit_type
        fields["ctl00$ContentPlaceHolder1$DropDownListYear"] = year
        fields["ctl00$ContentPlaceHolder1$button_download1"] = "Download"
        raw, headers, status, err = self._request(fields)
        # Reload the form so the next download starts from a fresh VIEWSTATE.
        self.load_form()
        return raw, headers, status, err

    def download_with_retry(
        self,
        dataset: str,
        file_option: str,
        unit_type: str,
        year: str,
        attempts: int = 3,
    ) -> Tuple[bytes, Dict[str, str], Optional[int], Optional[str]]:
        last: Tuple[bytes, Dict[str, str], Optional[int], Optional[str]] = (b"", {}, None, "no attempt")
        for attempt in range(attempts):
            raw, headers, status, err = self.download(dataset, file_option, unit_type, year)
            last = (raw, headers, status, err)
            reason = fetch_failure_reason(status, err, raw, headers)
            looks_html = bool(raw) and (raw.lstrip()[:15].lower().startswith(b"<!doctype") or raw.lstrip()[:6].lower().startswith(b"<html"))
            if reason is None and not looks_html:
                return last
            if attempt < attempts - 1:
                time.sleep(2 ** attempt)
                self.fields = {}
                self.load_form()
        return last


def _snapshot_meta(snap: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "source_url": snap["source_url"],
        "snapshot_sha256": snap["snapshot_sha256"],
        "ledger_index": snap["ledger_index"],
        "observed_at": snap["observed_at"],
        "http_status": snap.get("http_status"),
    }


def _base_record(unit: Dict[str, str], snap: Dict[str, Any], **kwargs: Any) -> Dict[str, Any]:
    rec = {
        "schema_version": "oc4ids-aligned/0.2",
        "jurisdiction_level": unit["jurisdiction_level"],
        "jurisdiction_name": unit["jurisdiction_name"],
        "tax_region": unit["tax_region"],
        "original_budget": NR,
        "current_cost": NR,
        "contractors": NR,
        "completion_deadline": NR,
        "actual_progress": NR,
        "transparency_accessibility": "bulk_csv",
        "machine_readable": True,
        "http_status": snap.get("http_status"),
        "source_url": DOWNLOAD_PAGE,
        "snapshot_sha256": snap["snapshot_sha256"],
        "ledger_index": snap["ledger_index"],
        "observed_at": snap["observed_at"],
    }
    rec.update(kwargs)
    return rec


def _clock(unit: Optional[Dict[str, str]], snap: Dict[str, Any], **kwargs: Any) -> Dict[str, Any]:
    event = {
        "jurisdiction": unit["jurisdiction_name"] if unit else "Indiana (Statewide Local Units: Counties, Cities, Schools)",
        "jurisdiction_level": unit["jurisdiction_level"] if unit else "state",
        "tax_region": unit["tax_region"] if unit else "US-IN",
        "transparency_accessibility": "bulk_csv",
        "machine_readable": True,
        "http_status": snap.get("http_status"),
        "source_url": DOWNLOAD_PAGE,
        "snapshot_sha256": snap["snapshot_sha256"],
        "ledger_index": snap["ledger_index"],
        "observed_at": snap["observed_at"],
    }
    event.update(kwargs)
    return event


def _top_rows(rows: Sequence[Dict[str, str]], amount_key: str, limit: int) -> List[Dict[str, str]]:
    scored: List[Tuple[float, Dict[str, str]]] = []
    for row in rows:
        amt = parse_amount(row.get(amount_key))
        scored.append((amt if amt is not None else -1.0, row))
    scored.sort(key=lambda item: item[0], reverse=True)
    return [row for _, row in scored[:limit]]


def emit_from_parsed_file(
    spec: Dict[str, str],
    rows: List[Dict[str, str]],
    snap: Dict[str, Any],
    parse_error: Optional[str],
    today: Optional[dt.date] = None,
    last_modified: Optional[str] = None,
    fetch_error: Optional[str] = None,
    raw: Optional[bytes] = None,
    headers: Optional[Dict[str, str]] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    today = today or today_utc()
    records: List[Dict[str, Any]] = []
    clocks: List[Dict[str, Any]] = []
    year = int(spec["year"])
    kind = spec["kind"]
    due_s = NR
    month_window = expected_month_window(kind, year)
    published_s = NR
    http_status = snap.get("http_status")
    fail_reason = fetch_failure_reason(http_status, fetch_error, raw, headers)
    file_ok = fail_reason is None and parse_error is None

    statewide_present = file_ok and len(rows) > 0
    status, lag = "observed", None
    fail_access = "bulk_csv"
    if fail_reason:
        status = "client_request_failed"
        lag = None
        fail_access = "client_fetch_failed"
    elif not file_ok:
        status = "non_machine_readable"
        lag = None
        fail_access = "html_table" if parse_error and "HTML" in (parse_error or "") else "bulk_csv"
    elif not statewide_present:
        status = "observed"
        lag = None

    detail_error = fail_reason or parse_error or "none"
    clocks.append(
        _clock(
            None,
            snap,
            id=f"us-in/gateway/{spec['file_id']}",
            entity=f"Indiana Gateway {spec['file_option']} ({spec['year']}, {spec['unit_type']})",
            period=f"{spec['dataset']} {spec['year']}",
            expected_due_date=due_s,
            actual_publish_date=published_s,
            lag_days=lag,
            status=status,
            machine_readable=None if status == "client_request_failed" else bool(file_ok),
            transparency_accessibility="bulk_csv" if file_ok else fail_access,
            detail=(
                f"Gateway bulk file {spec['file_option']} year {spec['year']} unit type {spec['unit_type']}: "
                f"{'HTTP ' + str(http_status) if http_status is not None else 'request did not complete'}; "
                f"{f'rows {len(rows)}' if file_ok else 'rows could not be read from this request'}; fetch_or_parse_error {detail_error}; "
                f"server Last-Modified metadata {last_modified or NR}; "
                f"expected-month window {month_window}. Public calendar: {HELP_PAGE}."
            ),
        )
    )

    target_units = []
    if spec["unit_type"] in ("All", "City/Town"):
        target_units.append(UNITS["west_lafayette"])
    if spec["unit_type"] in ("All", "County"):
        target_units.append(UNITS["tippecanoe_county"])

    for unit in target_units:
        unit_rows = filter_unit_rows(rows, unit) if file_ok else []
        present = len(unit_rows) > 0
        unit_status, unit_lag = "observed", None
        unit_access = "bulk_csv"
        if fail_reason:
            unit_status = "client_request_failed"
            unit_lag = None
            unit_access = "client_fetch_failed"
        elif not file_ok:
            unit_status = "non_machine_readable"
            unit_lag = None
            unit_access = "html_table" if parse_error and "HTML" in (parse_error or "") else "bulk_csv"
        elif not present:
            unit_status = "observed"
            unit_lag = None
        clocks.append(
            _clock(
                unit,
                snap,
                id=f"{unit['id_prefix']}/gateway/{spec['file_id']}",
                entity=f"{unit['unit_name']} ({unit['sboa_id']})",
                period=f"{spec['kind']}-{spec['year']}",
                expected_due_date=due_s,
                actual_publish_date=published_s,
                lag_days=unit_lag,
                status=unit_status,
                machine_readable=None if unit_status == "client_request_failed" else bool(file_ok),
                transparency_accessibility=unit_access,
                detail=(
                    f"County code {unit['county_code']}, unit code {unit['unit_code']}, SBOA id {unit['sboa_id']}: "
                    f"{f'{len(unit_rows)} matching rows' if file_ok else 'Matching rows could not be read from this request'} in {spec['file_option']} {spec['year']}. "
                    f"{'HTTP ' + str(http_status) if http_status is not None else 'request did not complete'}; fetch_or_parse_error {detail_error}."
                ),
            )
        )
        if not present:
            continue
        records.extend(_with_unique_ids(_records_for_unit(spec, unit, unit_rows, snap)))
    return records, clocks


def _with_unique_ids(records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Suffix repeated ids so two different source lines never share one id."""
    seen = set()
    for record in records:
        base_id, n = record["id"], 1
        while record["id"] in seen:
            n += 1
            record["id"] = f"{base_id}-{n}"
        seen.add(record["id"])
    return records


def _records_for_unit(
    spec: Dict[str, str],
    unit: Dict[str, str],
    rows: List[Dict[str, str]],
    snap: Dict[str, Any],
) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    kind = spec["kind"]
    year = spec["year"]
    prefix = unit["id_prefix"]

    if kind == "budget_form4b":
        total = 0.0
        counted = 0
        for row in rows:
            amt = parse_amount(row.get("Total budget estimate_adopted"))
            if amt is not None:
                total += amt
                counted += 1
        records.append(
            _base_record(
                unit,
                snap,
                id=f"{prefix}/gateway/budget-form4b-{year}",
                record_type="checkbook_feed",
                title=f"{unit['unit_name']} {year} Gateway Form 4B fund budgets ({len(rows)} funds)",
                current_budget=money(total if counted else None, f"sum of Form 4B Total budget estimate_adopted for fiscal year {year}"),
                notes=(
                    f"Indiana Gateway Budget Data Form 4B, county {unit['county_code']}, unit {unit['unit_code']}, "
                    f"SBOA {unit['sboa_id']}, year {year}. Layout: {LAYOUT_BUDGET}."
                ),
            )
        )
        for row in _top_rows(rows, "Total budget estimate_adopted", FUND_ITEM_LIMIT):
            fund_cd = row.get("fund_cd") or "fund"
            fund_name = row.get("fund_description") or fund_cd
            adopted = parse_amount(row.get("Total budget estimate_adopted"))
            records.append(
                _base_record(
                    unit,
                    snap,
                    id=f"{prefix}/gateway/budget-form4b-{year}/fund-{slug(fund_cd)}-{slug(fund_name)}",
                    record_type="checkbook_feed",
                    title=f"{unit['unit_name']} {year} fund {fund_cd} {fund_name}",
                    current_budget=money(adopted, f"Form 4B Total budget estimate_adopted, fiscal year {year}"),
                    notes=(
                        f"Adopted net tax rate {row.get('Net Tax Rate_adopted') or NR}; "
                        f"NAV {row.get('Net Assessed Valuation') or NR}; "
                        f"published budget {row.get('Total budget estimate_published') or NR}."
                    ),
                )
            )
        return records

    if kind == "budget_form1":
        total = 0.0
        counted = 0
        for row in rows:
            amt = parse_amount(row.get("item_approved_amt"))
            if amt is not None:
                total += amt
                counted += 1
        records.append(
            _base_record(
                unit,
                snap,
                id=f"{prefix}/gateway/budget-form1-{year}",
                record_type="checkbook_feed",
                title=f"{unit['unit_name']} {year} Gateway Form 1 line-item budget ({len(rows)} lines)",
                current_budget=money(total if counted else None, f"sum of Form 1 item_approved_amt for fiscal year {year}"),
                notes=(
                    f"Indiana Gateway Line-Item Budget Estimate (Form 1), county {unit['county_code']}, "
                    f"unit {unit['unit_code']}, year {year}."
                ),
            )
        )
        for row in _top_rows(rows, "item_approved_amt", LINE_ITEM_LIMIT):
            item = row.get("item_description") or row.get("item_ref_code") or "line"
            approved = parse_amount(row.get("item_approved_amt"))
            rec_type = "checkbook_feed"
            department = row.get("department_description") or "department not reported"
            records.append(
                _base_record(
                    unit,
                    snap,
                    id=(
                        f"{prefix}/gateway/budget-form1-{year}/"
                        f"{slug(row.get('fund_cd') or 'fund')}-{slug(department)}-{slug(row.get('item_ref_code') or item)}-{slug(item)}"
                    ),
                    record_type=rec_type,
                    title=f"{unit['unit_name']} {year}: {department} / {item}",
                    current_budget=money(approved, f"Form 1 item_approved_amt, fiscal year {year}"),
                    notes=(
                        f"Fund {row.get('fund_cd')} {row.get('fund_description')}; "
                        f"department {row.get('department_description')}; "
                        f"category {row.get('expenditure_cat_description')}; "
                        f"subcategory {row.get('expenditure_subcat_description')}."
                    ),
                )
            )
        return records

    if kind == "afr_disbursements":
        total = 0.0
        counted = 0
        for row in rows:
            amt = parse_amount(row.get("amount"))
            if amt is not None:
                total += amt
                counted += 1
        records.append(
            _base_record(
                unit,
                snap,
                id=f"{prefix}/gateway/afr-disbursements-{year}",
                record_type="checkbook_feed",
                title=f"{unit['unit_name']} {year} AFR disbursements by fund ({len(rows)} lines)",
                disbursement_amount={
                    "value": round(total, 2) if counted else NR,
                    "currency": "USD",
                    "basis": f"sum of AFR Disbursements by Fund amount for reporting year {year}",
                }
                if counted
                else NR,
                notes=(
                    f"Indiana Gateway Annual Financial Report disbursements, county {unit['county_code']}, "
                    f"unit {unit['unit_code']}, year {year}. Unaudited local filing. Layout: {LAYOUT_AFR}."
                ),
            )
        )
        for row in _top_rows(rows, "amount", LINE_ITEM_LIMIT):
            item = row.get("disburse_name") or row.get("disburse_code") or "disbursement"
            amt = parse_amount(row.get("amount"))
            records.append(
                _base_record(
                    unit,
                    snap,
                    id=(
                        f"{prefix}/gateway/afr-disbursements-{year}/"
                        f"{slug(row.get('Fund_code') or 'fund')}-{slug(row.get('disburse_code') or item)}"
                    ),
                    record_type="checkbook_feed",
                    title=f"{unit['unit_name']} {year} AFR: {row.get('fund_name')} / {item}",
                    disbursement_amount={
                        "value": round(amt, 2) if amt is not None else NR,
                        "currency": "USD",
                        "basis": f"AFR disbursement amount, reporting year {year}",
                    },
                    notes=(
                        f"Class {row.get('class_name')}; disbursement code {row.get('disburse_code')}; "
                        f"entity {row.get('ent_name') or NR}."
                    ),
                )
            )
        return records

    if kind == "afr_debt":
        total = 0.0
        counted = 0
        for row in rows:
            amt = parse_amount(row.get("end_principal_bal"))
            if amt is not None:
                total += amt
                counted += 1
        records.append(
            _base_record(
                unit,
                snap,
                id=f"{prefix}/gateway/afr-debt-{year}",
                record_type="checkbook_feed",
                title=(
                    f"{unit['unit_name']} {year} AFR debt outstanding "
                    f"({len(rows)} instrument{'s' if len(rows) != 1 else ''})"
                ),
                outstanding_principal={
                    "value": round(total, 2) if counted else NR,
                    "currency": "USD",
                    "basis": f"sum of AFR end_principal_bal for reporting year {year}",
                }
                if counted
                else NR,
                notes=(
                    f"Indiana Gateway Annual Financial Report debt, county {unit['county_code']}, "
                    f"unit {unit['unit_code']}, year {year}."
                ),
            )
        )
        for row in _top_rows(rows, "end_principal_bal", DEBT_ITEM_LIMIT):
            desc = row.get("debt_description") or row.get("debt_class_name") or "debt"
            bal = parse_amount(row.get("end_principal_bal"))
            due_1yr = parse_amount(row.get("principal_amt_due_1yr"))
            records.append(
                _base_record(
                    unit,
                    snap,
                    id=f"{prefix}/gateway/afr-debt-{year}/{slug(desc)}",
                    record_type="checkbook_feed",
                    title=f"{unit['unit_name']} {year} debt: {desc}",
                    outstanding_principal={
                        "value": round(bal, 2) if bal is not None else NR,
                        "currency": "USD",
                        "basis": f"AFR end_principal_bal, reporting year {year}",
                    },
                    notes=(
                        f"Class {row.get('debt_class_name')}; principal due within 1 year "
                        f"{due_1yr if due_1yr is not None else NR}; entity {row.get('ent_name') or NR}."
                    ),
                )
            )
        return records

    return records


def _read_local_file(local_dir: str, spec: Dict[str, str]) -> Tuple[bytes, Optional[str]]:
    candidates = [
        os.path.join(local_dir, spec["local_name"]),
        os.path.join(local_dir, f"{spec['file_id']}.txt"),
        os.path.join(local_dir, spec["file_id"]),
    ]
    for path in candidates:
        if os.path.isfile(path):
            with open(path, "rb") as handle:
                return handle.read(), None
    return b"", f"local file not found for {spec['file_id']}"


def ingest_gateway(
    ledger: Any,
    local_dir: Optional[str] = None,
    client: Optional[GatewayClient] = None,
    today: Optional[dt.date] = None,
    files: Sequence[Dict[str, str]] = LIVE_FILES,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Download or load Gateway bulk files and emit records plus clock events.

    Never raises: upstream HTTP, timeout, and format errors become clock events.
    """
    records: List[Dict[str, Any]] = []
    clocks: List[Dict[str, Any]] = []
    today = today or today_utc()
    local_dir = local_dir or os.environ.get("TRACKER_GATEWAY_DIR") or None
    live_client = client
    if local_dir is None and live_client is None:
        live_client = GatewayClient()

    for spec in files:
        raw = b""
        headers: Dict[str, str] = {}
        status: Optional[int] = None
        err: Optional[str] = None
        source_url = DOWNLOAD_PAGE
        try:
            if local_dir:
                raw, err = _read_local_file(local_dir, spec)
                status = 200 if raw and not err else None
                source_url = DOWNLOAD_PAGE
            else:
                assert live_client is not None
                if hasattr(live_client, "download_with_retry"):
                    raw, headers, status, err = live_client.download_with_retry(
                        spec["dataset"], spec["file_option"], spec["unit_type"], spec["year"]
                    )
                else:
                    raw, headers, status, err = live_client.download(
                        spec["dataset"], spec["file_option"], spec["unit_type"], spec["year"]
                    )
        except Exception as exc:
            raw = str({"error_type": type(exc).__name__, "error": str(exc)}).encode("utf-8")
            status = None
            err = f"{type(exc).__name__}: {exc}"

        fail_reason = fetch_failure_reason(status, err, raw, headers)
        if not raw:
            raw = (err or fail_reason or "empty gateway payload").encode("utf-8")

        snap = ledger.record_snapshot(
            f"indiana_gateway_{spec['file_id']}",
            raw,
            source_url,
            status,
            headers,
        )
        columns, rows, parse_error = parse_pipe_table(raw)
        if parse_error is None:
            rows, header_error = validate_gateway_table(spec["kind"], columns, rows, spec["year"])
            if header_error:
                parse_error = header_error
                rows = []
        if fail_reason is None:
            fail_reason = fetch_failure_reason(status, err, raw, headers)
        if fail_reason:
            parse_error = None
            rows = []
        last_modified = _header_lookup(headers, "Last-Modified")
        try:
            file_records, file_clocks = emit_from_parsed_file(
                spec,
                rows,
                snap,
                parse_error,
                today=today,
                last_modified=last_modified,
                fetch_error=err or fail_reason,
                raw=raw,
                headers=headers,
            )
        except Exception as exc:
            file_records = []
            file_clocks = [
                _clock(
                    None,
                    snap,
                    id=f"us-in/gateway/{spec['file_id']}/emit-error",
                    entity=f"Indiana Gateway {spec['file_option']}",
                    period=str(spec["year"]),
                    expected_due_date=NR,
                    actual_publish_date=NR,
                    lag_days=None,
                    status="client_request_failed",
                    machine_readable=None,
                    transparency_accessibility="client_fetch_failed",
                    detail=f"Parser error while emitting records: {type(exc).__name__}: {exc}",
                )
            ]
        records.extend(file_records)
        clocks.extend(file_clocks)
        _ = columns  # columns retained for parse diagnostics via parse_error
    return records, clocks


Downloader = Callable[..., Tuple[bytes, Dict[str, str], Optional[int], Optional[str]]]
