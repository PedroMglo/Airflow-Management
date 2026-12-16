"""Synthetic incremental SQL publication for a credential-free Airflow smoke."""

import sqlite3
import uuid
from contextlib import closing

from airflow.sdk import Asset, Metadata, dag, get_current_context, task
from airflow.sdk.exceptions import AirflowFailException, AirflowSkipException

DATABASE = "/tmp/observability-business.sqlite"
ASSET = Asset(
    name="fixture.inventory.ready",
    uri="postgres://fixture.invalid/fixture/public/inventory",
)


@dag(dag_id="mesh-fixture.inventory", schedule=None, catchup=False)
def inventory():
    @task
    def check_source():
        return get_current_context()["dag_run"].conf["revision"]

    @task
    def apply_revision(revision):
        if revision not in {"initial", "correction", "invalid"}:
            raise AirflowFailException("unexpected synthetic source revision")
        with closing(sqlite3.connect(DATABASE)) as db, db:
            previous = db.execute(
                "SELECT receipt FROM publications WHERE revision = ?", (revision,)
            ).fetchone()
            if previous:
                return None
            db.execute("INSERT INTO facts VALUES (?, ?)", (revision, len(revision)))
            if revision == "invalid":
                raise AirflowFailException("synthetic quality failed")
            receipt = str(
                uuid.uuid5(uuid.NAMESPACE_URL, f"fixture.inventory/{revision}")
            )
            db.execute("INSERT INTO publications VALUES (?, ?)", (revision, receipt))
        return receipt

    @task(outlets=[ASSET])
    def deliver(receipt):
        if receipt is None:
            raise AirflowSkipException("no new committed publication")
        yield Metadata(ASSET, {"publication_id": receipt})

    deliver(apply_revision(check_source()))


inventory_dag = inventory()
