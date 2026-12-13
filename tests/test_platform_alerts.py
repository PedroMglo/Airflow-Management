import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'infrastructure/airflow'))
import platform_alerts


class AlertBootstrapTests(unittest.TestCase):
    def test_policy_callback_sets_sdk_flag_and_is_idempotent(self):
        notifier=SimpleNamespace(smtp_conn_id='platform_smtp')
        dag=SimpleNamespace(on_failure_callback=None,has_on_failure_callback=False)
        with patch.object(platform_alerts,'failure_notifier',return_value=notifier):
            platform_alerts.apply_failure_notifier(dag,{'id':'example'})
            self.assertTrue(dag.has_on_failure_callback)
            platform_alerts.apply_failure_notifier(dag,{'id':'example'})
            self.assertEqual(dag.on_failure_callback,[notifier])

    def test_only_approved_tls_connection_is_loaded_before_control_startup(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'smtp.json'
            value={'conn_type':'smtp','host':'smtp.gmail.com','port':587,'login':'fixture@example.test',
                'password':'synthetic-fixture','extra':{'disable_ssl':True,'disable_tls':False}}
            path.write_text(json.dumps({'platform_smtp':value}))
            with patch.object(platform_alerts,'SMTP',path),patch.dict(os.environ,{},clear=True):
                self.assertTrue(platform_alerts.configure_smtp())
                expected={**value,'extra':{**value['extra'],'timeout':10,'retry_limit':0}}
                self.assertEqual(json.loads(os.environ['AIRFLOW_CONN_PLATFORM_SMTP']),expected)
                value['extra']['disable_tls']=True
                path.write_text(json.dumps({'platform_smtp':value}))
                with self.assertRaises(ValueError):platform_alerts.configure_smtp()

    def test_missing_credential_does_not_invent_an_authorization(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'smtp.json';path.write_text('{"platform_smtp":{"password":null}}')
            with patch.object(platform_alerts,'SMTP',path),patch.dict(os.environ,{},clear=True):
                self.assertFalse(platform_alerts.configure_smtp())
                self.assertNotIn('AIRFLOW_CONN_PLATFORM_SMTP',os.environ)
