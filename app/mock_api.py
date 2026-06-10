import json
import os

from flask import Flask, request

app = Flask(__name__)

# Path to the source records file. Repo-relative by default, overridable via env.
RECORDS_PATH = os.environ.get(
    "RECORDS_PATH",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "records.json"),
)

with open(RECORDS_PATH, "r", encoding="utf-8") as f:
    RECORDS = json.load(f)


@app.route("/api/records")
def get_records():
    page = request.args.get("page", 1, type=int)
    per_page = request.args.get("per_page", 20, type=int)
    if per_page <= 0:
        per_page = 20
    start = (page - 1) * per_page
    end = start + per_page
    return RECORDS[start:end]


@app.route("/api/health")
def health():
    return {"status": "ok"}


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8080)
