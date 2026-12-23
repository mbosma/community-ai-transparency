"""Shared HTTP, date, and neutral-record helpers for Public Ledger adapters."""
from __future__ import annotations

import datetime as dt
import json
import ssl
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Optional, Tuple

NR = "not_reported"
DEFAULT_UA = "public-ledger-tracker-mvp/0.2 (+https://github.com/mbosma/community-ai-transparency)"
MAX_RESPONSE_BYTES = 40 * 1024 * 1024
ALLOWED_HOSTS = {
    "api.usaspending.gov",
    "hub.mph.in.gov",
    "gateway.ifionline.org",
    "www.tippecanoe.in.gov",
    "tippecanoe.in.gov",
    "www.westlafayette.in.gov",
    "westlafayette.in.gov",
    "www.datos.gob.mx",
    "datos.gob.mx",
    "www.transparenciapresupuestaria.gob.mx",
    "transparenciapresupuestaria.gob.mx",
    "adwoutputfilesadlsstore.blob.core.windows.net",
    "data.cityofnewyork.us",
    "data.cityofchicago.org",
}


def today_utc() -> dt.date:
    return dt.datetime.now(dt.timezone.utc).date()


def parse_iso_date(val: Optional[str]) -> Optional[dt.date]:
    if not val or val == NR:
        return None
    s = str(val).strip()
    if len(s) >= 10:
        try:
            return dt.date.fromisoformat(s[:10])
        except ValueError:
            return None
    return None


def host_allowed(url: str) -> bool:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https":
        return False
    host = (parsed.hostname or "").lower()
    return host in ALLOWED_HOSTS


class AllowlistRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not host_allowed(newurl):
            raise urllib.error.URLError(f"redirect to disallowed host: {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _opener() -> urllib.request.OpenerDirector:
    ctx = ssl.create_default_context()
    return urllib.request.build_opener(
        AllowlistRedirectHandler(),
        urllib.request.HTTPSHandler(context=ctx),
    )


def _read_limited(resp, limit: int = MAX_RESPONSE_BYTES) -> bytes:
    chunks = []
    total = 0
    while True:
        chunk = resp.read(64 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise ValueError(f"response exceeded {limit} bytes")
        chunks.append(chunk)
    return b"".join(chunks)


def fetch_raw(
    url: str,
    body: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: int = 30,
    user_agent: str = DEFAULT_UA,
) -> Tuple[bytes, Dict[str, str], Optional[int], Optional[str]]:
    """Fetch a URL and return (raw_bytes, headers, http_status, error_message).
    Never raises on HTTP or TLS errors; captures exact diagnostic evidence instead.
    """
    if not host_allowed(url):
        diag = {"url": url, "error_type": "DisallowedURL", "error": "URL is not on the HTTPS allow-list"}
        return json.dumps(diag, sort_keys=True).encode("utf-8"), {}, None, "DisallowedURL: URL is not on the HTTPS allow-list"
    h = {"User-Agent": user_agent, "Accept": "*/*"}
    if headers:
        h.update(headers)
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=h)
    try:
        with _opener().open(req, timeout=timeout) as resp:
            final_url = resp.geturl()
            if not host_allowed(final_url):
                raise urllib.error.URLError(f"final URL host is not allowed: {final_url}")
            return _read_limited(resp), dict(resp.headers), int(resp.status), None
    except urllib.error.HTTPError as exc:
        raw = b""
        try:
            raw = exc.read()
        except Exception:
            pass
        if not raw:
            raw = json.dumps({"url": url, "http_status": exc.code, "reason": str(exc.reason)}).encode("utf-8")
        return raw, dict(exc.headers or {}), int(exc.code), f"HTTP {exc.code}: {exc.reason}"
    except Exception as exc:
        diag = {"url": url, "error_type": type(exc).__name__, "error": str(exc)}
        return json.dumps(diag, sort_keys=True).encode("utf-8"), {}, None, f"{type(exc).__name__}: {exc}"


def fetch_head(
    url: str,
    timeout: int = 20,
    user_agent: str = DEFAULT_UA,
) -> Tuple[Dict[str, str], Optional[int], Optional[str]]:
    """HEAD a URL and return (headers, http_status, error_message). Never raises."""
    if not host_allowed(url):
        return {}, None, "DisallowedURL: URL is not on the HTTPS allow-list"
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": user_agent, "Accept": "*/*"})
    try:
        with _opener().open(req, timeout=timeout) as resp:
            final_url = resp.geturl()
            if not host_allowed(final_url):
                return {}, None, f"final URL host is not allowed: {final_url}"
            return dict(resp.headers), int(resp.status), None
    except urllib.error.HTTPError as exc:
        return dict(exc.headers or {}), int(exc.code), f"HTTP {exc.code}: {exc.reason}"
    except Exception as exc:
        return {}, None, f"{type(exc).__name__}: {exc}"


def request_outcome_text(http_status: Optional[int], error_message: Optional[str] = None) -> str:
    if http_status is None:
        return f"did not complete ({error_message or 'no HTTP response'})"
    if error_message:
        return f"returned HTTP {http_status} ({error_message})"
    return f"returned HTTP {http_status}"


def client_fetch_failed(http_status: Optional[int], error_message: Optional[str] = None) -> bool:
    if http_status is None:
        return True
    if http_status != 200:
        return True
    if error_message:
        return True
    return False
