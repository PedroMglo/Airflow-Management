"""One reconciliation lifecycle over Git contracts and GitHub administrative decisions.

This is a deployment script, not a daemon/API/database/framework. Provisioners
are a fixed set of native operations. Failures close no approval issue and all
state remains fail-closed. No resource/data deletion is implemented.
"""
import argparse
import copy
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from provision_connections import atomic_json
from resource_provisioning import (
    provision_access,
    provision_exception,
    provision_resource,
    provision_runtime,
    reconcile_network,
)
from resource_requests import (
    ROOT,
    authority,
    decision,
    decode_issue,
    envelope,
    find_issue,
    gh,
    issue_inventory,
    project,
)

from validation.governance import discover

CATALOG=ROOT/'.local/generated/authorization/resources.json'


def current_states(path=CATALOG):
    if not Path(path).exists():return {'schema':1,'resources':{}}
    result=json.loads(Path(path).read_text())
    if result.get('schema')!=1 or not isinstance(result.get('resources'),dict):
        raise ValueError('Malformed administrative catalog')
    return result


def expire_and_revoke(states,now):
    for value in states['resources'].values():
        if value.get('expires_at') and datetime.fromisoformat(value['expires_at'])<=now:
            value['status']='EXPIRED'
    return states


def reconcile_issue(item,state):
    """Keep the existing request open while an approved control is unavailable."""
    number=state.get('issue')
    if not number:return
    status=state['status']
    unavailable={'PENDING_CREDENTIALS','PENDING_CONNECTIVITY','PENDING_WORKER_BACKEND',
        'PENDING_NETWORK_POLICY','PENDING_PROVIDER','PROVISION_FAILED','DRIFT','EXPIRED','REVOKED'}
    if status!='VERIFIED' and status not in unavailable:return
    path=f"repos/{authority()['repository']}/issues/{number}"
    issue=gh('GET',path)
    if status=='VERIFIED' and issue['state']!='closed':
        receipt={'status':'VERIFIED','request_sha256':item['request_sha256'],
            'authorization_pr':state['approval'].get('pull_request'),'effective':state['effective'],
            'network':state.get('network'),'verified_at':state['verified_at']}
        gh('POST',path+'/comments',{'body':'Verificação nativa do recurso: PASS\n```json\n'+json.dumps(receipt,sort_keys=True,indent=2)+'\n```'})
        gh('PATCH',path,{'state':'closed','state_reason':'completed'})
    elif status in unavailable and issue['state']=='closed':
        gh('PATCH',path,{'state':'open'})
        gh('POST',path+'/comments',{'body':
            'Reconciliação: recurso indisponível (`'+status+'`). O pedido foi reaberto; '
            'a aprovação existente mantém o seu âmbito e hash. A execução fica bloqueada '
            'até à validação bem-sucedida. Não foram publicadas credenciais.'})


def reconcile(project_id,commit,root,*,state_path=CATALOG,effective_project=None):
    p=effective_project or project(project_id)
    if commit!=p['commit']:raise ValueError('Only the desired immutable deployment commit may be reconciled')
    if effective_project:
        # Caller reads this administrative export from the running immutable
        # worker image. Every request is still revalidated against Git/approval.
        records=[{'kind':v['kind'],'id':v['id'],'path':v['path'],'contract':v['request'],
            'request_sha256':v['request_sha256'],'source_commit':v['commit']} for v in p['resource_envelopes']]
    else:records=discover(root,project_id,manager=True)
    now=datetime.now(UTC)
    states=expire_and_revoke(current_states(state_path),now)
    previous=states['resources'].copy()
    requested=[]
    inventory=issue_inventory() if records else []
    for record in records:
        source_commit=record.get('source_commit') or (subprocess.check_output(['git','-C',str(ROOT),'rev-parse','origin/main'],text=True).strip() if record['kind']=='security_exception' else commit)
        from resource_requests import fetch_request
        immutable=fetch_request(p,source_commit,record['path'])
        item=envelope(p,source_commit,record['path'],immutable)
        item['effective_runtime']=effective_project is not None
        if immutable!=record['contract'] or item['request_sha256']!=record['request_sha256']:
            raise ValueError('Discovered contract differs from immutable administrative/source objects')
        item['environment']=p['environment']
        key=project_id+':'+item['kind']+':'+item['id']
        state={'project_id':project_id,'kind':item['kind'],'id':item['id'],
            'request_sha256':item['request_sha256'],'status':'PENDING_APPROVAL',
            'configuration':item['request'][item['kind']]}
        issue=find_issue(item, inventory)
        legacy=json.loads((ROOT/'policies/legacy-approvals.json').read_text()).get('approvals',{}).get(item['request_sha256'])
        if item['kind']=='security_exception' and p['environment']=='conformance' and legacy and legacy.get('migration_only'):
            state['approval']=legacy;state['status']='PENDING_PROVISIONING'
        if issue:
            state['issue']=issue['number']  # Also link an explicitly migrated exception to its verification receipt.
            approved_item=decode_issue(issue)
            if approved_item['request']!=item['request'] or approved_item['bindings']!=item['bindings']:
                raise ValueError('Deployment content differs from immutable approval request')
            record=decision(issue,approved_item)
            if record:
                state['approval']=record;state['issue']=issue['number']
                state['status']='PENDING_PROVISIONING' if record['decision']=='approve' else 'REJECTED'
        states['resources'][key]=state
        requested.append((item,key))
    active_keys={key for _,key in requested}
    for key,value in states['resources'].items():
        if value['project_id']==project_id and key not in active_keys:
            value['status']='RETIRED_PENDING_REVIEW'  # Never delete an absent resource.
    blocking=copy.deepcopy(states)
    for key,value in blocking['resources'].items():
        before=previous.get(key,{})
        if (value['status']=='PENDING_PROVISIONING' and before.get('status')=='VERIFIED'
            and before.get('request_sha256')==value['request_sha256']
            and (not before.get('expires_at') or datetime.fromisoformat(before['expires_at'])>now)):
            # Routine verification must not temporarily fail already admitted
            # tasks. A changed, revoked or expired authorization never takes this path.
            blocking['resources'][key]=before
    atomic_json(state_path,blocking)  # New/changed grants block BEFORE provisioning.
    approved=[item for item,key in requested if states['resources'][key]['status']=='PENDING_PROVISIONING']
    # Establish the worker ACL before any provider can open a connection.
    network=None
    if requested:
        try:
            network=reconcile_network(project_id,approved)
        except (OSError,ValueError,RuntimeError,subprocess.SubprocessError):
            for item,key in requested:
                if item in approved:
                    states['resources'][key]['status']='PENDING_NETWORK_POLICY'
    # Native resource operations are invoked only after explicit approval.
    for item,key in requested:
        state=states['resources'][key]
        if state['status']!='PENDING_PROVISIONING':continue
        try:
            kind=item['kind']
            if kind=='runtime':status,effective=provision_runtime(item)
            elif kind=='resource':status,effective=provision_resource(item)
            elif kind=='access':status,effective=provision_access(item)
            elif kind=='security_exception':status,effective=provision_exception(item)
            else:
                # Credential provisioning is an isolated native-provider operation;
                # the trusted deployment driver supplies it, never consumer code.
                from resource_connection import provision_connection
                status,effective=provision_connection(item,network=network)
            state.update(status=status,effective=effective)
            if 'worker_hostname' in effective:state['worker_hostname']=effective['worker_hostname']
            if kind=='security_exception':state['expires_at']=item['request'][kind]['expires_at']
            state['verified_at']=now.isoformat()
            # Resource approvals describe permanent desired state. Do not invent
            # a short lease dependent on best-effort GitHub cron delivery.
            # Native worker boot/netns proofs, hash/status checks and explicit
            # security-exception expiry still block stale or revoked controls.
        except (OSError,ValueError,RuntimeError,subprocess.SubprocessError) as exc:
            state['status']='PROVISION_FAILED'
            state['error_type']=type(exc).__name__  # No DSNs/provider error content.
    if network:
        for item,key in requested:
            state=states['resources'][key]
            if item not in approved:
                continue
            if item['kind']=='access' and item['request']['access']['type']=='network' and state['status']=='PENDING_NETWORK_POLICY':
                state['status']='VERIFIED'
            if state['status']=='VERIFIED':
                state['network_namespace']=network['network_namespace']
                state['worker_boot_id']=network['worker_boot_id']
                if item['kind']=='connection' or (item['kind']=='access' and item['request']['access']['type']=='network'):
                    state['network']=network
                    state['worker_hostname']=network['worker_hostname']
    expire_and_revoke(states,datetime.now(UTC))
    # Native metastore records make approved resources visible without copying
    # credentials. The backend remains first in official lookup precedence.
    from connection_visibility import reconcile_visibility
    for item,key in requested:
        if item['kind']=='connection':
            states['resources'][key]['ui_visibility']=reconcile_visibility(item,states['resources'][key])
    atomic_json(state_path,states)
    folder=ROOT/'.local/generated/approved'
    for kind in sorted({item['kind'] for item,_ in requested}):
        snapshot={'schema':1,'resources':{k:v for k,v in states['resources'].items() if v['kind']==kind}}
        atomic_json(folder/(kind+'.json'),snapshot)
    for item,key in requested:
        reconcile_issue(item,states['resources'][key])
    return states


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--project-id',required=True)
    parser.add_argument('--commit',required=True)
    parser.add_argument('--root',required=True)
    args=parser.parse_args()
    result=reconcile(args.project_id,args.commit,args.root)
    print(json.dumps({key:{k:v for k,v in value.items() if k in ['status','kind','id','request_sha256','expires_at']}
        for key,value in result['resources'].items()},indent=2))
