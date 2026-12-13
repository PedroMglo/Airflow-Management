"""Two disposable TaskFlow DAGs with native dlt state, dbt checks and Assets."""

import csv
import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from airflow.sdk import DAG, Asset, get_current_context, task

ROOT = Path("/tmp/products")
PRODUCTS = ("alpha", "beta")
PHASES = ("stale", "bad", "recover", "replay", "change", "backfill")


def prepare(name):
    folder = ROOT / name
    folder.mkdir()
    (folder / "models").mkdir()
    (folder / "dbt_project.yml").write_text(
        f"name: {name}\nversion: '1.0'\nprofile: {name}\n"
    )
    (folder / "profiles.yml").write_text(f"""{name}:
  target: fixture
  outputs:
    fixture:
      type: postgres
      host: {ROOT}
      port: 5432
      user: {name}
      password: unused
      dbname: {name}
      schema: analytics
      threads: 1
""")
    (folder / "models/schema.yml").write_text("""version: 2
sources:
  - name: raw
    tables:
      - name: readings
        config:
          loaded_at_field: "updated_at::timestamptz"
          freshness:
            error_after: {count: 1, period: day}
models:
  - name: stg_readings
    columns:
      - name: amount
        data_tests:
          - not_null
          - accepted_values:
              arguments: {values: [10, 20, 30, 40], quote: false}
  - name: mart_readings
    config:
      contract: {enforced: true}
    columns:
      - name: id
        data_type: bigint
        data_tests: [unique, not_null]
      - name: amount
        data_type: bigint
""")
    (folder / "models/stg_readings.sql").write_text(
        "select id, amount from {{ source('raw','readings') }}"
    )
    (folder / "models/int_readings.sql").write_text(
        "select id, amount from {{ ref('stg_readings') }}"
    )
    (
        folder / "models/mart_readings.sql"
    ).write_text("""{{ config(materialized='incremental', unique_key='id', on_schema_change='fail') }}
select id, amount from {{ ref('int_readings') }}
{% if is_incremental() %}
except select id, amount from {{ this }}
{% endif %}
""")
    (folder / "snapshots").mkdir()
    (folder / "snapshots/history.yml").write_text("""snapshots:
  - name: reading_history
    relation: ref('mart_readings')
    config:
      strategy: check
      unique_key: id
      check_cols: [amount]
""")
    (folder / "lineage.yml").write_text(
        f"transport:\n  type: file\n  log_file_path: {folder}/events.jsonl\n  append: true\n"
    )


def sample(folder, phase):
    now = datetime.now(UTC).isoformat()
    rows = [
        {"id": i, "seq": i, "amount": i * 10, "updated_at": "2000-01-01T00:00:00Z"}
        for i in (1, 2)
    ]
    if phase == "bad":
        rows.append({"id": 3, "seq": 3, "amount": -1, "updated_at": now})
    if phase == "recover":
        rows.append(
            {"id": 3, "seq": 4, "amount": 30, "updated_at": now, "note": "corrected"}
        )
    if phase == "change":
        rows = [{"id": 1, "seq": 5, "amount": 20, "updated_at": now}]
    if phase == "backfill":
        rows = [{"id": 4, "seq": 0, "amount": 40, "updated_at": "1999-01-01T00:00:00Z"}]
    if phase == "replay":
        return
    if folder.name == "alpha":
        with (folder / "input.csv").open("w") as stream:
            writer = csv.DictWriter(
                stream, fieldnames=["id", "seq", "amount", "updated_at", "note"]
            )
            writer.writeheader()
            writer.writerows(rows)
    else:
        (folder / "input.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in rows)
        )


def run_tool(name, library, *args):
    folder = ROOT / name
    env = os.environ | {
        "PYTHONPATH": os.environ[library],
        "OPENLINEAGE_CONFIG": str(folder / "lineage.yml"),
        "OPENLINEAGE_NAMESPACE": "fixture-" + name,
        "DBT_SEND_ANONYMOUS_USAGE_STATS": "false",
        "DLT_USE_JSON": "simplejson",
        "RUNTIME__DLTHUB_TELEMETRY": "false",
        "DLT_DATA_DIR": str(folder / "state"),
    }
    result = subprocess.run(
        [sys.executable, *args],
        cwd=folder,
        env=env,
        capture_output=True,
        check=False,
        text=True,
        timeout=60,
    )
    if result.returncode:
        print(result.stdout[-1300:], result.stderr[-1100:])
        raise RuntimeError("Fixture tool failed")


def product(name):
    asset = Asset(f"fixture://{name}/mart_readings")
    with DAG(
        f"{name}.sample.validate",
        schedule=None,
        catchup=False,
        start_date=datetime(2026, 1, 1, tzinfo=UTC),
        max_active_runs=1,
        default_args={
            "owner": "fixture",
            "retries": 0,
            "execution_timeout": timedelta(minutes=2),
        },
    ) as dag:

        @task
        def ingest():
            phase = get_current_context()["dag_run"].conf["phase"]
            run_tool(
                name,
                "DLT_LIB",
                str(Path(__file__).with_name("product_ingest.py")),
                phase,
            )

        @task
        def freshness():
            run_tool(
                name,
                "DBT_LIB",
                "-c",
                "from dbt.cli.main import cli; cli()",
                "source",
                "freshness",
            )

        @task
        def build():
            run_tool(
                name, "DBT_LIB", "-c", "from dbt.cli.main import cli; cli()", "build"
            )

        @task(outlets=[asset])
        def publish():
            ctx = get_current_context()
            ctx["outlet_events"][asset].extra = {"phase": ctx["dag_run"].conf["phase"]}

        @task(inlets=[asset])
        def observe():
            context = get_current_context()
            events = context["inlet_events"][asset]
            phases = [event.extra["phase"] for event in events]
            assert phases == list(
                PHASES[2 : PHASES.index(context["dag_run"].conf["phase"]) + 1]
            ), phases
            (ROOT / name / "published").write_text(json.dumps(phases))

        ingest() >> freshness() >> build() >> publish() >> observe()
    return dag


if os.getenv("DISPOSABLE_PRODUCTS") == "true":
    alpha, beta = (product(project) for project in PRODUCTS)


def exercise(name):
    prepare(name)
    folder = ROOT / name
    dag = {"alpha": alpha, "beta": beta}[name]
    for phase in PHASES:
        sample(folder, phase)
        run = dag.test(run_conf={"phase": phase})
        record = json.loads((folder / "ingested").read_text())
        assert record["phase"] == phase
        fresh = json.loads((folder / "target/sources.json").read_text())["results"][0][
            "status"
        ]
        assert fresh == ("error" if phase == "stale" else "pass"), fresh
        if phase != "stale":
            results = json.loads((folder / "target/run_results.json").read_text())[
                "results"
            ]
            failed = [
                value["unique_id"] for value in results if value["status"] == "fail"
            ]
            if phase == "bad":
                assert len(failed) == 1 and "accepted_values" in failed[0], failed
            else:
                assert all(
                    value["status"] in ("pass", "success") for value in results
                ), results
        if phase in ("stale", "bad"):
            assert run.state == "failed" and not (folder / "published").exists()
        else:
            assert run.state == "success"
            assert json.loads((folder / "published").read_text())[-1] == phase
        print("PRODUCT", name, record, run.state, flush=True)
    sql = """select count(*), count(*) filter (where dbt_valid_to is null),
               count(*) filter (where id=1 and amount=10 and dbt_valid_to is not null)
           from analytics.reading_history"""
    observed = subprocess.check_output(
        ["psql", "-XAt", "-h", ROOT, "-U", name, name, "-c", sql], text=True
    ).strip()
    assert observed == "5|4|1", observed
    receipts = [
        folder / "ingested",
        folder / "target/run_results.json",
        folder / "target/manifest.json",
    ]
    before = [path.stat().st_mtime_ns for path in receipts]
    run_tool(
        name,
        "DBT_LIB",
        "-c",
        "from openlineage.dbt import main; raise SystemExit(main())",
        "send-events",
        "--project-dir",
        ".",
        "--profiles-dir",
        ".",
        "--target-path",
        "target",
    )
    events = [
        json.loads(line) for line in (folder / "events.jsonl").read_text().splitlines()
    ]
    assert any(
        event["eventType"] == "COMPLETE"
        and "mart_readings" in event["job"]["name"]
        and event["inputs"]
        and event["outputs"]
        for event in events
    )
    assert {event["job"]["namespace"] for event in events} == {"fixture-" + name}
    assert before == [path.stat().st_mtime_ns for path in receipts]
    print(
        "LINEAGE",
        name,
        len(events),
        sum(
            "columnLineage" in output.get("facets", {})
            for event in events
            for output in event.get("outputs") or []
        ),
        flush=True,
    )


if __name__ == "__main__":
    if (
        os.getenv("DISPOSABLE_PRODUCTS") != "true"
        or set(os.listdir("/sys/class/net")) != {"lo"}
        or os.getenv("AIRFLOW_HOME") != "/tmp/fixture-airflow"
        or os.environ.get("AIRFLOW__DATABASE__SQL_ALCHEMY_CONN") is not None
        or ROOT.exists()
        or not __debug__
    ):
        raise SystemExit("Require isolated products fixture")
    ROOT.mkdir(mode=0o700)
    data = ROOT / "pg"
    subprocess.run(
        ["initdb", "-D", data, "-U", "admin", "--auth-local=trust", "--no-sync"],
        check=True,
    )
    subprocess.run(
        [
            "pg_ctl",
            "-D",
            data,
            "-l",
            ROOT / "pg.log",
            "-o",
            f"-k {ROOT} -h ''",
            "-w",
            "start",
        ],
        check=True,
    )
    try:
        for name in PRODUCTS:
            for stmt in (
                f"CREATE ROLE {name} LOGIN",
                f"CREATE DATABASE {name} OWNER {name}",
                f"REVOKE CONNECT ON DATABASE {name} FROM PUBLIC",
            ):
                subprocess.run(
                    ["psql", "-X", "-h", ROOT, "-U", "admin", "postgres", "-c", stmt],
                    check=True,
                )
        for name, other in zip(PRODUCTS, reversed(PRODUCTS), strict=True):
            denied = subprocess.run(
                ["psql", "-X", "-h", ROOT, "-U", name, other, "-c", "select 1"],
                capture_output=True,
                check=False,
                text=True,
                timeout=10,
            )
            assert (
                denied.returncode and "permission denied for database" in denied.stderr
            )
            exercise(name)
    finally:
        subprocess.run(["pg_ctl", "-D", data, "-m", "fast", "-w", "stop"], check=True)
