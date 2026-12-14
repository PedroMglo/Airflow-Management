"""Read the exact audit through the published-main reader, not a filesystem mock."""

import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
from resource_requests import manager_file

from validation.governance import image_audit_binding


class ImageAuditSourceTests(unittest.TestCase):
    def setUp(self):
        self.commit=subprocess.check_output(
            ['git','-C',str(ROOT),'rev-parse','origin/main'],text=True).strip()

    def test_exact_published_report_resolves_the_approved_binding(self):
        image='sha256:e873bf1173b10742ac88dce714282566af49cc740daaad1b3e280661e7447965'
        audit=json.loads(manager_file(self.commit,'policies/runtime-images.json'))['images'][image]
        bound=image_audit_binding(audit,lambda path:manager_file(self.commit,path))
        self.assertEqual(bound,audit['production_image_exception_audit'])
        self.assertEqual(bound['matches'],31)
        self.assertEqual(bound['report_sha256'],
                         '781dafd8ae6dc74713d3c9037eb884dbc37094139892910b61505a62705810ea')

    def test_arbitrary_paths_and_mutable_references_remain_rejected(self):
        for path in ('.local/secrets/connection-credentials.json','scripts/runtime_policy.py',
                     'docs/evidence/OTHER.json','docs/evidence/../CASA-CANDIDATE-READINESS.json'):
            with self.subTest(path=path),self.assertRaisesRegex(ValueError,'Unauthorized'):
                manager_file(self.commit,path)
        with self.assertRaisesRegex(ValueError,'Immutable'):
            manager_file('main','docs/evidence/CASA-CANDIDATE-READINESS.json')
