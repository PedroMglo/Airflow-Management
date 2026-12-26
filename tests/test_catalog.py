import configparser
import importlib.util
import json
import pathlib
import sys
import tempfile
import unittest

ROOT=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
spec=importlib.util.spec_from_file_location('catalog',ROOT/'scripts/catalog.py')
catalog=importlib.util.module_from_spec(spec);spec.loader.exec_module(catalog)


class CatalogueTests(unittest.TestCase):
    def test_production_ui_uses_browser_origin_and_internal_execution_api(self):
        with tempfile.TemporaryDirectory() as temp:
            output = pathlib.Path(temp) / 'airflow.cfg'
            catalog.render({'projects': []}, output, production=True)
            config = configparser.ConfigParser()
            config.read(output)
            self.assertEqual(config['api']['base_url'], '/')
            self.assertEqual(config['core']['execution_api_server_url'], 'http://api:8080/execution/')

    def test_pinned_release_generates_native_bundle(self):
        data=catalog.load(ROOT/'projects')
        with tempfile.TemporaryDirectory() as temp:
            output=pathlib.Path(temp)/'airflow.cfg';catalog.render(data,output)
            config=configparser.ConfigParser();config.read(output)
            bundles=json.loads(config['dag_processor']['dag_bundle_config_list'])
            self.assertEqual({b['name']:b['kwargs']['tracking_ref'] for b in bundles},
                             {p['id']:p['commit'] for p in data['projects'] if p['enabled']})
            self.assertTrue(all(b['classpath']=='airflow.providers.git.bundles.git.GitDagBundle' for b in bundles))

    def test_eight_fields_only_and_disabled_bundle_omitted(self):
        value=json.loads((ROOT/'projects/dev/conformance-files.json').read_text())
        self.assertEqual(len(value),8)
        for field,invalid in [('commit_sha','airflow'),('bundle_path','airflow/dags'),('repository','https://user:token@github.com/x/y'),('enabled','yes')]:
            with tempfile.TemporaryDirectory() as temp:
                root=pathlib.Path(temp);changed=value|{field:invalid}
                (root/(value['project_id']+'.json')).write_text(json.dumps(changed))
                with self.assertRaises(ValueError):catalog.load(root)
        with tempfile.TemporaryDirectory() as temp:
            root=pathlib.Path(temp)
            (root/(value['project_id']+'.json')).write_text(json.dumps(value|{'schedules':[]}))
            with self.assertRaises(ValueError):catalog.load(root)
            (root/(value['project_id']+'.json')).write_text(json.dumps(value|{'enabled':False}))
            data=catalog.load(root);catalog.render(data,root/'airflow.cfg')
            self.assertNotIn('GitDagBundle',(root/'airflow.cfg').read_text())
