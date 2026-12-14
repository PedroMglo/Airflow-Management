"""Generic resource fixes use fictitious registrations, never consumer secrets."""
import copy
import json
import shlex
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
import test_workload as fixtures
from resource_connection import credential_inputs_ready
from resource_provisioning import provision_access, public_https_endpoints

from scripts.workload import overlay


class ResourceDeliveryTests(unittest.TestCase):
    def test_prepare_retains_operational_version_until_credential_inputs_exist(self):
        import gitops_deploy as deploy
        for ready in [False,True]:
            with self.subTest(ready=ready),tempfile.TemporaryDirectory() as temp,ExitStack() as stack:
                root=Path(temp);local=root/'.local'
                (root/'policies').mkdir();(local/'deployments').mkdir(parents=True)
                (root/'policies/legacy-approvals.json').write_text('{"approvals":{}}')
                (root/'policies/runtime-images.json').write_text(json.dumps({'images':{'base':{'locks':{'/tmp/airflow.lock':'core'}}}}))
                old={'id':'alpha','repository_slug':'team/alpha','branch':'air-dev','commit':'a'*40,
                    'subdir':'airflow','environment':'development','enabled':True}
                declaration={'kind':'connection','id':'alpha_raw','request_sha256':'approved',
                    'commit':'b'*40,'path':'airflow/contracts/connections/alpha_raw.yml'}
                new=old|{'commit':'b'*40,'components':['airflow'],'resource_envelopes':[declaration]}
                (local/'deployments/current.json').write_text(json.dumps({'status':'PASS','projects':[old]}))
                config={'control_plane_runtime_image':'base','project_profiles':{'alpha':'group'},
                    'execution_profiles':{'group':{'service':'worker'}}}
                for name,value in [('ROOT',root),('state_root',lambda local=local,**k:local),('authority',lambda config=config:config),
                    ('load_manifests',lambda:[{'project_id':'alpha','enabled':True}]),('project_binding',lambda m,new=new:new),
                    ('prepare_source',lambda p,root=root:root/'snapshot'),('check_repository',lambda *a:None),
                    ('check_project',lambda *a,**k:[]),('source',lambda *a:'airflow\0'),
                    ('fetch_request',lambda *a:{}),('envelope',lambda *a,declaration=declaration:declaration),
                    ('approved_decision',lambda *a:{'decision':'approve'}),('checked_runtime',lambda *a:'base'),
                    ('inputs_digest',lambda *a:'fingerprint'),
                    ('write_artifacts',lambda projects,*a:{'projects':projects})]:
                    stack.enter_context(patch.object(deploy,name,value))
                stack.enter_context(patch('deployment_requests.verify_promotion',return_value=None))
                stack.enter_context(patch('resource_connection.credential_inputs_ready',return_value=ready))
                stack.enter_context(patch.object(deploy,'generate',side_effect=lambda *a,old=old,new=new,**k:{'projects':[
                    old if k['manifests'][0].get('commit_sha')=='a'*40 else new]}))
                plan=deploy.prepare(root/'output')
                self.assertEqual(plan['index']['projects'][0]['commit'],('b' if ready else 'a')*40)
                if ready:self.assertEqual(plan['deferred_projects'],{})
                else:
                    pending=plan['deferred_projects']['alpha']
                    self.assertEqual(pending['status'],'PENDING_CREDENTIALS')
                    self.assertEqual(pending['resources'],['credentials:alpha_raw'])

    def test_missing_credential_or_certificate_defers_before_worker_staging(self):
        with tempfile.TemporaryDirectory() as temp,patch('resource_connection.state_root',return_value=Path(temp)):
            folder=Path(temp)/'secrets';folder.mkdir()
            store=folder/'connection-credentials.json'
            item={'request':{'credentials':{'secret_ref':'alpha_raw'},'connection':{'login':'alpha_raw','extra':{
                'sslcert':'/run/project-secrets/client.crt','sslkey':'/run/project-secrets/client.key',
                'sslrootcert':'/run/project-secrets/ca.crt'}}}}
            self.assertFalse(credential_inputs_ready(item))
            for value in [{},{'alpha_raw':{'password':None}},{'alpha_raw':{'password':'synthetic-test-value'}}]:
                store.write_text(json.dumps(value))
                self.assertFalse(credential_inputs_ready(item))
            for name in ['alpha_raw.crt','alpha_raw.key','ca.crt']:(folder/name).write_text('synthetic-test-file')
            self.assertTrue(credential_inputs_ready(item))
            # URI definitions remain native-backend input, never a custom parser.
            store.write_text(json.dumps({'alpha_raw':'postgres://fixture'}))
            self.assertTrue(credential_inputs_ready(item))
            (folder/'alpha_raw.key').unlink();(folder/'alpha_raw.key').symlink_to(folder/'ca.crt')
            self.assertFalse(credential_inputs_ready(item))
            store.write_text('{')
            self.assertFalse(credential_inputs_ready(item))

    def test_https_requires_exact_registration_and_public_unicast_results(self):
        registration={'dns_name':'example.org','ports':[443]}
        with patch('resource_provisioning.socket.getaddrinfo') as dns:
            dns.return_value=[(2,1,6,'',('93.184.216.34',443))]
            self.assertEqual(public_https_endpoints('example.org',443,registration),{('93.184.216.34',443)})
            for host,port,policy in [('other.org',443,registration),('example.org',80,registration),('example.org',443,{})]:
                with self.subTest(host=host,port=port),self.assertRaises(ValueError):
                    public_https_endpoints(host,port,policy)
            for ip in ['127.0.0.1','10.0.0.1','169.254.169.254','100.64.0.1','224.0.0.1','0.0.0.0']:
                dns.return_value=[(2,1,6,'',(ip,443))]
                with self.subTest(ip=ip),self.assertRaises(ValueError):
                    public_https_endpoints('example.org',443,registration)
            dns.return_value=[]
            with self.assertRaises(ValueError):public_https_endpoints('example.org',443,registration)

    def test_explicit_private_nested_volume_preserves_existing_parent(self):
        fixture=fixtures.WorkloadTests();fixture.setUp()
        p=fixture.alpha;policy=fixture.policy
        v={'type':'volume','volume':'airflow-management_alpha-auth','mount_path':'/opt/airflow/project-state/alpha/auth','mode':'rw'}
        policy['volumes']['alpha'][v['volume']]={'mount_path':v['mount_path'],'mode':'rw','directory_mode':'0700'}
        p['resource_envelopes'].append({'project_id':'alpha','environment':'development','kind':'access','request':{'access':v}})
        model=overlay([p],policy)
        mounts=model['services']['worker']['volumes']
        self.assertIn(v['mount_path'],{m['target'] for m in mounts})
        command=model['services']['volume-init']['command'][0]
        self.assertIn('chmod 0700 '+v['mount_path'],command)
        self.assertNotIn(v['mount_path']+'/development',command)
        for path in ['/opt/airflow/project-state/beta/auth','/opt/airflow/project-state/alpha/../beta','/run/airflow-secrets','/opt/airflow/project-state/alpha/auth;id']:
            changed=copy.deepcopy(p);changed['resource_envelopes'][-1]['request']['access']['mount_path']=path
            with self.subTest(path=path),self.assertRaises(ValueError):overlay([changed],policy)
        changed=copy.deepcopy(p);changed['resource_envelopes'].append(changed['resource_envelopes'][-1])
        with self.assertRaises(ValueError):overlay([changed],policy)

    def test_private_volume_requires_effective_owner_and_mode(self):
        value={'type':'volume','volume':'airflow-management_alpha-auth','mount_path':'/opt/airflow/project-state/alpha/auth','mode':'rw'}
        item={'project_id':'alpha','request':{'access':value}}
        worker={'Id':'b'*64,'Mounts':[{'Name':value['volume'],'Destination':value['mount_path'],'RW':True}], 'Config':{'Hostname':'fixture'}}
        policy={'volumes':{'alpha':{value['volume']:{'mount_path':value['mount_path'],'mode':'rw','directory_mode':'0700'}}}}
        with patch('resource_provisioning.inspect_worker',return_value=({'scope':'project'},worker)),patch('resource_provisioning.authority',return_value=policy),patch('resource_provisioning.docker') as docker:
            for observed,expected in [([1000,0o700],'VERIFIED'),([0,0o700],'DRIFT'),([1000,0o777],'DRIFT')]:
                docker.return_value=json.dumps(observed)
                with self.subTest(observed=observed):self.assertEqual(provision_access(item)[0],expected)

    def test_grouped_initializer_keeps_private_mode_after_shared_defaults(self):
        fixture=fixtures.WorkloadTests();fixture.setUp()
        projects=[fixture.alpha,fixture.beta];policy=fixture.policy
        target='/opt/airflow/project-state/alpha/auth'
        volume='airflow-management_alpha-auth'
        policy['volumes']['alpha'][volume]={'mount_path':target,'mode':'rw','directory_mode':'0700'}
        policy['volumes']['alpha']['unused']={'mount_path':target+'/unused','mode':'rw','directory_mode':'0700'}
        fixture.alpha['resource_envelopes'].append({'project_id':'alpha','environment':'development',
            'kind':'access','request':{'access':{'type':'volume','volume':volume,'mount_path':target,'mode':'rw'}}})
        policy['project_profiles']={p['id']:p['id'] for p in projects}
        policy['execution_profiles']={p['id']:{'service':'worker-'+p['id'],'queue':p['id'],
            'scope':'project','trusted_projects':[p['id']],'max_memory_mb':512,'max_cpu':1,
            'max_concurrent_tasks':1} for p in projects}
        initializer=overlay(projects,policy)['services']['volume-init']
        command=initializer['command'][0]
        with tempfile.TemporaryDirectory() as name:
            root=Path(name)
            for path in ['/data','/logs','/bundles','/lineage-events',
                         *[m['target'] for m in initializer['volumes']]]:
                (root/path.lstrip('/')).mkdir(parents=True,exist_ok=True)
            # Exercise the generated mkdir/chmod sequence on a disposable tree.
            # Ownership is independently verified by the effective-volume check.
            for step in command.split(' && '):
                program,*args=shlex.split(step)
                self.assertIn(program,{'mkdir','chown','chmod'})
                if program=='chown':continue
                subprocess.run([program,*[str(root/a.lstrip('/')) if a.startswith('/') else a
                    for a in args]],check=True)
            self.assertEqual(stat.S_IMODE((root/target.lstrip('/')).stat().st_mode),0o700)
            self.assertEqual(stat.S_IMODE((root/'opt/airflow/project-state/alpha').stat().st_mode),0o770)
            self.assertEqual(stat.S_IMODE((root/'bundles-worker-beta').stat().st_mode),0o770)
            self.assertFalse((root/(target+'/unused').lstrip('/')).exists())
        fixture.alpha['enabled']=False
        self.assertNotIn(target,overlay(projects,policy)['services']['volume-init']['command'][0])
