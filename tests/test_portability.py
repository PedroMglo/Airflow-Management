"""Portable release regressions. Compose renders locally without daemon access."""

import configparser
import hashlib
import io
import json
import os
import shutil
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts import platform_release as release
from scripts.catalog import render
from scripts.runner_state import installation

ROOT = Path(__file__).resolve().parents[1]
ID = "sha256:" + "a" * 64


class PortableTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.state = self.root / "private"
        self.state.mkdir(mode=0o700)
        self.checkout = self.root / "checkout"
        self.checkout.mkdir()

    def test_runner_location_private_and_idempotent(self):
        binary = self.state / "tools/bin/python"
        binary.parent.mkdir(parents=True)
        binary.symlink_to(sys.executable)
        with patch.dict(os.environ, {"AIRFLOW_MANAGEMENT_STATE_DIR": str(self.state)}):
            self.assertEqual(installation(self.checkout), binary)
            link = self.checkout / ".local"
            self.assertFalse(link.exists())
            for _ in range(2):
                self.assertEqual(installation(self.checkout, attach=True), binary)
            self.assertEqual(link.resolve(), self.state)
            self.state.chmod(0o777)
            with self.assertRaises(ValueError):
                installation(self.checkout)
            self.state.chmod(0o700)
            other = self.root / "other"
            other.mkdir()
            (other / ".local").symlink_to(self.checkout)
            with self.assertRaises(ValueError):
                installation(other, attach=True)
        for value in ("relative", "/tmp/unsafe\ncommand"):
            with (
                patch.dict(os.environ, {"AIRFLOW_MANAGEMENT_STATE_DIR": value}),
                self.assertRaises(ValueError),
            ):
                installation(self.checkout)

    def archive(self, tag=None):
        data = b'{"architecture":"amd64","os":"linux"}'
        contents = {
            "config.json": data,
            "manifest.json": json.dumps(
                [{"Config": "config.json", "RepoTags": tag}]
            ).encode(),
        }
        target = self.root / "images.tar"
        with tarfile.open(target, "w") as archive:
            for name, value in contents.items():
                member = tarfile.TarInfo(name)
                member.size = len(value)
                archive.addfile(member, io.BytesIO(value))
        return {"sha256:" + hashlib.sha256(data).hexdigest()}, release.sha(target)

    def test_native_import_only_when_missing_and_always_recheck(self):
        ids, digest = self.archive()
        with (
            patch.object(release, "inventory", side_effect=[set(), set(), ids, ids]),
            patch.object(release, "command") as command,
        ):
            image = release.image_transfer
            self.assertEqual(
                image(self.root, ids, digest, verify=False, dry_run=True), 1
            )
            command.assert_not_called()
            self.assertEqual(
                image(self.root, ids, digest, verify=False, dry_run=False), 0
            )
            self.assertEqual(
                image(self.root, ids, digest, verify=False, dry_run=False), 0
            )
            command.assert_called_once_with(
                "docker", "image", "load", "--input", self.root / "images.tar"
            )

    def test_bad_image_or_unsafe_tag_never_loaded(self):
        with patch.object(release, "command") as command:
            ids, digest = self.archive()
            for value, expected in [
                (ids, "0" * 64),
                ({ID}, digest),
                self.archive(["existing:latest"]),
            ]:
                with self.assertRaises(ValueError):
                    release.image_transfer(
                        self.root, value, expected, verify=False, dry_run=False
                    )
            command.assert_not_called()

    def test_foreign_active_and_modified_containers_rejected(self):
        record = {"services": {"worker": ID}}
        model = {"name": "example", "services": {"worker": {}}}
        obj = {
            "Image": ID,
            "Config": {
                "Labels": {
                    release.LABEL: "kit",
                    "com.docker.compose.config-hash": "abc",
                }
            },
            "HostConfig": {"RestartPolicy": {"Name": "no"}},
            "State": {"Status": "created"},
        }
        with (
            patch.object(release, "containers") as current,
            patch.object(release, "command", return_value=""),
        ):
            for change in (
                {"Image": "old"},
                {"Config": {"Labels": {}}},
                {"State": {"Status": "running"}},
                {"HostConfig": {"RestartPolicy": {"Name": "always"}}},
            ):
                current.return_value = {"worker": obj | change}
                with self.assertRaises(ValueError):
                    release.inspect_target(model, record, "kit", {"worker": "abc"})
            current.return_value = {"worker": obj}
            self.assertEqual(
                release.inspect_target(model, record, "kit", {"worker": "abc"}), []
            )
            with self.assertRaises(ValueError):
                release.inspect_target(model, record, "kit", {"worker": "drift"})

    def test_config_label_does_not_override_real_container_limits(self):
        service = {
            "cpus": "2.0",
            "mem_limit": "536870912",
            "pids_limit": 128,
            "read_only": True,
            "cap_drop": ["ALL"],
        }
        host = {
            "Memory": 536870912,
            "NanoCpus": 2000000000,
            "PidsLimit": 128,
            "ReadonlyRootfs": True,
            "CapDrop": ["ALL"],
        }
        release.check_limits(service, {"HostConfig": host})
        for change in (
            {"Memory": 0},
            {"NanoCpus": 1000000000},
            {"PidsLimit": 0},
            {"ReadonlyRootfs": False},
            {"CapDrop": []},
            {"Privileged": True},
            {"DeviceRequests": [{}]},
        ):
            with self.assertRaises(ValueError):
                release.check_limits(service, {"HostConfig": host | change})

    def test_production_receipt_cannot_override_policy(self):
        state, compose = release.paths(self.root, "prd")
        compose.touch()
        for file in (
            "generated/airflow.cfg",
            "release.env",
            "runtime.env",
            "deployments/current.json",
        ):
            (state / file).parent.mkdir(parents=True, exist_ok=True)
            (state / file).touch()
        (self.root / "policies").mkdir()
        (self.root / "policies/runtime-images.json").write_text(
            json.dumps({"images": {ID: {"production_allowed": False}}})
        )
        for status, error in (
            ("RESUMING", "successful receipt"),
            ("PASS", "Production runtime blocked"),
        ):
            (state / "deployments/current.json").write_text(
                json.dumps(
                    {
                        "manager_commit": "rev",
                        "status": status,
                        "projects": [],
                        "runtime_image": ID,
                    }
                )
            )
            with (
                patch.object(release, "command"),
                self.assertRaisesRegex(ValueError, error),
            ):
                release.describe(self.root, "prd", "rev")

    def test_live_compose_render_is_separate_and_relocatable(self):
        for name in ("compose.yaml", "compose.airflow.yaml", "compose.production.yaml"):
            shutil.copyfile(ROOT / name, self.root / name)
        shutil.copytree(
            ROOT / "infrastructure/lineage", self.root / "infrastructure/lineage"
        )
        models = {}
        for env in ("prd", "dev"):
            state, _ = release.paths(self.root, env)
            (state / "secrets").mkdir(parents=True, exist_ok=True)
            (state / "runtime.env").write_text(f"FIXTURE={env}\n")
            (state / "release.env").write_text(
                f"AIRFLOW_RUNTIME_IMAGE={ID}\nREDIS_IMAGE=redis@{ID}\n"
            )
            for key in ("redis-password", "api-secret", "jwt-secret", "fernet-key"):
                (state / "secrets" / key).write_text(env)
            (state / "secrets/database-uri").write_text(f"postgresql://test/{env}")
            render(
                {"projects": []},
                state / "generated/airflow.cfg",
                production=env == "prd",
            )
            if env == "dev":
                (state / "generated/workloads.json").write_text('{"services":{}}')
            parser = configparser.ConfigParser()
            parser.read(state / "generated/airflow.cfg")
            self.assertEqual(
                parser.getint("celery", "worker_concurrency"), 4 if env == "prd" else 2
            )
            models[env] = json.loads(
                release.compose(
                    self.root, env, "config", "--format", "json", "--no-path-resolution"
                )
            )
            stack = models[env]["services"]
            self.assertEqual(
                stack["api"]["ports"][0]["published"],
                "19880" if env == "prd" else "18880",
            )
            for service in release.AIRFLOW:
                self.assertEqual(stack[service]["environment"]["FIXTURE"], env)
                self.assertEqual(stack[service]["image"], ID)
            worker = stack["worker"]
            self.assertEqual(
                int(worker["mem_limit"]), (4096 if env == "prd" else 2048) * 1024**2
            )
            self.assertEqual(float(worker["cpus"]), 4 if env == "prd" else 2)
            self.assertTrue(worker["read_only"])
            self.assertEqual(worker["cap_drop"], ["ALL"])
            self.assertEqual(worker["environment"]["AIRFLOW__CORE__FERNET_KEY"], "")
        self.assertNotIn("casa", json.dumps(models["prd"]))
        self.assertEqual(set(models["prd"]["services"]), release.AIRFLOW | {"redis"})
        for svc in models["prd"]["services"].values():
            for mount in svc["volumes"]:
                if mount["type"] == "bind" and ".local/" in mount["source"]:
                    self.assertIn(".local/environments/prd/", mount["source"])
        release.check_pair(models, self.root)
        (self.root / ".local/environments/prd/secrets/jwt-secret").write_text("dev")
        with self.assertRaisesRegex(ValueError, "shared private key"):
            release.check_pair(models, self.root)
        models["prd"]["name"] = models["dev"]["name"]
        with self.assertRaisesRegex(ValueError, "collision"):
            release.check_pair(models, self.root)

    def test_existing_backup_requires_independent_hash_and_images_only(self):
        ids, digest = self.archive()
        path = self.root / "manifest.json"
        path.write_text(
            json.dumps(
                {
                    "contract_version": 1,
                    "owner": "Airflow-Management",
                    "images": {"approved_runtime": next(iter(ids))},
                    "files": {"images.tar": {"sha256": digest}},
                }
            )
        )
        args = SimpleNamespace(
            kit=self.root,
            environment="dev",
            operation="verify",
            sha256="wrong",
            dry_run=False,
            images_only=True,
        )
        with (
            patch.object(release, "inventory", return_value=ids),
            patch.object(release, "command") as docker,
        ):
            with self.assertRaisesRegex(ValueError, "Trusted"):
                release.recover(args, self.root, {}, {}, None, None)
            args.sha256 = release.sha(path)
            self.assertEqual(
                release.recover(args, self.root, {}, {}, None, None)["status"],
                "IMAGES_VERIFIED",
            )
            args.images_only = False
            with self.assertRaisesRegex(ValueError, "DEV images only"):
                release.recover(args, self.root, {}, {}, None, None)
            docker.assert_not_called()

    def test_reject_partial_or_mismatched_release_before_creating_services(self):
        ids, digest = self.archive()
        record = {
            "services": {"worker": next(iter(ids))},
            "runtime": ID,
            "network_control": ID,
        }
        manifest = {
            "format": 1,
            "manager_commit": "rev",
            "platform": "linux/amd64",
            "environments": {"dev": record},
            "images_sha256": digest,
        }
        path = self.root / "manifest.json"
        path.write_text(json.dumps(manifest))
        args = SimpleNamespace(
            kit=self.root,
            environment="dev",
            operation="bootstrap",
            sha256=release.sha(path),
            dry_run=False,
            images_only=False,
        )
        with patch.object(release, "command") as docker:
            for revision, architecture in [
                ("other", "linux/amd64"),
                ("rev", "linux/arm64"),
                ("rev", "linux/amd64"),
            ]:
                with self.assertRaises(ValueError):
                    release.recover(
                        args,
                        self.root,
                        {"dev": {"services": {"worker": {}}}},
                        {"dev": {"runtime": "different"}},
                        revision,
                        architecture,
                    )
            docker.assert_not_called()
