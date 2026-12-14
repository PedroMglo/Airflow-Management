"""CI admission never authorizes a resource or runs arbitrary PR code."""
import copy
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path[:0]=[str(Path(__file__).resolve().parents[1]/'scripts')]
from authorization_ci import eligible


class AuthorizationCITests(unittest.TestCase):
    @patch('validation.approval.validate_record',return_value=[])
    def test_only_own_bot_data_only_pr_is_eligible(self,validate):
        repo='owner/manager'
        value={'project_id':'example','kind':'connection','id':'example_postgres',
               'request_sha256':'a'*64,'decision':'approve'}
        marker='<!-- resource-authorization '+':'.join(value.values())+' -->'
        pr={'state':'open','user':{'login':'github-actions[bot]'},'body':marker,
            'base':{'ref':'main','repo':{'full_name':repo}},
            'head':{'ref':'resource-authorization/example/connection/approve/hash','repo':{'full_name':repo}}}
        files=[{'filename':'policies/approvals/example/connection/example_postgres/'+'a'*64+'.json','status':'added'}]
        self.assertTrue(eligible(pr,files,value,repo))
        for mutate in [lambda p:p['user'].update(login='attacker'),
                       lambda p:p['head']['repo'].update(full_name='attacker/manager'),
                       lambda p:p['base'].update(ref='development'),
                       lambda p:p['head'].update(ref='feature/code'),
                       lambda p:p.update(body='forged'),lambda p:p.update(state='closed')]:
            changed=copy.deepcopy(pr);mutate(changed)
            self.assertFalse(eligible(changed,files,value,repo))
        self.assertFalse(eligible(pr,files*2,value,repo))
        self.assertFalse(eligible(pr,[files[0]|{'status':'removed'}],value,repo))
        validate.return_value=['invalid administrative record']
        self.assertFalse(eligible(pr,files,value,repo))


if __name__=='__main__':unittest.main()
