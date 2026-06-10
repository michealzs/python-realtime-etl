# Real-time ETL Pipeline

A small ETL pipeline that pulls records from a local HTTP API and loads them into
PostgreSQL. It has three pieces:

- **`app/mock_api.py`** — a Flask server on port `8080` that paginates the seed data
  in `app/data/records.json`.
- **`app/config.json`** — flat JSON with the Postgres connection parameters.
- **`app/etl.py`** — fetches every page from the API, normalizes and validates each
  record, upserts the valid ones into Postgres, soft-deletes records that are no longer
  present, writes an audit row, and emits a run summary.

Everything runs from the repo with **relative paths** and **without root**. The only
dependency you need to provide externally is a PostgreSQL instance, which the included
`docker-compose.yml` brings up for you.

## Layout

```
app/
├── mock_api.py        # Flask API on :8080 (GET /api/health, GET /api/records)
├── etl.py             # the ETL pipeline
├── config.json        # Postgres connection params
├── schema.sql         # the three tables (active_records, rejected_records, etl_runs)
├── docker-compose.yml # Postgres 15 with schema.sql auto-loaded
├── requirements.txt   # flask, psycopg2-binary, requests
├── data/records.json  # seed data (with messy edge cases)
├── logs/              # etl.log is written here
└── output/            # summary.json is written here
```

## Requirements

- Python 3.11 (the pinned `requirements.txt` ships wheels for 3.11; newer Python may
  need to build `psycopg2-binary` from source)
- Docker + Docker Compose (for the local Postgres)

## Setup

```bash
cd app
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## 1. Start Postgres

`docker-compose.yml` starts Postgres 15 (db `etldb`, user/password `postgres`) and loads
`schema.sql` automatically the first time the data volume is created.

```bash
cd app
docker compose up -d
```

The three tables are created on first start:

- `active_records (id, name, email, score, created_at, deleted_at)`
- `rejected_records (id, reason, raw_data, rejected_at)`
- `etl_runs (id, records_fetched, inserted_count, rejected_count, soft_deleted_count)`

> If you already have Postgres running and just want the schema, load it manually:
> `psql -h localhost -U postgres -d etldb -f schema.sql`

## 2. Run the mock API

In one terminal (from `app/`):

```bash
python mock_api.py
```

Quick check:

```bash
curl http://localhost:8080/api/health
# {"status": "ok"}

curl 'http://localhost:8080/api/records?page=1&per_page=20'
# first 20 records; pages past the end return []
```

## 3. Run the ETL

In a second terminal (from `app/`, with the venv activated and the API running):

```bash
python etl.py
```

On success it exits `0`. On an API error (non-200) or a DB connection failure it logs
the error and exits non-zero.

## What it does to each record

1. Only records whose `status` is exactly `"active"` (after stripping whitespace) are
   processed; everything else is silently ignored.
2. `name` and `email` are trimmed; `email` is lowercased.
3. Validation, in order:
   - missing/empty `id`, `name`, or `email` -> rejected, reason `missing_fields`
   - email not having exactly one `@` with a non-empty domain -> `invalid_email`
   - domain without a dot that has content on both sides (e.g. `@localhost`,
     `@example.`) -> `invalid_email_domain`
4. Valid records are **upserted** into `active_records` (`ON CONFLICT (id) DO UPDATE`),
   which also clears `deleted_at` back to `NULL` if the record was previously
   soft-deleted.
5. After the batch, any `active_records` row not seen in this run is **soft-deleted**
   (`deleted_at = CURRENT_TIMESTAMP`).
6. Rejected records are stored in `rejected_records` with the original `id` and the
   original JSON in `raw_data`.
7. One audit row is appended to `etl_runs`.

## Outputs

### `output/summary.json`

```json
{
  "records_fetched": 70,
  "active_inserted": 33,
  "rejected_total": 9,
  "rejected_by_reason": {
    "missing_fields": 4,
    "invalid_email": 2,
    "invalid_email_domain": 3
  },
  "average_score": 516.969,
  "top_domains": [
    "example.com",
    "corp.io",
    "mail.org"
  ]
}
```

- `average_score` is the mean of non-null scores rounded to 3 decimals, or `null`.
- `top_domains` is a flat array of up to 3 domain strings, sorted by frequency
  (descending) then alphabetically (ascending) as the tie-breaker.

### `logs/etl.log`

One line per run, with a timestamp and space-separated counts:

```
2026-06-10 15:18:39,274 INFO Inserted 33 active records, rejected 9 records, soft-deleted 0 records
```

### `etl_runs` table

```bash
docker exec realtime-etl-postgres \
  psql -U postgres -d etldb \
  -c "SELECT * FROM etl_runs ORDER BY id DESC LIMIT 1;"
```

## Configuration overrides

`config.json` holds the DB params (`host`, `port`, `database`, `user`, `password`).
The ETL also honours these environment variables if you need to point it elsewhere
without editing files:

- `CONFIG_PATH`, `LOG_PATH`, `SUMMARY_PATH`, `API_BASE` (for `etl.py`)
- `RECORDS_PATH` (for `mock_api.py`)

## Tear down

```bash
cd app
docker compose down        # keep the data volume
docker compose down -v     # also drop the data (schema reloads on next up)
```
