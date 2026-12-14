"""Pure parsing metadata uses native Airflow JSON and cannot expose host secrets."""
import json
import sys
import unittest
from pathlib import Path

sys.path[:0]=[str(Path(__file__).resolve().parents[1]/'scripts')]
from workload import public_connections


class PublicConnectionMetadataTests(unittest.TestCase):
    def project(self):
        return {'id':'alpha','enabled':True,'resource_envelopes':[{'kind':'connection','id':'alpha_dbt','request':{'connection':{'conn_id':'alpha_dbt','conn_type':'postgres','host':'postgres','schema':'${GH_TOKEN}','port':5432,'login':'alpha','password':None,'description':'not exported','extra':{'sslmode':'verify-full'}}}}]}

    def test_native_format_no_credentials_and_compose_injection_escaped(self):
        p=self.project()
        plain=public_connections([p])['AIRFLOW_CONN_ALPHA_DBT']
        value=json.loads(plain)
        self.assertNotIn('password',value);self.assertNotIn('description',value);self.assertNotIn('conn_id',value)
        self.assertEqual(value['schema'],'${GH_TOKEN}')
        self.assertIn('$${GH_TOKEN}',public_connections([p],compose=True)['AIRFLOW_CONN_ALPHA_DBT'])
        p['enabled']=False;self.assertEqual(public_connections([p]),{})

    def test_resolved_metadata_only_and_size_limit(self):
        p=self.project();item=p['resource_envelopes'][0]
        item['bindings']={'connection':item['request']['connection']|{'schema':'alpha_dev'}}
        self.assertEqual(json.loads(public_connections([p])['AIRFLOW_CONN_ALPHA_DBT'])['schema'],'alpha_dev')
        item['bindings']['connection']['schema']='x'*140000
        with self.assertRaisesRegex(ValueError,'128KiB'):public_connections([p])


if __name__=='__main__':unittest.main()
