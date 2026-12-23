"""Shared HTTP, date, and neutral-record helpers for Public Ledger adapters."""
import datetime as dt
import json
import ssl
import urllib.error
import urllib.request
from typing import Any, Dict, Optional, Tuple

NR = "not_reported"
DEFAULT_UA = "public-ledger-tracker-mvp/0.2 (+https://github.com/mbosma/community-ai-transparency)"
BROWSER_UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"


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
    h = {"User-Agent": user_agent, "Accept": "*/*"}
    if headers:
        h.update(headers)
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=h)
    ctx = ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            return resp.read(), dict(resp.headers), int(resp.status), None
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
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": user_agent, "Accept": "*/*"})
    ctx = ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            return dict(resp.headers), int(resp.status), None
    except urllib.error.HTTPError as exc:
        return dict(exc.headers or {}), int(exc.code), f"HTTP {exc.code}: {exc.reason}"
    except Exception as exc:
        return {}, None, f"{type(exc).__name__}: {exc}"


def client_fetch_failed(http_status: Optional[int], error_message: Optional[str] = None) -> bool:
    if http_status is None:
        return True
    if http_status != 200:
        return True
    if error_message:
        return True
    return False
