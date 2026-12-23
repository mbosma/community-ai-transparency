# Public Ledger Project and Release-Lag Tracker

Stdlib-only Python tools that collect public spending records and release-lag
clock events, then write machine-readable outputs for local verification.

## What the tool does

1. Adapters fetch public sources and write raw responses to `snapshots/`.
2. Each snapshot is appended to a SHA-256 hash chain in `out/ledger.jsonl`.
3. Records and clock events are written as JSONL and checked against the
   schemas in `schemas/`.
4. `verify.py` recomputes snapshot hashes, chain links, and the Merkle root.

Missing fields are stored as `not_reported`. `lag_days` is set only when both
the expected date and the publish date come from the source. `on_time` is used
only in that case and only when the lag is zero or negative. A missing
certification date after the due date is `no_date_recorded`. A failed client
request is `client_request_failed`.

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
out/                     Generated feeds (gitignored)
snapshots/               Raw hashed payloads (gitignored)
```
