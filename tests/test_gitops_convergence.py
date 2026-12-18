"""Native hierarchy migration, independent action dimensions and safe recovery."""
import copy
import json
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
import administrative_recovery as recovery
import authorization_ci as ci
import operations_hierarchy as hierarchy
import organize_issues as organization
import platform_observability as monitor
import reconcile_workflow as workflow
from reconcile_resources import link_deployment_resources
from resource_requests import read_retry_delay


class NativeHierarchy:
    def __init__(self):
        self.issues={};self.children={};self.mutations=[];self.reads=[];self.next=100000

    def add(self,n,state='open',parent=None):
        value={'number':n,'id':n+1000000,'node_id':'I_'+str(n),'body':'request '+str(n),
               'state':state,'labels':[],'milestone':{'number':7},'user':{'login':'github-actions[bot]'}}
        self.issues[n]=value
        if parent:self.children.setdefault(parent,[]).append(n)
        return value

    def api(self,method,path,payload=None):
        raw=path.split('?')[0];parts=raw.split('/');suffix=parts[-1]
        if method=='POST' and suffix=='issues':
            self.next+=1;value=self.add(self.next);value.update(payload)
            value['labels']=[{'name':v} for v in payload['labels']]
            self.mutations.append((method,path,payload));return copy.deepcopy(value)
        n=int(parts[4])
        if method=='GET':
            self.reads.append(path)
            if suffix=='sub_issues':
                from urllib.parse import parse_qs
                page=int(parse_qs(path.partition('?')[2]).get('page',['1'])[0])
                return [copy.deepcopy(self.issues[k]) for k in self.children.get(n,[])][(page-1)*100:page*100]
            if suffix=='parent':
                parents=[p for p,values in self.children.items() if n in values]
                if not parents:raise HTTPError(path,404,'Not found',{},None)
                return copy.deepcopy(self.issues[parents[0]])
            return copy.deepcopy(self.issues[n])
        self.mutations.append((method,path,payload))
        if method=='POST' and suffix=='sub_issues':
            self.assert_capacity(n)
            child=next(k for k,v in self.issues.items() if v['id']==payload['sub_issue_id'])
            for values in self.children.values():
                if child in values:values.remove(child)
            self.children.setdefault(n,[]).append(child)
            return copy.deepcopy(self.issues[child])
        if method=='PATCH':self.issues[n].update(payload);return copy.deepcopy(self.issues[n])
        raise AssertionError((method,path,payload))

    def assert_capacity(self,n):
        if len(self.children.get(n,[]))>=100:raise HTTPError('capacity',422,'Full',{},None)


class HierarchyTests(unittest.TestCase):
    def test_scoped_noop_reuses_children_without_reading_other_environment(self):
        native=NativeHierarchy();native.add(225);native.add(226,parent=225)
        native.add(227,parent=226);native.add(1,parent=227);native.add(228,parent=225)
        descriptors={225:('pdkp',),226:('pdkp','development'),227:('pdkp','development',0,0),
                     228:('pdkp','production')}
        classified={}
        for n,key in descriptors.items():
            value=hierarchy.descriptor(key)
            native.issues[n]['body']=hierarchy.MARKER+json.dumps(value)+' -->'
            classified[n]={'lane':'operations','parent':True,'category':'consumer',**value}
        classified[1]={'lane':'operations','project_id':'pdkp','environment':'development','parent':False}
        hierarchy.reconcile_scope('pdkp','development',copy.deepcopy(native.issues),classified,
                                  {'repository':'owner/manager'},[],api=native.api)
        self.assertEqual(native.mutations,[])
        self.assertEqual({v.split('?')[0] for v in native.reads},{f'repos/owner/manager/issues/{n}/sub_issues' for n in (225,226,227)})
        self.assertEqual(len(native.reads),3)
        native.issues[1]['state']='closed'
        hierarchy.reconcile_scope('pdkp','development',copy.deepcopy(native.issues),classified,
                                  {'repository':'owner/manager'},[],api=native.api)
        self.assertEqual([native.issues[n]['state'] for n in (226,227)],['closed','closed'])
        self.assertEqual(native.issues[225]['state'],'open')  # PRD remains open.
        self.assertEqual(native.issues[228]['state'],'open')

    def test_saturated_root_migrates_all_environments_and_second_run_is_read_only(self):
        native=NativeHierarchy();root=native.add(225)
        root['body']=hierarchy.MARKER+json.dumps({'project_id':'pdkp'})+' -->'
        classified={225:{'lane':'operations','project_id':'pdkp','parent':True,'category':'consumer'}}
        for n in range(1,202):
            env='development' if n%2 else 'production'
            native.add(n,'closed' if n<100 else 'open',225 if n<=100 else None)
            classified[n]={'lane':'operations','project_id':'pdkp','environment':env,'parent':False,'category':'connections'}
        issues=copy.deepcopy(native.issues);before=copy.deepcopy(native.issues);changes=[]
        config={'repository':'owner/manager'}
        for env in ('development','production'):
            hierarchy.reconcile_scope('pdkp',env,issues,classified,config,changes,api=native.api)
        self.assertEqual(len(native.children[225]),2)
        self.assertLessEqual(max(map(len,native.children.values())),80)
        for n,old in before.items():
            self.assertEqual(native.issues[n]['milestone'],old['milestone'])
            self.assertEqual(native.issues[n]['body'],old['body'])
            if n!=225:self.assertEqual(native.issues[n]['state'],old['state'])
        count=len(native.mutations)
        for env in ('development','production'):
            hierarchy.reconcile_scope('pdkp',env,issues,classified,config,changes,api=native.api)
        self.assertEqual(len(native.mutations),count)

    def test_radix_ranges_respect_capacity_depth_and_stable_leaf_identity(self):
        numbers=list(range(1,20000))
        nodes,leaves=hierarchy.layout('sample','development',numbers)
        fanout=Counter(nodes.values());fanout.update(leaves.values())
        self.assertLessEqual(max(fanout.values()),80)
        self.assertEqual(leaves[80],('sample','development',0,0))
        self.assertEqual(leaves[81],('sample','development',0,1))
        self.assertEqual(hierarchy.layout('sample','development',[81,80])[1],{81:leaves[81],80:leaves[80]})
        for n in numbers[::83]:
            key=leaves[n];depth=2
            while key in nodes:key=nodes[key];depth+=1
            self.assertLessEqual(depth,8)

    def test_external_parent_is_not_replaced(self):
        native=NativeHierarchy();native.add(999);native.add(1,parent=999)
        issues=copy.deepcopy(native.issues)
        classified={1:{'lane':'operations','project_id':'sample','environment':'production','category':'connections'}}
        with self.assertRaisesRegex(ValueError,'Unmanaged parent'):
            hierarchy.reconcile_scope('sample','production',issues,classified,{'repository':'owner/manager'},[],api=native.api)
        self.assertEqual(native.children[999],[1])


class ActionTests(unittest.TestCase):
    def test_pending_ci_provisioning_credentials_and_history_do_not_ask_owner(self):
        item={'state':'open'};c={'lane':'operations','request':True,'approval':'approve'}
        for status in ['Awaiting CI','Awaiting proposal','Awaiting provisioning','Awaiting rollout',
                       'Failed','CI failed','Review blocked','Awaiting credentials','Historical review']:
            result=organization.action_fields(item,c|{'deployment_status':status})
            self.assertEqual(result['Owner intervention'],'No',status)
            self.assertEqual(result['Administrative decision'],'Approved')
            self.assertEqual(result['Operational state'],status)
        result=organization.action_fields(item,c|{'deployment_status':'Awaiting provisioning'},[7])
        self.assertEqual(result['Operational state'],'Awaiting provisioning')
        self.assertEqual(result['Blocker cause'],'Dependency')
        ready=c|{'pr_status':'Ready for merge'}
        self.assertEqual(organization.action_fields(item,ready)['Owner intervention'],'Yes')
        self.assertEqual(organization.action_fields(item,ready,[7])['Owner intervention'],'No')

    def test_administrative_groups_preserve_nested_320_and_existing_milestones(self):
        config=json.loads((ROOT/'policies/issue-organization.json').read_text())
        classified={n:{'lane':'engineering'} for n in [70,320,566]}
        self.assertEqual(organization.engineering_parents(classified,config),{320:70,566:320})


class RecoveryTests(unittest.TestCase):
    @patch.object(ci,'authority',return_value={'repository':'owner/manager'})
    @patch.object(ci,'gh',return_value={'protected':True,'commit':{'sha':'a'*40}})
    @patch.object(ci,'pages',return_value=[{'number':7,'user':{'login':'github-actions[bot]'},'head':{'ref':'deployment/first'}},
                                         {'number':8,'user':{'login':'github-actions[bot]'},'head':{'ref':'deployment/second'}}])
    @patch.object(ci,'maintain_proposal',side_effect=[HTTPError('x',422,'Conflict',{},None),[{'pull_request':8,'status':'BRANCH_UPDATE_REQUESTED'}]])
    def test_conflicting_pr_does_not_starve_other_proposal(self,maintain,_pages,_api,_authority):
        result=ci.reconcile()
        self.assertEqual([v['status'] for v in result],['NOT_VERIFIED','BRANCH_UPDATE_REQUESTED'])
        self.assertEqual(result[0]['http_status'],422)
        self.assertEqual(maintain.call_count,2)

    @patch('reconcile_resources.authority',return_value={'repository':'owner/manager'})
    @patch('reconcile_resources.gh')
    @patch('reconcile_resources.pages',return_value=[])
    @patch('deployment_requests.decode_deployment_request')
    def test_native_deployment_resource_dependency_preserves_scope_and_duplicates(self,decode,pages,api,_authority):
        project={'id':'sample','environment':'development','repository_slug':'owner/sample','branch':'air-dev','commit':'a'*40}
        manifest={'project_id':'sample','environment':'development','repository':'owner/sample','branch':'air-dev','commit_sha':'a'*40}
        decode.return_value=(manifest,None,None,None)
        item={'request_sha256':'b'*64};states={'resources':{'resource':{'issue':8,'request_sha256':'b'*64}}}
        known={'resource':{'id':108,'number':8}}
        pages.side_effect=[[],[{'id':108}]]
        link_deployment_resources(7,project,[(item,'resource')],states,known)
        api.assert_any_call('POST','repos/owner/manager/issues/7/dependencies/blocked_by',{'issue_id':108})
        api.reset_mock();pages.side_effect=None;pages.return_value=[{'id':108}]
        link_deployment_resources(7,project,[(item,'resource')],states,known)
        self.assertTrue(all(c.args[0]=='GET' for c in api.call_args_list))
        api.reset_mock();decode.return_value=(manifest|{'environment':'production'},None,None,None)
        with self.assertRaisesRegex(ValueError,'scope mismatch'):
            link_deployment_resources(7,project,[(item,'resource')],states,known)
        self.assertTrue(all(c.args[0]=='GET' for c in api.call_args_list))

    def test_confirmed_notification_is_not_sent_again_after_github_failure(self):
        with tempfile.TemporaryDirectory() as folder,patch.object(monitor,'state_root',return_value=Path(folder)),patch.object(monitor,'native_send') as send:
            self.assertTrue(monitor.deliver_incident({'number':42},'fixture','fixture'))
            self.assertFalse(monitor.deliver_incident({'number':42},'fixture','fixture'))
            self.assertEqual(send.call_count,1)

    def test_notification_retries_preconditions_but_preserves_ambiguous_delivery(self):
        with tempfile.TemporaryDirectory() as folder,patch.object(monitor,'state_root',return_value=Path(folder)),patch.object(monitor,'native_send') as send:
            send.side_effect=monitor.NotificationNotReady('SMTP_CREDENTIAL_NOT_PROVISIONED')
            with self.assertRaises(monitor.NotificationNotReady):monitor.deliver_incident({'number':42},'fixture','fixture')
            send.side_effect=None
            self.assertTrue(monitor.deliver_incident({'number':42},'fixture','fixture'))
            send.side_effect=TimeoutError('ambiguous SMTP acknowledgment')
            with self.assertRaises(TimeoutError):monitor.deliver_incident({'number':43},'fixture','fixture')
            count=send.call_count
            with self.assertRaisesRegex(RuntimeError,'SMTP_DELIVERY_UNCONFIRMED'):
                monitor.deliver_incident({'number':43},'fixture','fixture')
            self.assertEqual(send.call_count,count)

    def test_read_backoff_respects_native_rate_headers_and_never_permission_denial(self):
        self.assertIsNone(read_retry_delay(HTTPError('x',403,'Denied',{},None),0))
        self.assertEqual(read_retry_delay(HTTPError('x',429,'Limit',{'retry-after':'20'},None),0),20)
        self.assertEqual(read_retry_delay(HTTPError('x',503,'Transient',{},None),1),2)
        self.assertEqual(read_retry_delay(URLError('connection reset'),1),2)
        self.assertIsNone(read_retry_delay(HTTPError('x',404,'Absent',{},None),0))

    @patch.object(recovery,'authority',return_value={'repository':'owner/manager'})
    def test_stale_snapshot_dispatches_fresh_reviewed_main_once_or_waits(self,_authority):
        sha='a'*40;calls=[];active=[];ci='success'
        def api(method,path,payload=None):
            calls.append((method,path,payload))
            if path.endswith('/branches/main'):return {'protected':True,'commit':{'sha':sha}}
            if '/validate.yml/' in path:return {'workflow_runs':[{'head_sha':sha,'head_branch':'main','event':'push',
                'path':'.github/workflows/validate.yml','conclusion':ci}]}
            if method=='GET':return {'workflow_runs':active}
            return None
        deferred={'status':'DEFERRED_REVISION','services_changed':False}
        result=recovery.recover_revision(deferred,'deploy.yml',api=api)
        self.assertEqual(result['recovery'],'FRESH_MAIN_DISPATCHED')
        self.assertEqual(next(x for x in calls if x[0]=='POST')[2],{'ref':'main'})
        calls.clear();active.append({'id':123,'head_sha':sha,'status':'queued'})
        self.assertEqual(recovery.recover_revision(deferred,'deploy.yml',api=api)['recovery'],'ALREADY_SCHEDULED')
        self.assertFalse(any(c[0]=='POST' for c in calls))
        calls.clear();ci='in_progress'
        self.assertEqual(recovery.recover_revision(deferred,'deploy.yml',api=api)['recovery'],'WAIT_NATIVE_CI')
        self.assertFalse(any(c[0]=='POST' for c in calls))
        calls.clear()
        self.assertEqual(recovery.recover_revision({'status':'PASS'},'deploy.yml',api=api),{'status':'PASS'})
        self.assertEqual(calls,[])

    @patch.object(workflow,'load_manifests',return_value=[{'project_id':'broken'},{'project_id':'independent'}])
    @patch.object(workflow,'reviewed_main',return_value='a'*40)
    @patch.object(workflow,'reconcile_project',side_effect=[ValueError('bad source'),({'project_id':'independent','status':'PASS'},False)])
    def test_failed_consumer_does_not_skip_independent_consumer(self,reconcile,_main,_manifests):
        result=workflow.run()
        self.assertEqual([v['status'] for v in result['projects']],['NOT_VERIFIED','PASS'])
        self.assertEqual(result['status'],'NOT_VERIFIED')
        self.assertEqual(reconcile.call_count,2)
