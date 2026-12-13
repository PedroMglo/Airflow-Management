import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'infrastructure/airflow'))
import platform_alerts


class AlertBootstrapTests(unittest.TestCase):
    def test_only_approved_tls_connection_is_loaded_before_control_startup(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'smtp.json'
            value={'conn_type':'smtp','host':'smtp.gmail.com','port':587,'login':'fixture@example.test',
                'password':'synthetic-fixture','extra':{'disable_ssl':True,'disable_tls':False}}
            path.write_text(json.dumps({'platform_smtp':value}))
            with patch.object(platform_alerts,'SMTP',path),patch.dict(os.environ,{},clear=True):
                self.assertTrue(platform_alerts.configure_smtp())
                self.assertEqual(json.loads(os.environ['AIRFLOW_CONN_PLATFORM_SMTP']),value)
                value['extra']['disable_tls']=True
                path.write_text(json.dumps({'platform_smtp':value}))
                with self.assertRaises(ValueError):platform_alerts.configure_smtp()

    def test_missing_credential_does_not_invent_an_authorization(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'smtp.json';path.write_text('{"platform_smtp":{"password":null}}')
            with patch.object(platform_alerts,'SMTP',path),patch.dict(os.environ,{},clear=True):
                self.assertFalse(platform_alerts.configure_smtp())
                self.assertNotIn('AIRFLOW_CONN_PLATFORM_SMTP',os.environ)
