"""Generic resource fixes use fictitious registrations, never consumer secrets."""
import copy
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
import test_workload as fixtures
from resource_provisioning import provision_access, public_https_endpoints

from scripts.workload import overlay


class ResourceDeliveryTests(unittest.TestCase):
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
