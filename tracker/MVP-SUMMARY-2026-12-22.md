# Public Ledger Agent-First MVP Summary (Dec 22, 2026 PT)

Local build location: `/workspace/public-ledger/tracker-mvp/` (nothing
committed, pushed, or posted publicly).

## Verification Status

- `python3 run_mvp.py`: exited 0 in 30.7s
- `python3 verify.py`: `"ok": true` (17 ledger entries verified, 16 raw
  snapshots SHA-256 verified, 18 records + 462 release-lag clock events
  validated, 0 errors)
- Merkle root (SHA-256, OpenTimestamps-ready):
  `7a2ec5d320d1067bfab9924ba91ca30b5127a5d26418b97d60b49294233d6a10`

## Live Findings Across 8 Tax Regions

1. **US Federal (`US-FED`)**: 444 FY2026 DATA Act quarterly agency
   certification cells across 111 agencies: 368 on time, 41 late (FFIEC
   Q1 296d, PBGC Q1 267d, DOJ Q1 233d, FFIEC Q2 209d, Heritage Abroad Q2
   178d, PBGC Q2 174d, DHS Q1 170d), 35 never certified. Plus 2 featured
   federal awards (Hudson Tunnel NY-2024-015 and Portal North Bridge
   NJ-2021-001) with explicit `not_reported` for physical progress and
   construction contractors.
2. **Indiana State (`US-IN`)**: Live Indiana Data Hub CKAN API
   (`hub.mph.in.gov`) returned 9 Indiana Transparency Portal datasets
   (including Local Government Distributions updated 2026-12-19, Assets
   Data and Purchase/Travel Card Data updated 2026-12-22, COVID-19 Funds
   Transparency CSV updated 2026-12-16). Indiana Gateway
   (`gateway.ifionline.org`) hosts statewide local government filings
   through 2026 via interactive ASP.NET WebForms only; its linked
   `/public/api.aspx` returned HTTP 404.
3. **Tippecanoe County, IN (`US-IN-TIPPECANOE`)**: Budget archive
   (`tippecanoe.in.gov/Archive.aspx?AMID=40`) returned HTTP 200 with
   static archive document links (`pdf_only`, `machine_readable: false`).
4. **West Lafayette, IN (`US-IN-WEST-LAFAYETTE`)**: Municipal portal
   (`westlafayette.in.gov`) returned HTTP 403 to automated HTTP fetches
   (`blocked_or_broken`, `machine_readable: false`); official local
   filings are routed through Indiana Gateway.
5. **Mexico Federal (`MX-FED`)**: Live Datos Abiertos CKAN API
   (`www.datos.gob.mx`) returned 192 budget datasets when queried with a
   standard browser User-Agent (default bot User-Agent gets HTTP 403);
   sample datasets showed up to 351 days staleness (Banco del Bienestar
   last modified 2026-01-06). SHCP Transparencia Presupuestaria
   (`transparenciapresupuestaria.gob.mx/Obra-Publica-Abierta`) failed
   strict TLS certificate-chain verification (`unable to get local issuer
   certificate`, recorded as `blocked_or_broken`).
6. **California State (`US-CA`)**: CA Open FI$Cal Azure pointer CSV
   returned HTTP 200; newest file `Vendor_FY25P11.csv` has `UploadDate:
   2026-08-01` (144 days stale as of run time).
7. **New York City (`US-NY-NYC`)**: Live Socrata Capital Projects
   Dashboard (`fb86-vt7u`) returned top active `202609` capital projects
   with budget, spend, and phase, while exposing a 219-day lag on
   underlying FMS financial data (`fms_data_date: 2026-05-18`) and
   `not_reported` contractors/deadlines.
8. **Chicago (`US-IL-CHICAGO`)**: Live Socrata Procurement Contracts
   (`rsxa-ify5`) returned recent >$1M contracts with vendor names, award
   amounts, and approval dates (newest approval 2026-12-18, 5 days
   fresh), with actual spend and physical progress `not_reported`.

## Agent-First Deliverables

- Schemas (JSON Schema Draft 2020-12): `schemas/record.schema.json`,
  `schemas/clock_event.schema.json`, `schemas/ledger_entry.schema.json`
- Feeds: `out/records.jsonl`, `out/release_clock.jsonl`,
  `out/coverage_matrix.json`, `out/ledger.jsonl`, `out/checkpoint.json`
- Discovery: `out/agent-manifest.json`, `out/llms.txt`
- CLI / importable module: `query.py` (`--summary-json`, `--late-only`,
  `--jurisdiction`, `--records`, `--verify`) and `verify.py`
