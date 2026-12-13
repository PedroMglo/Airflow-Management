"""A resumed isolated restore must authenticate its own immutable payload."""

import hashlib
import json
import secrets
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from restore_platform_backup import (
    authenticated_manifest,
    verify_payload,
    verify_resume_archive,
)

from scripts.platform_backup import capture_scope, copy_private, encrypt


class RecoveryIntegrityTests(unittest.TestCase):
    def test_resume_rejects_another_archive(self):
        with tempfile.TemporaryDirectory() as folder:
            archive = Path(folder) / "archive.gpg"
            archive.write_bytes(b"different archive")
            with self.assertRaisesRegex(ValueError, "differs"):
                verify_resume_archive(
                    {"archive_sha256": hashlib.sha256(b"original archive").hexdigest()},
                    archive,
                )

    def test_modified_recovered_payload_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder)
            (source / "state.json").write_bytes(b"modified checkpoint")
            with self.assertRaisesRegex(RuntimeError, "hash mismatch"):
                verify_payload(
                    source,
                    {
                        "state.json": {
                            "sha256": hashlib.sha256(b"original checkpoint").hexdigest()
                        }
                    },
                )

    def test_backup_scope_is_derived_from_paused_release_inputs(self):
        def project(name):
            return {
                "id": name,
                "commit": "a" * 40,
                "environment": "conformance",
                "enabled": True,
                "resource_envelopes": [],
            }

        receipt = {
            "status": "PASS",
            "manager_commit": "c" * 40,
            "projects": [project("alpha"), project("beta")],
            "observed_versions": {"alpha.job": "a" * 40, "beta.job": "a" * 40},
        }
        policy = {
            "credential_refs": {
                "alpha_ref": {
                    "project_id": "alpha",
                    "login": "alpha_reader",
                    "schema": "alpha_conformance",
                    "host": "postgres",
                }
            }
        }
        scope = capture_scope(receipt, policy)
        self.assertEqual(set(scope["bundle_commits"]), {"alpha", "beta"})
        self.assertEqual(scope["roles"][-1], "alpha_reader")
        for change in (
            {"observed_versions": {}},
            {"status": "APPLYING"},
            {"projects": [project("alpha") | {"environment": "production"}]},
        ):
            with self.assertRaises(ValueError):
                capture_scope(receipt | change, policy)
        policy["credential_refs"]["alpha_ref"]["schema"] = "operational"
        with self.assertRaises(ValueError):
            capture_scope(receipt, policy)

    def test_gpg_stream_and_authenticated_resume(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        home = root / "gnupg"
        home.mkdir(mode=0o700)
        key = root / "key"
        key.touch(mode=0o600)
        key.write_text(secrets.token_hex(32))
        common = [
            "gpg",
            "--no-options",
            "--homedir",
            str(home),
            "--batch",
            "--pinentry-mode",
            "loopback",
            "--no-symkey-cache",
            "--passphrase-file",
            str(key),
        ]
        payload = root / "source"
        payload.mkdir()
        data = secrets.token_bytes(128 * 1024)
        (payload / "state").write_bytes(data)
        manifest = {"files": {"state": {"sha256": hashlib.sha256(data).hexdigest()}}}
        (payload / "manifest.json").write_text(json.dumps(manifest))
        archive = root / "capture.tar.gpg"
        encrypt(payload, archive, common)
        folder = root / "restore"
        folder.mkdir()
        self.assertEqual(authenticated_manifest(archive, folder, key, home), manifest)
        self.assertEqual(
            authenticated_manifest(archive, folder, key, home, resume=True), manifest
        )
        self.assertEqual((folder / "platform/state").read_bytes(), data)
        self.assertFalse(any(root.rglob("*.tar")))
        (folder / "platform/state").write_text("changed")
        with self.assertRaisesRegex(RuntimeError, "hash mismatch"):
            authenticated_manifest(archive, folder, key, home, resume=True)
        manifest["files"]["state"]["sha256"] = hashlib.sha256(b"changed").hexdigest()
        (folder / "platform/manifest.json").write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, "Local manifest"):
            authenticated_manifest(archive, folder, key, home, resume=True)
        archive.write_bytes(archive.read_bytes()[:-12])
        with self.assertRaises((RuntimeError, tarfile.TarError)):
            authenticated_manifest(archive, folder, key, home, resume=True)

    def test_backup_and_restore_reject_links_and_untracked_files(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        src = root / "private"
        src.mkdir()
        (src / "state").write_bytes(b"ok")
        files = {"state": {"sha256": hashlib.sha256(b"ok").hexdigest()}}
        (src / "extra").touch()
        with self.assertRaisesRegex(RuntimeError, "inventory"):
            verify_payload(src, files)
        (src / "link").symlink_to(src / "state")
        with self.assertRaises(ValueError):
            copy_private(src, root / "out")
        with self.assertRaisesRegex(RuntimeError, "Linked"):
            verify_payload(src, files)
