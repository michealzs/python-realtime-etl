import json
import logging
import os
import sys
from pathlib import Path

import psycopg2
import requests

APP_DIR = Path(__file__).resolve().parent
CONFIG_PATH = Path(os.environ.get("CONFIG_PATH", APP_DIR / "config.json"))
LOG_PATH = Path(os.environ.get("LOG_PATH", APP_DIR / "logs" / "etl.log"))
SUMMARY_PATH = Path(os.environ.get("SUMMARY_PATH", APP_DIR / "output" / "summary.json"))
API_BASE = os.environ.get("API_BASE", "http://localhost:8080/api/records")


def setup_logging():
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        filename=str(LOG_PATH),
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )


def load_config():
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def fetch_all_records():
    all_records = []
    page = 1
    while True:
        resp = requests.get(API_BASE, params={"page": page, "per_page": 20}, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        if not data:
            break
        all_records.extend(data)
        page += 1
    return all_records


def is_valid_email(email):
    if "@" not in email or email.count("@") != 1:
        return False
    local, domain = email.rsplit("@", 1)
    return bool(domain)


def is_valid_email_domain(email):
    if "@" not in email or email.count("@") != 1:
        return False
    local, domain = email.rsplit("@", 1)
    if not domain:
        return False
    if "." not in domain:
        return False
    if any(not part for part in domain.split(".")):
        return False
    return True


def transform_and_insert(records, db_config):
    active_rows = []
    rejected_rows = []
    all_fetched_ids = []

    for record in records:
        if record.get("status", "").strip() != "active":
            continue

        # Check required fields exist
        if not all(k in record for k in ("id", "name", "email")):
            rec_id = record.get("id")
            if rec_id is not None:
                rec_id = int(rec_id)
            rejected_rows.append((rec_id, "missing_fields", json.dumps(record)))
            continue

        # Check id is not null/empty and name/email are not empty after trimming
        if record["id"] in (None, "") or str(record["name"]).strip() in ("",) or str(record["email"]).strip() in ("",):
            rejected_rows.append((int(record["id"]), "missing_fields", json.dumps(record)))
            continue

        name = str(record["name"]).strip()
        email = str(record["email"]).strip().lower()

        if not is_valid_email(email):
            rejected_rows.append((int(record["id"]), "invalid_email", json.dumps(record)))
            continue

        if not is_valid_email_domain(email):
            rejected_rows.append((int(record["id"]), "invalid_email_domain", json.dumps(record)))
            continue

        active_rows.append(
            (
                int(record["id"]),
                name,
                email,
                record.get("score"),
                record.get("created_at"),
            )
        )
        all_fetched_ids.append(int(record["id"]))

    conn = psycopg2.connect(
        host=db_config["host"],
        port=db_config["port"],
        database=db_config["database"],
        user=db_config["user"],
        password=db_config["password"],
    )
    with conn.cursor() as cur:
        for row in active_rows:
            cur.execute(
                "INSERT INTO active_records (id, name, email, score, created_at, deleted_at) "
                "VALUES (%s, %s, %s, %s, %s, NULL) "
                "ON CONFLICT (id) DO UPDATE SET "
                "name = EXCLUDED.name, email = EXCLUDED.email, "
                "score = EXCLUDED.score, created_at = EXCLUDED.created_at, "
                "deleted_at = NULL",
                row,
            )
        for row in rejected_rows:
            cur.execute(
                "INSERT INTO rejected_records (id, reason, raw_data) VALUES (%s, %s, %s)",
                row,
            )

        if all_fetched_ids:
            cur.execute(
                "UPDATE active_records SET deleted_at = CURRENT_TIMESTAMP "
                "WHERE deleted_at IS NULL AND id NOT IN %s",
                (tuple(all_fetched_ids),),
            )
        else:
            cur.execute(
                "UPDATE active_records SET deleted_at = CURRENT_TIMESTAMP "
                "WHERE deleted_at IS NULL"
            )
        soft_deleted_count = cur.rowcount

        conn.commit()
    conn.close()
    return active_rows, rejected_rows, soft_deleted_count


def write_audit_row(records_fetched, inserted_count, rejected_count, soft_deleted_count, db_config):
    conn = psycopg2.connect(
        host=db_config["host"],
        port=db_config["port"],
        database=db_config["database"],
        user=db_config["user"],
        password=db_config["password"],
    )
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO etl_runs (records_fetched, inserted_count, rejected_count, soft_deleted_count) "
            "VALUES (%s, %s, %s, %s)",
            (records_fetched, inserted_count, rejected_count, soft_deleted_count),
        )
        conn.commit()
    conn.close()


def write_summary(active_rows, rejected_rows, records_fetched, output_path):
    from collections import Counter

    by_reason = Counter()
    for row in rejected_rows:
        by_reason[row[1]] += 1

    scores = [row[3] for row in active_rows if row[3] is not None]
    average_score = round(sum(scores) / len(scores), 3) if scores else None

    domains = Counter()
    for row in active_rows:
        domains[row[2].split("@")[1]] += 1
    top_domains = [d for d, _ in domains.most_common()]
    top_domains.sort(key=lambda d: (-domains[d], d))
    top_domains = top_domains[:3]

    summary = {
        "records_fetched": records_fetched,
        "active_inserted": len(active_rows),
        "rejected_total": len(rejected_rows),
        "rejected_by_reason": dict(by_reason),
        "average_score": average_score,
        "top_domains": top_domains,
    }
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2)


def main():
    setup_logging()
    try:
        config = load_config()
        records = fetch_all_records()
        active_rows, rejected_rows, soft_deleted_count = transform_and_insert(records, config)
        logging.info(
            f"Inserted {len(active_rows)} active records, rejected {len(rejected_rows)} records, "
            f"soft-deleted {soft_deleted_count} records"
        )
        write_audit_row(
            len(records), len(active_rows), len(rejected_rows), soft_deleted_count, config
        )
        write_summary(active_rows, rejected_rows, len(records), str(SUMMARY_PATH))
    except Exception as exc:
        logging.error(f"ETL failed: {exc}")
        sys.exit(1)


if __name__ == "__main__":
    main()
