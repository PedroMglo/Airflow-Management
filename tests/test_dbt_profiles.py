"""Profiles use each project's native names and approved environment metadata."""
import copy
import sys
import unittest
from pathlib import Path

sys.path[:0]=[str(Path(__file__).resolve().parents[1]/'scripts')]
from dbt_profiles import DbtPostgresMetadataNotProvisioned, profile


class DbtProfilesTests(unittest.TestCase):
    def setUp(self):
        self.connection={'conn_id':'alpha_sql','conn_type':'postgres','host':'postgres','port':5432,'schema':None,'login':None,'password':None,'extra':{'sslmode':'verify-full'}}
        self.project={'id':'alpha','environment':'production','dbt_connection_id':'alpha_sql','dbt_schema':'staging','resource_envelopes':[
            {'kind':'connection','id':'alpha_sql','request':{'connection':self.connection,'request':{'project_id':'alpha'},'credentials':{'secret_ref':'alpha_sql'}}}]}
        self.policy={'credential_refs':{'alpha_sql':{'project_id':'alpha','conn_id':'alpha_sql','schema':'alpha_prd','login':'alpha_prd_dbt'}}}

    def test_literal_profile_portable_sha_and_secret_free_native_output(self):
        output=profile(self.project,'name: alpha\nprofile: native_alpha\n',self.policy)
        target=output['native_alpha']['outputs']['production']
        self.assertEqual(target['dbname'],'alpha_prd')
        self.assertEqual(target['schema'],'staging')
        self.assertEqual(target['user'],'alpha_prd_dbt')
        self.assertEqual(target['password'],"{{ env_var('DBT_ENV_SECRET_PASSWORD') }}")
        self.assertEqual(target['sslmode'],'verify-full')

    def test_missing_unauthorized_or_unsafe_bindings_rejected(self):
        for change in ({'dbt_schema':'public; select 1'},{'dbt_connection_id':'beta_sql'},{'dbt_password_env':'x; printenv'}):
            with self.subTest(change=change),self.assertRaises(ValueError):
                profile(self.project|change,'profile: native_alpha',self.policy)
        policy=copy.deepcopy(self.policy);policy['credential_refs']['alpha_sql']['project_id']='beta'
        with self.assertRaises(DbtPostgresMetadataNotProvisioned):
            profile(self.project, 'profile: native_alpha', policy)
        with self.assertRaises(ValueError):profile(self.project,'profile: "{{ env_var(\'PROFILE\') }}"',self.policy)


if __name__=='__main__':unittest.main()
