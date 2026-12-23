# Public Ledger Project and Release-Lag Tracker

Stdlib-only Python tools that collect public spending records and release-lag
clock events, then write machine-readable outputs for local verification.

## What the tool does

1. Adapters fetch public sources and write raw responses to `snapshots/`.
2. Each snapshot is appended to a SHA-256 hash chain in the current run
   directory under `out/runs/`.
3. Records and clock events are written as JSONL and checked against the
   schemas in `schemas/`.
4. `verify.py` recomputes snapshot hashes, chain links, derived-feed hashes,
   row counts, ledger pointers, clock invariants, agent-manifest and llms.txt
   hashes, and the Merkle root.

Verification detects edits relative to a retained checkpoint. It does not
prove when a government published something. Someone who rewrites every local
file can recompute a matching checkpoint.

Missing fields are stored as `not_reported`. Federal lateness is measured from
the first certification date in submission history. A later recertification is
recorded separately and is not treated as lateness. `actual_publish_date` holds
a publication date, not a certification date. `lag_days` is set only when both
the due date and the measured certification date are present. If the first
certification falls after a weekend or federal-holiday due date and on or
before the next business day, the status is `undetermined` and lag is null.
Indiana Gateway bulk files use an expected-month window. HTTP Last-Modified is
stored only as server metadata and is not used for lateness. Gateway bulk-file
rows are not marked `late` or `on_time`. A missing certification date after the
due date is `no_date_recorded`. A failed client request is
`client_request_failed`. An incomplete paginated collection does not emit
`late` or `on_time` rows. A failed or empty submission-history response is
`client_request_failed` or `observed`, not `no_date_recorded`.

Each run is written to its own directory under `out/runs/` and is finalized
only after the checkpoint is written. Earlier runs are kept.

## Coverage

- US federal DATA Act certification dates and featured awards
- Indiana Data Hub catalog metadata and Indiana Gateway bulk files
- Tippecanoe County and West Lafayette Gateway extracts, plus portal probes
- Mexico Datos Abiertos catalog and an SHCP portal request
- California Open FI$Cal pointer and storage-file HEAD checks
- New York City capital projects and Chicago contracts

## Indiana Gateway bulk files

Source:
[https://gateway.ifionline.org/public/download.aspx](https://gateway.ifionline.org/public/download.aspx)

The download page is an HTML form. Successful downloads are pipe-delimited
tables. The parser requests:

- Budget Data, Form 4B, year 2026
- Budget Data, Form 1, year 2026, City/Town and County
- Annual Financial Reports, Disbursements by Fund, year 2025
- Annual Financial Reports, Debt, year 2025

Rows are kept when county code is `79` and unit code is `0000` or `0302`.
Set `TRACKER_GATEWAY_DIR` to parse local copies of those files.

`snapshots/` and `out/` are generated at runtime and are gitignored.

## Commands

Python 3.9+; standard library only.

```bash
python3 run_mvp.py
python3 verify.py
python3 query.py --summary-json
python3 query.py --jurisdiction US-IN
python3 query.py --records --jurisdiction US-IN-WEST-LAFAYETTE
python3 query.py --records --jurisdiction US-IN-TIPPECANOE
python3 -m unittest discover -s tests -v
```

## Layout

```text
schemas/                 JSON Schema files
adapters/                Source adapters, including indiana_gateway.py
tests/                   Offline unit tests and small fixtures
ledger.py                Hash chain and Merkle checkpoint
verify.py                Snapshot, chain, and JSON verifier
query.py                 Query CLI
run_mvp.py               End-to-end runner
out/runs/                One directory per completed run (gitignored)
snapshots/               Raw hashed payloads (gitignored)
```
