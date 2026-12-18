"""Read evidence retained by the exact Airflow task instances on a DEV worker."""

import json
import re
import stat
import sys
from pathlib import Path


def read_artifact(path, limit):
    if path.resolve(strict=True) != path:
        raise ValueError("Linked native artifact")
    if not stat.S_ISREG(path.stat().st_mode):
        raise ValueError("Native artifact must be a regular file")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Native artifact exceeds its size limit")
    return json.loads(data)


def dbt_passed(directory):
    results = read_artifact(directory / "run_results.json", 32 * 1024 * 1024)
    manifest = read_artifact(directory / "manifest.json", 32 * 1024 * 1024)
    invocation = results["metadata"]["invocation_id"]
    rows = results["results"]
    if (not invocation or invocation != manifest["metadata"]["invocation_id"]
            or not any(row["unique_id"].startswith("test.") and row["status"] == "pass" for row in rows)
            or not all(row["status"] in {"success", "pass"}
                       and row["unique_id"] in manifest["nodes"] for row in rows)):
        raise ValueError("Native dbt quality evidence failed")


def valid_load_id(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", value)


def dlt_outcome(directory, *, checkpoint_required, allow_reuse):
    loaded, reused = directory / "load_info.json", directory / "reused.json"
    if reused.exists() or reused.is_symlink():
        if not allow_reuse or loaded.exists() or loaded.is_symlink():
            raise ValueError("Unexpected or ambiguous dlt reuse")
        proof = read_artifact(reused, 4096)
        if set(proof) != {"load_id"} or not valid_load_id(proof["load_id"]):
            raise ValueError("Invalid native dlt reuse")
        return "reuse"

    proof = read_artifact(loaded, 4 * 1024 * 1024)
    packages = proof["load_packages"]
    if proof["has_data"] is not True or not isinstance(packages, list) or not packages:
        raise ValueError("No native dlt load")
    ids = set()
    for package in packages:
        load_id = package["load_id"]
        jobs = package["jobs"]
        if (not valid_load_id(load_id) or load_id in ids or package["state"] != "loaded"
                or not isinstance(jobs, list) or not jobs
                or any(job["state"] != "completed_jobs" or job["failed_message"] is not False for job in jobs)):
            raise ValueError("Native dlt load jobs incomplete or failed")
        ids.add(load_id)

    if checkpoint_required:
        checkpoint = proof["checkpoint"]
        before, after = checkpoint["before_version"], checkpoint["after_version"]
        if (type(before) is not int or type(after) is not int or not 0 <= before < after
                or checkpoint["previous_checkpoint_present"] is not True
                or checkpoint["tracked_state_changed"] is not True):
            raise ValueError("Native dlt checkpoint did not advance")
        return "incremental"
    return "load"


def observe(value):
    root = Path(value["artifacts"])
    result = {"dbt": False, "load": False, "incremental": False}
    for component, attempts in value["attempts"].items():
        for task_id, map_index, try_number in attempts:
            path = root / task_id / f"map-{map_index}" / f"attempt-{try_number}" / component
            if component == "dbt":
                dbt_passed(path)
                result["dbt"] = True
            elif component == "dlt":
                outcome = dlt_outcome(path, checkpoint_required=value["checkpoint"], allow_reuse=value["allow_reuse"])
                result["load"] |= outcome in {"load", "incremental"}
                result["incremental"] |= outcome == "incremental"
            else:
                raise ValueError("Unknown task evidence component")
    return result


if __name__ == "__main__":
    print("NATIVE_OBSERVATION " + json.dumps(observe(json.load(sys.stdin))))
