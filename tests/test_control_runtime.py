"""Control-plane promotion must respect Git authority and production audit gates."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from runtime_policy import control_runtime


class ControlRuntimeTests(unittest.TestCase):
    def test_explicit_upgrade_and_legacy_receipt_fallback(self):
        audits={key:{'locks':{'/tmp/airflow.lock':key+'-lock'}} for key in ['old','new']}
        self.assertEqual(control_runtime({'control_plane_runtime_image':'new'},{'runtime_image':'old'},audits),('new','new-lock'))
        self.assertEqual(control_runtime({}, {'runtime_image':'old'},audits),('old','old-lock'))
        with self.assertRaises(ValueError):
            control_runtime({'control_plane_runtime_image':'unknown'},{'runtime_image':'old'},audits)
        with self.assertRaises(ValueError):control_runtime({}, {},audits)

    def test_production_cannot_reuse_an_unapproved_or_vulnerable_control_image(self):
        base={'locks':{'/tmp/airflow.lock':'core'}}
        for fields in [{},{'production_allowed':False,'audit_findings':[]},
                       {'production_allowed':True},
                       {'production_allowed':True,'audit_findings':[{'name':'orjson'}]}]:
            with self.subTest(fields=fields),self.assertRaises(ValueError):
                control_runtime({'control_plane_runtime_image':'image'},{},{'image':base|fields},production=True)
        self.assertEqual(control_runtime({'control_plane_runtime_image':'image'},{},{
            'image':base|{'production_allowed':True,'audit_findings':[]}},production=True),('image','core'))
