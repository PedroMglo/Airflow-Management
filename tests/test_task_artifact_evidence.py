"""Synthetic private volumes exercising the native read-only task observer."""

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import promotion_checks as promotion
import task_artifact_evidence as evidence


class TaskArtifactEvidenceTests(unittest.TestCase):
    def setUp(self):
        state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.dag = "wave.index"
        self.mount = state / "private"
        self.mount.mkdir()
        self.run_id = "manual__test"
        key = hashlib.sha256(f"{self.dag}\0{self.run_id}".encode()).hexdigest()
        self.root = self.mount / "evidence" / key
        self.load = {
            "has_data": True,
            "load_packages": [{"load_id": "job.01", "state": "loaded",
                               "jobs": [{"state": "completed_jobs", "failed_message": False}]}],
        }

    def write(self, task, index, attempt, filename, data):
        target = self.root / task / f"map-{index}" / f"attempt-{attempt}" / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(data))
        return target

    def task(self, task_id, index, attempt=1, state="success"):
        return {"task_id": task_id, "map_index": index, "try_number": attempt, "state": state}

    def test_exact_mapped_instances_include_new_load_reuse_and_dbt_quality(self):
        producers = {"dlt": "deliver.stage", "dbt": "deliver.quality"}
        tasks = [self.task(task_id, index, 2 if index else 1)
                 for task_id in producers.values() for index in (0, 1)]
        attempts = promotion.task_instance_attempts(producers, tasks)
        new_load = self.write("deliver.stage", 0, 1, "dlt/load_info.json", self.load)
        self.write("deliver.stage", 1, 2, "dlt/reused.json", {"load_id": "job.02"})
        for index, attempt in ((0, 1), (1, 2)):
            self.write("deliver.quality", index, attempt, "dbt/manifest.json", {
                "metadata": {"invocation_id": f"dbt-{index}"}, "nodes": {"test.wave.ok": {}},
            })
            self.write("deliver.quality", index, attempt, "dbt/run_results.json", {
                "metadata": {"invocation_id": f"dbt-{index}"},
                "results": [{"unique_id": "test.wave.ok", "status": "pass"}],
            })

        native_run = subprocess.run

        def read_artifact(command, **kwargs):
            return native_run([sys.executable, "-B", "-c", command[-1]], **kwargs)

        binding = {"allow_reuse": True}
        with patch.object(promotion.subprocess, "run", side_effect=read_artifact):
            observed = promotion.task_instance_evidence(
                {"Id": "worker"}, self.mount, self.dag, self.run_id, binding, attempts,
            )
            self.assertEqual(observed, {"dbt": True, "load": True, "incremental": False})
            new_load.unlink()
            self.write("deliver.stage", 0, 1, "dlt/reused.json", {"load_id": "job.01"})
            observed = promotion.task_instance_evidence(
                {"Id": "worker"}, self.mount, self.dag, self.run_id, binding, attempts,
            )
            self.assertFalse(observed["load"])
            tasks[1]["try_number"] = 3
            with self.assertRaises(subprocess.CalledProcessError):
                promotion.task_instance_evidence(
                    {"Id": "worker"}, self.mount, self.dag, self.run_id, binding,
                    promotion.task_instance_attempts(producers, tasks),
                )
        self.assertIsNone(promotion.task_instance_attempts(producers, [*tasks, tasks[-1]]))
        self.assertIsNone(promotion.task_instance_attempts(producers, [*tasks, self.task("deliver.stage", -1)]))
        self.assertIsNone(promotion.task_instance_attempts(producers, [*tasks[:-1], tasks[-1] | {"state": "skipped"}]))

    def test_checkpoint_must_have_changed_after_an_existing_baseline(self):
        checkpoint = {
            "before_version": 1, "after_version": 2,
            "previous_checkpoint_present": True, "tracked_state_changed": True,
        }
        target = self.write("inventory", -1, 1, "dlt/load_info.json", self.load | {"checkpoint": checkpoint})
        payload = {"artifacts": str(self.root), "attempts": {"dlt": [("inventory", -1, 1)]},
                   "checkpoint": True, "allow_reuse": False}
        self.assertEqual(evidence.observe(payload), {"dbt": False, "load": True, "incremental": True})
        for change in ({"after_version": 1}, {"previous_checkpoint_present": False}, {"tracked_state_changed": False}):
            with self.subTest(change=change):
                target.write_text(json.dumps(self.load | {"checkpoint": checkpoint | change}))
                with self.assertRaisesRegex(ValueError, "checkpoint did not advance"):
                    evidence.observe(payload)
        target.write_text(json.dumps(self.load | {"checkpoint": checkpoint}))
        self.write("inventory", -1, 1, "dlt/reused.json", {"load_id": "job.02"})
        with self.assertRaisesRegex(ValueError, "Unexpected or ambiguous dlt reuse"):
            evidence.observe(payload)

    def test_task_evidence_requires_the_reviewed_private_mount(self):
        volume = "wave_state"
        path = str(self.mount)
        policy = {"volumes": {"wave": {volume: {
            "name": "dev_wave", "mount_path": path, "mode": "rw", "directory_mode": "0700",
        }}}}
        contract = {"request": {"required_by": [self.dag]}, "access": {
            "type": "volume", "volume": volume, "mount_path": path, "mode": "rw",
        }}
        binding = {"run_key": promotion.TASK_INSTANCE_RUN_KEY, "tasks": {"dlt": "deliver.stage"},
                   "volume": volume, "allow_reuse": True}
        project = {"id": "wave", "components": ["dlt"], "promotion_artifact_tasks": {self.dag: binding},
                   "resource_envelopes": [{"kind": "access", "project_id": "wave", "environment": "development",
                                           "request": contract}]}
        mount = {"Destination": path, "Type": "volume", "Name": "dev_wave", "RW": True}
        self.assertEqual(promotion.promotion_tasks(project, [self.dag]), {self.dag: binding})
        self.assertEqual(promotion.evidence_mount(project, self.dag, volume, policy, {"Mounts": [mount]}), self.mount)
        with self.assertRaisesRegex(ValueError, "Missing approved private"):
            promotion.evidence_mount(project, "wave.other", volume, policy, {"Mounts": [mount]})
        for change in ({"Name": "other"}, {"Type": "bind"}, {"RW": False}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "evidence mount differs"):
                promotion.evidence_mount(project, self.dag, volume, policy, {"Mounts": [mount | change]})
        with self.assertRaisesRegex(ValueError, "evidence mount differs"):
            promotion.evidence_mount(project, self.dag, volume, policy, {
                "Mounts": [mount, {"Destination": path + "/evidence/other"}],
            })
