"""Mexico slice adapter: Datos Abiertos (CKAN) + Transparencia Presupuestaria TLS/access probe."""
import json
from typing import Any, Dict, List, Tuple

from ledger import HashChainedLedger
from adapters.common import BROWSER_UA, NR, fetch_raw, parse_iso_date, today_utc


def run(ledger: HashChainedLedger) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    records: List[Dict[str, Any]] = []
    clocks: List[Dict[str, Any]] = []
    today = today_utc()

    # 1. Datos Abiertos Mexico CKAN API (presupuesto datasets)
    mx_ckan_url = "https://www.datos.gob.mx/api/3/action/package_search?q=presupuesto&rows=5"
    raw_mx, hdr_mx, st_mx, err_mx = fetch_raw(mx_ckan_url, timeout=30, user_agent=BROWSER_UA)
    mx_snap = ledger.record_snapshot("mexico_datos_gob_presupuesto", raw_mx, mx_ckan_url, st_mx, hdr_mx)

    if st_mx == 200:
        data = json.loads(raw_mx)
        total_count = data.get("result", {}).get("count", 0)
        results = data.get("result", {}).get("results", [])
        for pkg in results:
            title = pkg.get("title") or pkg.get("name") or "Untitled Dataset"
            org = (pkg.get("organization") or {}).get("title") or "Gobierno de Mexico"
            mod_dt = parse_iso_date(pkg.get("metadata_modified"))
            age_days = (today - mod_dt).days if mod_dt else None
            resources = pkg.get("resources") or []
            fmt = (resources[0].get("format") or "UNKNOWN").upper() if resources else "NONE"
            res_url = resources[0].get("url") if resources else mx_ckan_url
            is_stale = age_days is not None and age_days > 180

            clocks.append(
                {
                    "id": f"mx-fed/datos-gob/{pkg.get('name', pkg.get('id', 'pkg'))}",
                    "entity": f"{org}: {title}",
                    "jurisdiction": "Mexico (Federal)",
                    "jurisdiction_level": "international_federal",
                    "tax_region": "MX-FED",
                    "period": "catalog-metadata-freshness",
                    "expected_due_date": NR,
                    "actual_publish_date": mod_dt.isoformat() if mod_dt else NR,
                    "lag_days": age_days,
                    "status": "stale_file" if is_stale else "on_time",
                    "transparency_accessibility": "api",
                    "machine_readable": True,
                    "http_status": st_mx,
                    "detail": f"datos.gob.mx CKAN dataset ({fmt}); metadata_modified {mod_dt.isoformat() if mod_dt else NR} ({age_days} days before observation).",
                    "source_url": res_url or mx_ckan_url,
                    "snapshot_sha256": mx_snap["snapshot_sha256"],
                    "ledger_index": mx_snap["ledger_index"],
                    "observed_at": mx_snap["observed_at"],
                }
            )

        records.append(
            {
                "id": "mx-fed/datos-gob-presupuesto-catalog",
                "schema_version": "oc4ids-aligned/0.2",
                "record_type": "checkbook_feed",
                "jurisdiction_level": "international_federal",
                "jurisdiction_name": "Mexico (Federal)",
                "tax_region": "MX-FED",
                "title": f"Mexico Datos Abiertos Budget Catalog ({total_count} matching datasets)",
                "original_budget": NR,
                "current_cost": NR,
                "contractors": NR,
                "completion_deadline": NR,
                "actual_progress": NR,
                "transparency_accessibility": "api",
                "machine_readable": True,
                "http_status": st_mx,
                "notes": (
                    f"CKAN API at www.datos.gob.mx returned {total_count} budget datasets for this client's request "
                    "using a browser User-Agent string."
                ),
                "source_url": mx_ckan_url,
                "snapshot_sha256": mx_snap["snapshot_sha256"],
                "ledger_index": mx_snap["ledger_index"],
                "observed_at": mx_snap["observed_at"],
            }
        )
    else:
        clocks.append(
            {
                "id": "mx-fed/datos-gob/probe",
                "entity": "Datos Abiertos Mexico (datos.gob.mx)",
                "jurisdiction": "Mexico (Federal)",
                "jurisdiction_level": "international_federal",
                "tax_region": "MX-FED",
                "period": "portal-probe",
                "expected_due_date": NR,
                "actual_publish_date": NR,
                "lag_days": None,
                "status": "client_request_failed",
                "transparency_accessibility": "client_fetch_failed",
                "machine_readable": False,
                "http_status": st_mx,
                "detail": f"Automated request from this client to the datos.gob.mx CKAN API returned HTTP {st_mx} ({err_mx}).",
                "source_url": mx_ckan_url,
                "snapshot_sha256": mx_snap["snapshot_sha256"],
                "ledger_index": mx_snap["ledger_index"],
                "observed_at": mx_snap["observed_at"],
            }
        )

    # 2. SHCP Transparencia Presupuestaria (Obra Publica Abierta) strict TLS probe
    tp_url = "https://www.transparenciapresupuestaria.gob.mx/Obra-Publica-Abierta"
    raw_tp, hdr_tp, st_tp, err_tp = fetch_raw(tp_url, timeout=20, user_agent=BROWSER_UA)
    tp_snap = ledger.record_snapshot("mexico_transparencia_presupuestaria_probe", raw_tp, tp_url, st_tp, hdr_tp)

    records.append(
        {
            "id": "mx-fed/transparencia-presupuestaria-obra-publica",
            "schema_version": "oc4ids-aligned/0.2",
            "record_type": "jurisdiction_portal_probe",
            "jurisdiction_level": "international_federal",
            "jurisdiction_name": "Mexico (Federal - SHCP)",
            "tax_region": "MX-FED",
            "title": "SHCP Transparencia Presupuestaria - Obra Publica Abierta",
            "original_budget": NR,
            "current_cost": NR,
            "contractors": NR,
            "completion_deadline": NR,
            "actual_progress": NR,
            "transparency_accessibility": "html_table" if st_tp == 200 else "client_fetch_failed",
            "machine_readable": False,
            "http_status": st_tp,
            "notes": (
                f"Automated request from this client returned HTTP {st_tp} ({err_tp or 'ok'}). "
                "This records the client request outcome only, including TLS verification by this client's trust store."
            ),
            "source_url": tp_url,
            "snapshot_sha256": tp_snap["snapshot_sha256"],
            "ledger_index": tp_snap["ledger_index"],
            "observed_at": tp_snap["observed_at"],
        }
    )
    clocks.append(
        {
            "id": "mx-fed/transparencia-presupuestaria/tls-probe",
            "entity": "SHCP Transparencia Presupuestaria (Obra Publica Abierta)",
            "jurisdiction": "Mexico (Federal)",
            "jurisdiction_level": "international_federal",
            "tax_region": "MX-FED",
            "period": "portal-probe",
            "expected_due_date": NR,
            "actual_publish_date": NR,
            "lag_days": None,
            "status": "observed" if st_tp == 200 else "client_request_failed",
            "transparency_accessibility": "html_table" if st_tp == 200 else "client_fetch_failed",
            "machine_readable": False,
            "http_status": st_tp,
            "detail": (
                f"Automated request from this client to transparenciapresupuestaria.gob.mx returned "
                f"HTTP {st_tp} ({err_tp or 'response received'}). This records the client request outcome only."
            ),
            "source_url": tp_url,
            "snapshot_sha256": tp_snap["snapshot_sha256"],
            "ledger_index": tp_snap["ledger_index"],
            "observed_at": tp_snap["observed_at"],
        }
    )

    return records, clocks
