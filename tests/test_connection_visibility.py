import sys
import unittest
from pathlib import Path
from urllib.error import HTTPError

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from connection_visibility import payload, reconcile_visibility


class VisibilityTests(unittest.TestCase):
    def fixture(self):
        item={'project_id':'example','request_sha256':'a'*64,'request':{'connection':{
            'conn_id':'example_pg','conn_type':'postgres','description':'Approved synthetic fixture',
            'host':'postgres','port':5432,'schema':'fixture','login':'fixture','password':None,'extra':{'sslmode':'verify-full'}},
            'credentials':{'secret_ref':'not-copied'}}}
        return item,{'status':'VERIFIED','approval':{'decision':'approve'},'issue':1}

    def test_only_public_contract_fields_are_written(self):
        item,state=self.fixture();calls=[]
        def api(path,value=None,method='GET'):
            if method=='GET':raise HTTPError(path,404,'missing',{},None)
            calls.append((path,value,method));return value
        self.assertEqual(reconcile_visibility(item,state,api)['status'],'CREATED')
        self.assertIsNone(calls[0][1]['password'])
        self.assertNotIn('secret_ref',calls[0][1])
        self.assertNotIn('credentials',calls[0][1])

    def test_idempotent_and_manual_drift_is_restored_without_password(self):
        item,state=self.fixture();wanted=payload(item,state);calls=[]
        def unchanged(path,value=None,method='GET'):
            self.assertEqual(method,'GET');return wanted
        self.assertEqual(reconcile_visibility(item,state,unchanged)['status'],'UNCHANGED')
        def drift(path,value=None,method='GET'):
            if method=='GET':return wanted|{'password':'***','host':'changed.invalid'}
            calls.append(value);return value
        self.assertEqual(reconcile_visibility(item,state,drift)['status'],'UPDATED')
        self.assertEqual(calls[0]['host'],'postgres');self.assertIsNone(calls[0]['password'])

    def test_unapproved_or_unmanaged_resources_are_not_written(self):
        item,state=self.fixture()
        self.assertEqual(reconcile_visibility(item,{'status':'PENDING_APPROVAL'},lambda *_:self.fail('No API access'))['status'],'NOT_AUTHORIZED')
        with self.assertRaisesRegex(RuntimeError,'unmanaged'):
            reconcile_visibility(item,state,lambda *_:{'description':'Existing owner-managed connection'})
