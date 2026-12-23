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
the first certification date in submission history. When that history was not
read, first dates and the submission count are not reported, and a listed
certification on or before the due date can still be `on_time` with null lag.
A later recertification is recorded separately and is not treated as lateness.
`actual_publish_date` holds a publication date, not a certification date.
`lag_days` is set only when both the due date and the measured certification
date are present. If the UTC date or the America/New_York date of the first
certification falls after a weekend or federal-holiday due date and on or
before the next business day, the status is `undetermined` and lag is null.
Indiana Gateway bulk files use an expected-month window. HTTP Last-Modified is
stored only as server metadata and is not used for lateness. Gateway bulk-file
rows are not marked `late` or `on_time`. A missing certification date after the
due date is `no_date_recorded`. A failed client request is
`client_request_failed`. An incomplete paginated collection does not emit
`late` or `on_time` rows. A failed or empty submission-history response is
`client_request_failed` or `observed`, not `no_date_recorded`.
A source that could not be read is kept as a `client_request_failed` row,
which describes our request and not the source, and is excluded from
`machine_readable_share_pct`. On a `client_request_failed` clock event, and
on a record whose source request failed, `machine_readable` is null. Rows
that were read keep `true` or `false`. Portal-probe records are excluded from
`field_reported_pct`. In `coverage_matrix.json`, `collection_complete`
reports whether paginated federal collection completed; `failed_sources` and
`all_sources_succeeded` report per-source request failures. Each run records
the scope it requested. Places that were not requested are omitted from the
manifest, `llms.txt`, and coverage output.

Each run is written to its own directory under `out/runs/` and is finalized
only after the checkpoint is written. Earlier runs are kept.

## Coverage

A plain `python3 run_mvp.py` requests only the default sources:

- US federal DATA Act certification dates and featured awards
- Indiana Data Hub catalog metadata and Indiana Gateway bulk files
- Tippecanoe County and West Lafayette Gateway extracts, plus portal probes

These places stay in the tree and run only when named with `--include`:

- Mexico Datos Abiertos catalog and an SHCP portal request (`--include mexico`)
- California Open FI$Cal pointer and storage-file HEAD checks (`--include california`)
- New York City capital projects (`--include nyc`)
- Chicago contracts (`--include chicago`)

An unknown `--include` name is an error.

## Third-party data and limits

Source data stays subject to the terms of the agencies that publish it and is
not covered by this repository's AGPL-3.0 or CC BY 4.0 licenses. The Indiana
Gateway fixtures are synthetic. The California and New York City fixtures are
small excerpts of public data. This project is not affiliated with or endorsed
by any government agency.

For federal rows, `late` means the first recorded certification date is after
the listed certification due date. It does not mean the data was published
late, and it is not a finding that any law was broken.

City of Chicago data notice: "This site provides applications using data that
has been modified for use from its original source, www.cityofchicago.org, the
official website of the City of Chicago. The City of Chicago makes no claims
as to the content, accuracy, timeliness, or completeness of any of the data
provided at this site. The data provided at this site is subject to change at
any time. It is understood that the data provided at this site is being used
at one's own risk."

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
python3 run_mvp.py --include mexico
python3 run_mvp.py --include california --include nyc --include chicago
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
