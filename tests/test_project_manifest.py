"""Contract checks based only on the generic template, not a business consumer."""
import shutil
import tempfile
import unittest
from pathlib import Path

import yaml

from validation.project import check_project

ROOT=Path(__file__).resolve().parents[1]


class ProjectManifestTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        shutil.copytree(ROOT/'templates/project/airflow',self.root/'airflow')
        self.path=self.root/'airflow/project.yml'

    def test_generic_template_manifest_valid(self):
        result=check_project(self.root)
        self.assertFalse([x for x in result if x['status']=='FAIL'])

    def test_duplicate_yaml_keys_rejected(self):
        with self.path.open('a') as stream:
            stream.write('\nproject_id: different\n')
        result=check_project(self.root)
        self.assertTrue(any(x['requirement']=='CONTRACT-01' and x['status']=='FAIL'
                            and 'unique' in x['reason'] for x in result))

    def test_airflow_is_required_even_with_other_valid_components(self):
        value=yaml.safe_load(self.path.read_text())
        value['components']=['dlt','dbt']
        self.path.write_text(yaml.safe_dump(value))
        result=check_project(self.root)
        self.assertTrue(any(x['requirement']=='CONTRACT-01' and x['status']=='FAIL'
                            for x in result))


if __name__=='__main__':unittest.main()
