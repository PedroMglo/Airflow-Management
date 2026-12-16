import unittest
from unittest.mock import patch

from infrastructure.postgres import provision_project


class ProjectProvisioningTests(unittest.TestCase):
    def test_multi_database_hba_scopes_each_role_to_its_database(self):
        entries = {
            'personal': {'schema': 'consumer_personal_dev', 'login': 'consumer_personal_role_dev'},
            'home': {'schema': 'consumer_home_dev', 'login': 'consumer_home_role_dev'},
        }
        databases = provision_project.project_databases(entries, 'dev')
        self.assertEqual(provision_project.hba_rules(databases).splitlines(), [
            'hostssl consumer_home_dev consumer_home_role_dev all scram-sha-256 clientcert=verify-full',
            'hostssl consumer_personal_dev consumer_personal_role_dev all scram-sha-256 clientcert=verify-full',
            'local all consumer_home_role_dev,consumer_personal_role_dev reject',
            'host all consumer_home_role_dev,consumer_personal_role_dev all reject',
        ])
        entries['personal']['login'] = entries['home']['login']
        with self.assertRaisesRegex(ValueError, 'only connect to one'):
            provision_project.project_databases(entries, 'dev')

    def test_multi_database_bootstrap_leaves_layer_grants_to_the_project(self):
        with patch.object(provision_project, 'sql', return_value='') as sql:
            provision_project.prepare_database('pg', 'consumer_home_dev', ['consumer_home_role_dev'], {}, tabular=False)
        statements = [call.args[1] for call in sql.call_args_list]
        self.assertIn('CREATE DATABASE consumer_home_dev ALLOW_CONNECTIONS false;', statements)
        self.assertIn('GRANT CONNECT ON DATABASE consumer_home_dev TO consumer_home_role_dev', statements[2])
        self.assertIn('ALTER DATABASE consumer_home_dev ALLOW_CONNECTIONS true', statements[2])
        self.assertNotIn('TEMPORARY', '\n'.join(statements))
        self.assertNotIn('CREATE SCHEMA', '\n'.join(statements))

    def test_legacy_tabular_base_keeps_its_layer_grants(self):
        entries = {'raw': {'login': 'consumer_raw_dev', 'conn_id': 'consumer_raw'}}
        with patch.object(provision_project, 'sql', return_value='') as sql:
            provision_project.prepare_database('pg', 'consumer_dev', ['consumer_raw_dev'], entries, tabular=True)
        statements = '\n'.join(call.args[1] for call in sql.call_args_list)
        self.assertIn('GRANT CONNECT,TEMPORARY ON DATABASE consumer_dev TO consumer_raw_dev', statements)
        self.assertIn('GRANT USAGE,CREATE ON SCHEMA raw,raw_staging TO consumer_raw_dev', statements)


if __name__ == '__main__':
    unittest.main()
