"""Exercise native Dag runs and read their Asset effects through the public API."""

import json
import sqlite3
import subprocess
import time
import urllib.error
import urllib.request
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

from inventory import DATABASE, inventory_dag

BASE_URL = "http://127.0.0.1:8080"


def request(path, *, token=None):
    headers = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    with urllib.request.urlopen(
        urllib.request.Request(BASE_URL + path, headers=headers), timeout=3
    ) as response:
        return json.load(response)


def token_for(process):
    for _ in range(40):
        if process.poll() is not None:
            raise RuntimeError("The isolated Airflow API server exited")
        try:
            return request("/auth/token")["access_token"]
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, TimeoutError):
            time.sleep(0.25)
    raise RuntimeError("The isolated Airflow API server did not start")


def main():
    with closing(sqlite3.connect(DATABASE)) as db, db:
        db.executescript(
            "CREATE TABLE facts(revision TEXT PRIMARY KEY, quantity INTEGER NOT NULL);"
            "CREATE TABLE publications(revision TEXT PRIMARY KEY, receipt TEXT UNIQUE NOT NULL);"
        )
    starts = datetime(2026, 1, 1, tzinfo=UTC)
    decisions = [
        ("initial", "success", 1),
        ("initial", "success", 1),
        ("invalid", "failed", 1),
        ("correction", "success", 2),
        ("correction", "success", 2),
    ]
    log = Path("/tmp/observability-api.log")
    with (
        log.open("w") as stream,
        subprocess.Popen(
            [
                "airflow",
                "api-server",
                "--host",
                "127.0.0.1",
                "--port",
                "8080",
                "--workers",
                "1",
            ],
            stdout=stream,
            stderr=subprocess.STDOUT,
        ) as server,
    ):
        try:
            token = token_for(server)
            for offset, (revision, state, total) in enumerate(decisions):
                result = inventory_dag.test(
                    logical_date=starts + timedelta(minutes=offset),
                    run_conf={"revision": revision},
                )
                if str(result.state) != state:
                    raise AssertionError(
                        f"Native Dag state differs for {revision}: {result.state}"
                    )
                rows = request("/api/v2/assets/events", token=token)["asset_events"]
                receipts = {item["extra"]["publication_id"] for item in rows}
                if len(rows) != total or len(receipts) != total:
                    raise AssertionError(
                        f"Expected {total} unique publication events, got {len(rows)}"
                    )
            with closing(sqlite3.connect(DATABASE)) as db:
                revisions = db.execute(
                    "SELECT revision FROM facts ORDER BY revision"
                ).fetchall()
                committed = {
                    row[0] for row in db.execute("SELECT receipt FROM publications")
                }
                if revisions != [("correction",), ("initial",)]:
                    raise AssertionError("A failed revision escaped rollback")
                if committed != receipts:
                    raise AssertionError(
                        "Native Assets do not match the two committed receipts"
                    )
        finally:
            server.terminate()
    print(
        "PASS OBS-RUNTIME-01 five native runs, transactional rollback and two unique Asset events"
    )


if __name__ == "__main__":
    main()
