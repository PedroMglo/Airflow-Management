import copy
import importlib.util
import pathlib
import tempfile
import unittest
import json

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('catalog', ROOT/'scripts/catalog.py')
catalog = importlib.util.module_from_spec(spec)
spec.loader.exec_module(catalog)

class CatalogueTests(unittest.TestCase):
    def test_pinned_release(self):
        data = catalog.load(ROOT/'catalog/projects.json')
        with tempfile.TemporaryDirectory() as d:
            output = pathlib.Path(d)/'airflow.cfg'
            catalog.render(data, output)
            self.assertIn('GitDagBundle', output.read_text())
            self.assertIn(data['projects'][0]['commit'], output.read_text())
    def test_reject_mutable_ref_and_partial_bundle(self):
        data = json.loads((ROOT/'catalog/projects.json').read_text())
        for field, value in [('commit','airflow'), ('subdir','airflow/dags'), ('repository','https://user:token@github.com/x/y')]:
            changed = copy.deepcopy(data)
            changed['projects'][0][field] = value
            with tempfile.TemporaryDirectory() as d:
                path = pathlib.Path(d)/'catalog.json'
                path.write_text(json.dumps(changed))
                with self.assertRaises(AssertionError): catalog.load(path)

if __name__ == '__main__': unittest.main()
