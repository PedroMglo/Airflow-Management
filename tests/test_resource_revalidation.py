"""An unchanged deployment must recover native controls after a host restart."""
import json
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
import gitops_deploy as deploy


class ResourceRevalidationTests(unittest.TestCase):
    def test_retained_worker_rechecks_stale_identity_and_still_rejects_revocation(self):
        for case in ('current','restarted','revoked','dev-pending'):
            with self.subTest(case=case),tempfile.TemporaryDirectory() as temp,ExitStack() as stack:
                root=Path(temp);local=root/'.local';output=local/'deployments/new'
                (output/'previous').mkdir(parents=True)
                (output/'runtime-config').mkdir()
                (local/'generated').mkdir()
                (output/'openlineage.yml').write_text('transport: {}')
                (output/'workloads.json').write_text('{"services":{}}')
                requirement={'kind':'access','id':'artifacts','request_sha256':'approved'}
                project={'id':'alpha','enabled':True,'environment':'development',
                         'commit':'a'*40,'resource_requirements':[requirement]}
                if case=='dev-pending':
                    project['deployment_resource_hashes']=[]
                (output/'previous/receipt.json').write_text(json.dumps({'projects':[project]}))
                state={'project_id':'alpha','environment':'development','status':'VERIFIED',
                       'request_sha256':'approved','worker_boot_id':'old' if case!='current' else 'new',
                       'network_namespace':'ns'}
                current={'resources':{'alpha:access:artifacts':state}}
                verified={'resources':{'alpha:access:artifacts':state|{
                    'worker_boot_id':'new','status':'REJECTED' if case in {'revoked','dev-pending'} else 'VERIFIED'}}}
                stack.enter_context(patch.dict(deploy.os.environ))
                stack.enter_context(patch.object(deploy,'state_root',return_value=local))
                stack.enter_context(patch.object(deploy,'current_states',return_value=current))
                stack.enter_context(patch.object(deploy,'publish_runtime_configuration'))
                reconcile=stack.enter_context(patch.object(deploy,'reconcile',return_value=verified))
                stack.enter_context(patch('reconcile_resources.CATALOG',local/'generated/authorization/resources.json'))
                worker={'Id':'worker','Image':'image','HostConfig':{
                    'NanoCpus':1_000_000_000,'Memory':128*1024**2},'Mounts':[]}
                profile={'max_cpu':1,'max_memory_mb':128}
                stack.enter_context(patch('resource_provisioning.inspect_worker',return_value=(profile,worker)))
                stack.enter_context(patch('resource_provisioning.worker_identity',return_value={
                    'worker_boot_id':'new','network_namespace':'ns'}))
                plan={'index':{'projects':[project]},'snapshots':{'alpha':str(root/'source')}}
                scope={'platform_change':False,'changed_projects':[],'worker_services':[]}
                if case=='revoked':
                    with self.assertRaisesRegex(RuntimeError,'Unverified deployment resource'):
                        deploy.stage_resources(plan,output,output/'release.env',scope,'manager')
                else:
                    deploy.stage_resources(plan,output,output/'release.env',scope,'manager')
                    status='PENDING_RESOURCES' if case=='dev-pending' else 'VERIFIED'
                    self.assertEqual(plan['resource_observations']['alpha']['status'],status)
                if case=='current':reconcile.assert_not_called()
                else:
                    options={'require_network':True} if case=='dev-pending' else {}
                    reconcile.assert_called_once_with('alpha','a'*40,str(root/'source'),effective_project=project,**options)
