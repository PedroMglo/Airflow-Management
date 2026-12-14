"""Disposable product_acceptance.py subprocess. No Airflow imports in dlt."""

import csv
import json
import os
import sys
from pathlib import Path

if __name__ == "__main__":
    if (
        os.getenv("DISPOSABLE_PRODUCTS") != "true"
        or Path.cwd().parent != Path("/tmp/products")
        or os.getenv("DLT_USE_JSON") != "simplejson"
        or set(os.listdir("/sys/class/net")) != {"lo"}
    ):
        raise SystemExit("Require the disposable products fixture")
    import dlt
    import psycopg2
    from dlt.common import json as serializer

    name = Path.cwd().name
    phase = sys.argv[1]
    if name not in ("alpha", "beta") or not __debug__:
        raise SystemExit("Unknown test project or assertions disabled")
    assert serializer._impl_name == "simplejson" and "orjson" not in sys.modules
    socket = "/tmp/products"
    pipe = dlt.pipeline(
        pipeline_name=name,
        dataset_name="raw",
        pipelines_dir="state",
        destination=dlt.destinations.postgres(
            credentials={
                "username": name,
                "database": name,
                "host": "localhost",
                "port": 5432,
                "query": {"host": socket},
                "password": "unused",
            }
        ),
    )

    increment = dlt.sources.incremental("seq", initial_value=0)

    @dlt.resource(primary_key="id", write_disposition="merge")
    def readings(cursor=increment):
        with open("input.csv" if name == "alpha" else "input.jsonl") as stream:
            records = (
                csv.DictReader(stream) if name == "alpha" else map(json.loads, stream)
            )
            for record in records:
                yield {
                    k: int(v) if k in ("id", "seq", "amount") else v
                    for k, v in record.items()
                    if v is not None and v != ""
                }

    source = (
        readings(dlt.sources.incremental("seq", initial_value=0, end_value=1))
        if phase == "backfill"
        else readings()
    )
    pipe.run(source).raise_on_failed_jobs()
    cursor = pipe.state["sources"][name]["resources"]["readings"]["incremental"]["seq"][
        "last_value"
    ]
    assert (
        cursor
        == {
            "stale": 2,
            "bad": 3,
            "recover": 4,
            "replay": 4,
            "change": 5,
            "backfill": 5,
        }[phase]
    ), cursor
    with (
        psycopg2.connect(host=socket, user=name, dbname=name) as conn,
        conn.cursor() as cur,
    ):
        cur.execute("select count(*), count(distinct id), max(seq) from raw.readings")
        n = 2 if phase == "stale" else (4 if phase == "backfill" else 3)
        assert cur.fetchone() == (n, n, cursor)
        if phase in ("recover", "replay", "backfill"):
            cur.execute("select note from raw.readings where id=3")
            assert cur.fetchone() == ("corrected",)
    assert "orjson" not in sys.modules
    Path("ingested").write_text(
        json.dumps({"phase": phase, "cursor": cursor, "rows": n})
    )
