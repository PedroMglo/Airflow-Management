"""Exercise the manager policy on synthetic TaskFlow tasks with no consumer hooks."""

import argparse
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DAGS = """
from datetime import datetime, timedelta, timezone
from pathlib import Path
from airflow.sdk import DAG, task, Asset

def fixture(name):
    with DAG(
        name+".test.publish", schedule=None, catchup=False, max_active_runs=1,
        start_date=datetime(2026,1,1,tzinfo=timezone.utc),
        dagrun_timeout=timedelta(minutes=1),description="Synthetic",doc_md="Synthetic",
        tags=["project:"+name,"domain:test","criticality:low","type:conformance"],
    ) as dag:
        @task(owner="fixture",retries=0,execution_timeout=timedelta(seconds=30),
              outlets=[Asset("fixture://"+name+"/receipt")])
        def publish(index):
            Path("/tmp/"+name+".executed").touch()
        if name=="gamma":
            publish.expand(index=[1,2])
        else:
            publish(1)
    return dag

alpha, beta, gamma = (fixture(name) for name in ("alpha","beta","gamma"))
"""

SCRIPT = """
import json, os, sqlite3, socket, subprocess, sys
from pathlib import Path
from datetime import datetime, timezone, timedelta
from resource_gate import STATUS, worker_boot_id
from platform_policy import APPROVALS

assert __debug__ and set(os.listdir("/sys/class/net"))=={"lo"}
assert not STATUS.exists() and not Path("/tmp/guard.db").exists()
folder=Path("/tmp/dags")
folder.mkdir()
(folder/"fixtures.py").write_text(DAGS)
projects=[]
values={}
for name in ("alpha","beta","gamma"):
    req={"kind":"connection","id":name+"_source","required_by":[name+".test.publish"],"request_sha256":"a"*64}
    projects.append({"id":name,"allowed_pools":["default_pool"],"allowed_connections":[],"environment":"development","resource_requirements":[req]})
    values[name+":connection:"+req["id"]]={"project_id":name,"environment":"development","status":"VERIFIED",
        "request_sha256":req["request_sha256"],"worker_hostname":socket.gethostname(),
        "network_namespace":os.readlink("/proc/self/ns/net"),"worker_boot_id":worker_boot_id()}
APPROVALS.write_text(json.dumps({"projects":projects}))
def save():
    STATUS.write_text(json.dumps({"schema":1,"resources":values}))
save()
for cmd in [["db","migrate"],["dags","reserialize"]]:
    subprocess.run([sys.executable,"-m","airflow",*cmd],check=True)
from airflow.dag_processing.dagbag import BundleDagBag
bag=BundleDagBag(dag_folder=folder,bundle_path=folder,bundle_name="dags-folder",safe_mode=False)
assert not bag.import_errors,bag.import_errors
# Simulate the worker parsing context, using the official Airflow policy loader.
from unittest.mock import patch
from types import SimpleNamespace
target=SimpleNamespace(dag_id="gamma.test.publish",task_id="publish")
with patch("airflow.sdk.get_parsing_context",return_value=target):
    for status in ("REVOKED","VERIFIED"):
        values["gamma:connection:gamma_source"]["status"]=status
        save()
        worker=BundleDagBag(dag_folder=folder,bundle_path=folder,bundle_name="dags-folder",safe_mode=False)
        assert (target.dag_id in worker.dags)==(status=="VERIFIED"),worker.import_errors
        if status=="REVOKED":
            assert "Required resources pending/revoked/expired" in str(worker.import_errors),worker.import_errors
db=sqlite3.connect("/tmp/guard.db")
cases={
    "pending":{"status":"PENDING_APPROVAL"},
    "expired":{"expires_at":(datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat()},
    "revoked":{"status":"REVOKED"},
    "changed_hash":{"request_sha256":"b"*64},
    "worker_restarted":{"worker_boot_id":"different"},
    "changed_network":{"network_namespace":"different"},
    "wrong_environment":{"environment":"production"},
    "approved":{}
}
reports=[]
key="alpha:connection:alpha_source"
verified=values[key]
for scenario,change in cases.items():
    # Keep the original parsed tasks, as for a revocation after scheduling.
    values[key]=verified|change
    save()
    for name in (("alpha","beta") if scenario=="revoked" else ("alpha",)):
        expected="failed" if change and name=="alpha" else "success"
        dag=bag.dags[name+".test.publish"]
        assert dag.tasks[0].pool=="default_pool"
        before=db.execute("select count(*) from asset_event").fetchone()[0]
        run=dag.test()
        count=db.execute("select count(*) from asset_event").fetchone()[0]-before
        assert run.state==expected and count==int(expected=="success"),(name,scenario,run.state,count)
        assert Path("/tmp/"+name+".executed").exists()==(expected=="success")
        reports.append({"scenario":scenario,"project":name,"dag_state":run.state,"asset_publications":count})
print(json.dumps({"status":"PASS","method":"Airflow BundleDagBag and DAG.test","checks":reports}))
"""


def run(image):
    config = "/opt/airflow/config"
    command = [
        "docker",
        "run",
        "--rm",
        "--pull=never",
        "--network",
        "none",
        "--read-only",
        "--tmpfs",
        "/tmp:rw,size=512m",
        "--tmpfs",
        "/opt/airflow/authorization:rw,size=16m,uid=1000,gid=0,mode=0700",
        "--tmpfs",
        config + ":rw,size=4m,uid=1000,gid=0,mode=0700",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--memory",
        "1g",
        "--cpus",
        "2",
        "--pids-limit",
        "128",
        "--user",
        "1000:0",
        "--entrypoint",
        "python",
        "-i",
    ]
    environment = {
        "AIRFLOW_HOME": "/tmp/airflow",
        "AIRFLOW__DATABASE__SQL_ALCHEMY_CONN": "sqlite:////tmp/guard.db",
        "AIRFLOW__CORE__EXECUTOR": "LocalExecutor",
        "AIRFLOW__CORE__LOAD_EXAMPLES": "false",
        "AIRFLOW__CORE__DAGS_FOLDER": "/tmp/dags",
        "AIRFLOW__OPENLINEAGE__DISABLED": "true",
        "PYTHONPATH": config,
        "HOME": "/tmp",
    }
    for key, value in environment.items():
        command += ["-e", key + "=" + value]
    setup = "from pathlib import Path\n"
    for name in (
        "airflow_local_settings",
        "platform_policy",
        "resource_gate",
        "platform_alerts",
    ):
        code = (ROOT / "infrastructure/airflow" / (name + ".py")).read_text()
        setup += f"Path('{config}/{name}.py').write_text({code!r})\n"
    payload = setup + f"DAGS={DAGS!r}\n" + SCRIPT
    result = subprocess.run(
        command + [image, "-"],
        input=payload,
        text=True,
        capture_output=True,
        check=False,
        timeout=240,
    )
    report = next(
        (
            json.loads(line)
            for line in reversed(result.stdout.splitlines())
            if line.startswith('{"status"')
        ),
        None,
    )
    if (
        result.returncode
        or report is None
        or (result.stdout + result.stderr).count(
            "AirflowFailException: Required resources pending/revoked/expired"
        )
        < 7
    ):
        raise RuntimeError(
            "Native guard test failed: " + (result.stdout + result.stderr)[-1800:]
        )
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", required=True)
    parser.add_argument("--report")
    args = parser.parse_args()
    text = json.dumps(run(args.image), indent=2) + "\n"
    if args.report:
        Path(args.report).write_text(text)
    print(text)
