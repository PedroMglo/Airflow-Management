"""A resumed isolated restore must authenticate its own immutable payload."""
import hashlib
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parent))
from restore_platform_backup import verify_payload, verify_resume_archive


class RecoveryIntegrityTests(unittest.TestCase):
    def test_resume_rejects_another_archive(self):
        with tempfile.TemporaryDirectory() as folder:
            archive=Path(folder)/'archive.gpg';archive.write_bytes(b'different archive')
            with self.assertRaisesRegex(ValueError,'differs'):
                verify_resume_archive({'archive_sha256':hashlib.sha256(b'original archive').hexdigest()},archive)

    def test_modified_recovered_payload_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            source=Path(folder);(source/'state.json').write_bytes(b'modified checkpoint')
            with self.assertRaisesRegex(RuntimeError,'hash mismatch'):
                verify_payload(source,{'state.json':{'sha256':hashlib.sha256(b'original checkpoint').hexdigest()}})
