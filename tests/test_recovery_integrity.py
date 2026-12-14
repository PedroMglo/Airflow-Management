"""A resumed isolated restore must authenticate its own immutable payload."""
import hashlib
import io
import json
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parent))
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from platform_release import validate_archive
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

    def test_digest_only_oci_archive_verifies_native_content(self):
        blobs = {}

        def add(value, kind):
            data = value if isinstance(value, bytes) else json.dumps(value).encode()
            digest = hashlib.sha256(data).hexdigest()
            name = 'blobs/sha256/' + digest
            blobs[name] = data
            return {'mediaType': 'application/vnd.oci.image.' + kind,
                    'digest': 'sha256:' + digest, 'size': len(data)}, name

        config, config_name = add({'architecture': 'amd64', 'os': 'linux'}, 'config.v1+json')
        layer, layer_name = add(b'layer', 'layer.v1.tar')
        manifest, _ = add({'schemaVersion': 2, 'config': config, 'layers': [layer]}, 'manifest.v1+json')
        other = manifest | {'digest': 'sha256:' + '0' * 64, 'platform': {'os': 'linux', 'architecture': 'arm64'}}
        index, _ = add({'schemaVersion': 2, 'manifests': [manifest, other]}, 'index.v1+json')
        reference = index | {'annotations': {'containerd.io/distribution.source.docker.io': 'library/example'}}

        def write(path, descriptor, contents):
            files = contents | {
                'manifest.json': json.dumps([{'Config': config_name, 'Layers': [layer_name], 'RepoTags': None}]).encode(),
                'index.json': json.dumps({'schemaVersion': 2, 'manifests': [descriptor]}).encode(),
                'oci-layout': b'{"imageLayoutVersion":"1.0.0"}',
            }
            with tarfile.open(path, 'w') as archive:
                for name, data in files.items():
                    member = tarfile.TarInfo(name)
                    member.size = len(data)
                    archive.addfile(member, io.BytesIO(data))

        with tempfile.TemporaryDirectory() as folder:
            archive = Path(folder) / 'images.tar'
            write(archive, reference, blobs)
            validate_archive(archive, {index['digest']}, platform='linux/amd64')
            with self.assertRaisesRegex(ValueError, 'Native OCI manifest missing'):
                validate_archive(archive, {index['digest']}, platform='linux/arm64')
            with self.assertRaisesRegex(ValueError, 'Image inventory differs'):
                validate_archive(archive, {other['digest']}, platform='linux/amd64')
            write(archive, reference, blobs | {layer_name: b'alter'})
            with self.assertRaisesRegex(ValueError, 'OCI blob digest mismatch'):
                validate_archive(archive, {index['digest']}, platform='linux/amd64')
            write(archive, reference | {'annotations': {'org.opencontainers.image.ref.name': 'example:latest'}}, blobs)
            with self.assertRaisesRegex(ValueError, 'Named OCI images are not portable'):
                validate_archive(archive, {index['digest']}, platform='linux/amd64')
