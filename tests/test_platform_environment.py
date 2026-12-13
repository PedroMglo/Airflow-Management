import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from platform_environment import ROOT, environment, state_root


class EnvironmentTests(unittest.TestCase):
    def test_existing_dev_identity_and_state_are_preserved(self):
        with patch.dict(os.environ,{},clear=True):
            self.assertEqual(state_root(),ROOT/'.local')
            self.assertEqual(environment()['compose_project'],'airflow-management')

    def test_production_has_distinct_api_and_private_state(self):
        self.assertNotEqual(environment('dev')['api_url'],environment('prd')['api_url'])
        self.assertEqual(state_root('prd'),ROOT/'.local/environments/prd')
        self.assertNotEqual(state_root('dev'),state_root('prd'))
        self.assertNotEqual(environment('dev')['compose_project'],environment('prd')['compose_project'])

    def test_dev_resources_are_lower_without_a_separate_runtime_definition(self):
        dev,prd=environment('dev'),environment('prd')
        for field in ['worker_cpu','worker_memory_mb','worker_concurrency']:
            self.assertLess(dev[field],prd[field])
        self.assertNotIn('image',dev);self.assertNotIn('image',prd)
        self.assertNotIn('executor',dev);self.assertNotIn('executor',prd)

    def test_invalid_environment_cannot_fall_back_to_development(self):
        for value in ['production','../../secrets','unknown']:
            with self.assertRaises(ValueError):environment(value)
        with patch.dict(os.environ,{'AIRFLOW_MANAGEMENT_ENVIRONMENT':'unknown'}),self.assertRaises(ValueError):
            state_root()
