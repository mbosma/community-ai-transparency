# Public Ledger Project & Release-Lag Tracker (Agent-First MVP)

An agent-first, cryptographically verifiable tracker for public-spending
projects, awards, contracts, and government data release timing across
multiple tax jurisdictions.

## Design Principles

1. **Agent-first outputs**: Machine-readable JSONL feeds, JSON Schema
   (Draft 2020-12) definitions, `out/agent-manifest.json`, `out/llms.txt`,
   and a CLI/importable query module (`query.py`).
2. **Neutral, verifiable evidence**: Records report measured dates, lag
   days, HTTP status codes, TLS outcomes, and explicit `not_reported`
   placeholders for missing fields. Output records never allege intent,
   corruption, fraud, or misconduct.
3. **Tamper-evident audit trail**: Every live HTTP response is saved
   locally in `snapshots/` (excluded from git) and recorded in an
   append-only SHA-256 hash chain (`out/ledger.jsonl`) summarized by a
   Merkle root (`out/checkpoint.json`) ready for OpenTimestamps or
   Tessera witness anchoring.

## Jurisdiction Coverage (MVP)

- **US Federal (`US-FED`)**: USAspending FY2026 DATA Act quarterly
  certification lag clock across all 111 federal agencies (444
  agency-quarter cells), plus featured federal infrastructure awards.
- **Indiana State (`US-IN`)**: Indiana Data Hub CKAN API transparency
  datasets and Indiana Gateway statewide local government bulk files.
- **Tippecanoe County, Indiana (`US-IN-TIPPECANOE`)**: County budget
  archive probe plus Gateway Form 4B, Form 1, AFR disbursement, and AFR
  debt line items (county code `79`, unit code `0000`, SBOA id
  `79-000.00`).
- **West Lafayette, Indiana (`US-IN-WEST-LAFAYETTE`)**: Municipal web
  portal accessibility probe plus Gateway Form 4B, Form 1, AFR
  disbursement, and AFR debt line items (county code `79`, unit code
  `0302`, SBOA id `79-002.00`).
- **Mexico Federal (`MX-FED`)**: Datos Abiertos (`www.datos.gob.mx`) CKAN
  budget catalog plus SHCP Transparencia Presupuestaria strict-TLS
  accessibility probe.
- **High-impact US slices**: California Open FI$Cal (`US-CA`) monthly
  vendor pointer CSV lag clock, New York City Capital Projects Dashboard
  (`US-NY-NYC`, Socrata `fb86-vt7u`), and City of Chicago Procurement
  Contracts (`US-IL-CHICAGO`, Socrata `rsxa-ify5`).

## Indiana Gateway bulk files

Official source:
[https://gateway.ifionline.org/public/download.aspx](https://gateway.ifionline.org/public/download.aspx)

The public download page serves pipe-delimited (`|`) files.
`/public/api.aspx` is not used. The parser posts the ASP.NET form and
keeps:

- Budget Data, Form 4B (adopted fund budgets and tax rates), year 2026
- Budget Data, Form 1 (line-item budget estimates), year 2026, City/Town
  and County
- Annual Financial Reports, Disbursements by Fund, year 2025
- Annual Financial Reports, Debt, year 2025

Rows are filtered to Tippecanoe County (`79`) and the two target units.
Other units named Tippecanoe Township in other counties are excluded by
county and unit code.

Set `TRACKER_GATEWAY_DIR` to a directory of local pipe-delimited files to
parse without downloading.

Raw downloads are written to `snapshots/` and stay out of git. Store
those payloads in object storage, not in this repository.

## Quick Start

Requires Python 3.9+ (standard library only, zero external packages).

```bash
# 1. Pull live data, build hash-chained ledger, and emit agent-first outputs
python3 run_mvp.py

# 2. Verify 100% of snapshot SHA-256 hashes, hash-chain links, and Merkle root
python3 verify.py

# 3. Query outputs
python3 query.py --summary-json
python3 query.py --late-only --limit 15
python3 query.py --jurisdiction US-IN
python3 query.py --records --jurisdiction US-IN-WEST-LAFAYETTE
python3 query.py --records --jurisdiction US-IN-TIPPECANOE

# 4. Offline unit tests (fixtures only; no network)
python3 -m unittest discover -s tests -v
```

`verify.py` reports `"ok": true` only when every snapshot hash, ledger
link, Merkle root, and JSON/JSONL output checks out.

## Directory Layout

```text
schemas/
  record.schema.json          OC4IDS-aligned project/award/portal record schema
  clock_event.schema.json     Neutral release-lag clock event schema
  ledger_entry.schema.json    Append-only SHA-256 hash-chain entry schema
adapters/
  federal_data_act.py         USAspending FY2026 DATA Act lag clock + awards
  indiana_stack.py            Indiana State, Gateway, Tippecanoe County, West Lafayette
  indiana_gateway.py          Gateway bulk-file download, parse, and unit filters
  mexico_slice.py             Mexico Datos Abiertos CKAN + SHCP TLS probe
  high_impact_slices.py       CA Open FI$Cal, NYC Capital Projects, Chicago Contracts
tests/
  test_indiana_gateway.py     Offline parser and schema tests
  fixtures/indiana_gateway/   Small representative Gateway pipe-delimited samples
ledger.py                     Append-only SHA-256 hash chain + Merkle checkpoint
verify.py                     Standalone cryptographic and JSON/JSONL verifier
query.py                      Agent-first CLI and importable Python query module
run_mvp.py                    End-to-end runner
out/                          Generated machine-readable feeds, manifest, and llms.txt
snapshots/                    Raw hashed source payloads (gitignored)
```
