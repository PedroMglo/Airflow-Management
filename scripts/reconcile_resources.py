"""One reconciliation lifecycle over Git contracts and GitHub administrative decisions.

This is a deployment script, not a daemon/API/database/framework. Provisioners
are a fixed set of native operations. Failures close no approval issue and all
state remains fail-closed. No resource/data deletion is implemented.
"""
import argparse
import copy
import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from platform_environment import state_root, worker_backend
from postgres_authority import postgres_connection_verification
from provision_connections import atomic_json, revoke_backend
from resource_provisioning import (
    available_isolated_requests,
    provision_access,
    provision_exception,
    provision_resource,
    provision_runtime,
    reconcile_network,
)
from resource_requests import (
    LEGACY_MARKER,
    MARKER,
    RESOURCE_STATES,
    ROOT,
    authority,
    decision,
    decode_issue,
    ensure_native_dependencies,
    envelope,
    find_issue,
    gh,
    issue_inventory,
    managed_issue,
    marker_item,
    normalized,
    pages,
    project,
    source,
)

from validation.governance import discover

CATALOG=state_root(root=ROOT)/'generated/authorization/resources.json'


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


def withdraw_rejected(item, state, previous):
    """Only a protected rejection for the effective hash can withdraw its backend."""
    decision=state.get('approval',{})
    if (item['kind']!='connection' or decision.get('decision')!='reject'
            or decision.get('request_sha256')!=item['request_sha256']
            or state['status']!='REJECTED'):
        return
    if (previous.get('request_sha256')!=item['request_sha256']
        or previous.get('project_id')!=item['project_id']
        or previous.get('kind')!='connection' or previous.get('id')!=item['id']
        or item['id']!=item['request']['connection']['conn_id']
        or previous.get('environment','conformance')!=item['environment']
        or previous.get('configuration')!=item['request']['connection']
        or not (previous.get('withdrawal_pending') or previous.get('status')=='REVOKED'
                or previous.get('approval',{}).get('decision')=='approve')):
        return
    state['withdrawal_pending']=True


def reconcile_issue(item,state,known=None):
    """Read the issue again only before a mutation, never publish provider details."""
    number=state.get('issue')
    if not number:return
    status=state['status']
    if status not in RESOURCE_STATES:raise ValueError('Unknown native resource status')
    path=f"repos/{authority()['repository']}/issues/{number}"
    label="resource-state:"+status.lower()
    def labels(issue):
        return {v['name'] for v in issue.get('labels',[]) if v['name'].startswith("resource-state:")}
    terminal=status=='VERIFIED'  # Rejection/revocation can still require operational remediation.
    superseded='request-lifecycle:superseded'
    if (known and labels(known)=={label} and (known['state']=='closed')==terminal
        and not any(v['name']==superseded for v in known.get('labels',[]))
        and not (terminal and known.get('state_reason') in ('not_planned','duplicate'))):
        return
    issue=gh('GET',path)
    reactivated=any(v['name']==superseded for v in issue.get('labels',[])) or issue.get('state_reason') in ('not_planned','duplicate')
    if known is not None:
        if (not managed_issue(issue) or issue['body']!=known['body']
            or marker_item(issue)['request_sha256']!=item['request_sha256']):
            raise ValueError('Issue changed during reconciliation')
        existing=labels(issue)
        if any(v['name']==superseded for v in issue.get('labels',[])):
            gh('DELETE',path+'/labels/'+superseded)
        if label not in existing:
            registry=f"repos/{authority()['repository']}/labels"
            if not any(v['name']==label for v in pages(registry)):
                gh('POST',registry,{'name':label,'color':'1a7f37' if status=='VERIFIED' else '8250df'})
            gh('POST',path+'/labels',{'labels':[label]})
        for obsolete in sorted(existing-{label}):
            if obsolete.removeprefix('resource-state:').upper() in RESOURCE_STATES:
                gh('DELETE',path+'/labels/'+obsolete)
    if status=='VERIFIED' and (issue['state']!='closed' or reactivated):
        receipt={'status':'VERIFIED','request_sha256':item['request_sha256'],
            'authorization_pr':state['approval'].get('pull_request'),'verified_at':state['verified_at'],
            'scope':{k:item[k] for k in ('project_id','environment','kind','id','repository','commit','path') if k in item},
            'administrative_commit':state['approval'].get('merge_commit')}
        run=os.getenv('GITHUB_RUN_ID','')
        if run.isdecimal():receipt['workflow_run']=f"https://github.com/{authority()['repository']}/actions/runs/{run}"
        reference=f"\n\nAutorização: #{receipt['authorization_pr']} · pedido: #{number}." if receipt['authorization_pr'] else ''
        gh('POST',path+'/comments',{'body':'Verificação nativa do recurso: PASS\n```json\n'+json.dumps(receipt,sort_keys=True,indent=2)+'\n```'+reference})
        gh('PATCH',path,{'state':'closed','state_reason':'completed'})
    elif not terminal and issue['state']=='closed':
        gh('PATCH',path,{'state':'open'})
        gh('POST',path+'/comments',{'body':
            'Reconciliação: recurso indisponível (`'+status+'`). O pedido foi reaberto. '
            'A execução requer autorização e validação efetivas. Não foram publicadas credenciais.'})


def supersede_verified_requests(item,state,inventory,p,commit):
    """Close old hashes only when a different hash is actually verified on this worker.

    This is issue housekeeping, not authorization revocation or resource deletion.
    Never use issue creation order as a substitute for effective verification.
    """
    if state['status']!='VERIFIED' or not state.get('issue'):return
    repo=authority()['repository'];label='request-lifecycle:superseded'
    scope=('project_id','kind','id','repository','branch')
    for old in inventory:
        if not managed_issue(old) or old['state']!='open' or old['number']>=state['issue']:continue
        if not (old.get('body') or '').startswith((MARKER,LEGACY_MARKER)):continue
        previous=normalized(marker_item(old))
        if any(previous.get(k)!=item.get(k) for k in scope):continue
        if previous.get('environment','conformance')!=item.get('environment','conformance'):continue
        if previous['request_sha256']==item['request_sha256']:continue
        # A future candidate, a rollback, or missing Git objects must not be
        # interpreted as obsolete. Require strict ancestry on the same source.
        if previous['commit']==commit or previous['kind']=='security_exception':continue
        try:source(p,['merge-base','--is-ancestor',previous['commit'],commit])
        except (ValueError,OSError,subprocess.CalledProcessError):continue
        path=f"repos/{repo}/issues/{old['number']}"
        fresh=gh('GET',path)
        if fresh['state']!='open' or fresh['body']!=old['body'] or not managed_issue(fresh):continue
        # Re-read native metadata before mutation, leave the original contract and grant intact.
        registry=f'repos/{repo}/labels'
        if not any(v['name']==label for v in pages(registry)):
            gh('POST',registry,{'name':label,'color':'8250df','description':'Substituído por hash efetivamente verificado'})
        gh('POST',path+'/labels',{'labels':[label]})
        gh('POST',path+'/comments',{'body':f"Pedido histórico substituído pelo recurso efetivamente verificado em #{state['issue']}. Hash anterior preservado; não foi concedida nem revogada autorização."})
        gh('PATCH',path,{'state':'closed','state_reason':'not_planned'})


def link_deployment_resources(number,p,requested,states,known):
    """Native dependency edges for the exact authorized deployment's resources.

    Called only after resource validation, never from free-form references.
    Existing/manual dependencies are retained. GitHub rejects cycles itself.
    """
    if not number:return
    from deployment_requests import decode_deployment_request
    repo=authority()['repository'];prefix=f'repos/{repo}/issues/{number}'
    issue=gh('GET',prefix)
    manifest,_,_,_=decode_deployment_request(issue,allow_merge_only=True)
    expected={'project_id':p['id'],'environment':p['environment'],'repository':p['repository_slug'],
              'branch':p['branch'],'commit_sha':p['commit']}
    if any(manifest[k]!=v for k,v in expected.items()):raise ValueError('Deployment dependency scope mismatch')
    resources=[]
    for item,key in requested:
        resource=known.get(key);state=states['resources'][key]
        if (not resource or state.get('issue')!=resource['number']
            or state['request_sha256']!=item['request_sha256']):continue
        resources.append(resource)
    ensure_native_dependencies(repo,number,resources,api=gh,paginate=pages)


def reconcile(project_id,commit,root,*,state_path=CATALOG,effective_project=None,deployment_issue=None,
              require_network=False,issue_snapshot=None):
    p=effective_project or project(project_id)
    if commit!=p['commit']:raise ValueError('Only the desired immutable deployment commit may be reconciled')
    if effective_project:
        # Caller reads this administrative export from the running immutable
        # worker image. Every request is still revalidated against Git/approval.
        records=[{'kind':v['kind'],'id':v['id'],'path':v['path'],'contract':v['request'],
            'request_sha256':v['request_sha256'],'source_commit':v['commit']} for v in p['resource_envelopes']]
    else:records=discover(root,project_id,manager=True,environment=p['environment'])
    selected=p.get('deployment_resource_hashes')
    if selected is not None and p['environment']!='development':
        raise ValueError('Partial resources are only allowed in development')
    now=datetime.now(UTC)
    states=expire_and_revoke(current_states(state_path),now)
    previous=states['resources'].copy()
    requested=[]
    known={}
    policy=authority()
    postgres_verifications={}
    inventory = issue_inventory() if records and issue_snapshot is None else issue_snapshot or []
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
        state={'project_id':project_id,'environment':p['environment'],'kind':item['kind'],'id':item['id'],
            'request_sha256':item['request_sha256'],'status':'PENDING_APPROVAL',
            'configuration':item['request'][item['kind']]}
        issue=find_issue(item, inventory)
        legacy=json.loads((ROOT/'policies/legacy-approvals.json').read_text()).get('approvals',{}).get(item['request_sha256'])
        if item['kind']=='security_exception' and p['environment']=='conformance' and legacy and legacy.get('migration_only'):
            state['approval']=legacy;state['status']='PENDING_PROVISIONING'
        if issue:
            known[key]=issue
            state['issue']=issue['number']  # Also link an explicitly migrated exception to its verification receipt.
            approved_item=decode_issue(issue,effective_project=effective_project)
            if approved_item['request']!=item['request'] or approved_item['bindings']!=item['bindings']:
                raise ValueError('Deployment content differs from immutable approval request')
            record=decision(issue,approved_item)
            if record:
                state['approval']=record;state['issue']=issue['number']
                state['status']='PENDING_PROVISIONING' if record['decision']=='approve' else 'REJECTED'
        if state['status']=='PENDING_PROVISIONING' and selected is not None and item['request_sha256'] not in selected:
            state['status']='PENDING_RESOURCE_DEPLOYMENT'
        if state['status']=='PENDING_PROVISIONING' and item['kind']=='connection':
            try:
                verification=postgres_connection_verification(item,policy,state_root(root=ROOT))
                if verification is not None:
                    postgres_verifications[key]=verification
            except (OSError,ValueError,TypeError,KeyError,AttributeError,RuntimeError,subprocess.SubprocessError):
                state['status']='PENDING_POSTGRES_AUTHORITY'
        withdraw_rejected(item,state,previous.get(key,{}))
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
            and before.get('environment','conformance')==value['environment']
            and (key not in postgres_verifications
                 or before.get('verified_until')==postgres_verifications[key].verified_until)
            and (not before.get('expires_at') or datetime.fromisoformat(before['expires_at'])>now)):
            # Routine verification must not temporarily fail already admitted
            # tasks. A changed, revoked or expired authorization never takes this path.
            blocking['resources'][key]=before
    atomic_json(state_path,blocking)  # New/changed grants block BEFORE provisioning.
    approved=[item for item,key in requested if states['resources'][key]['status']=='PENDING_PROVISIONING']
    # Establish the worker ACL before any provider can open a connection.
    network=None
    if requested or require_network:
        try:
            network=reconcile_network(project_id,approved)
        except (OSError,ValueError,RuntimeError,subprocess.SubprocessError):
            unavailable=approved
            if require_network:
                # DEV can retain separately verified isolated routes when
                # an optional peer fails. Recheck them when applying the ACL.
                available = []
                if p['environment'] == 'development':
                    available = available_isolated_requests(project_id, approved)
                try:
                    network = reconcile_network(project_id, available)
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                    if not available:
                        raise
                    available = []
                    network = reconcile_network(project_id, [])
                unavailable = [item for item in approved if item not in available and (
                    item['kind'] == 'connection'
                    or (item['kind'] == 'access' and item['request']['access']['type'] == 'network')
                )]
                approved=[item for item in approved if item not in unavailable]
            for item,key in requested:
                if item in unavailable:
                    states['resources'][key]['status']='PENDING_NETWORK_POLICY'
    # Native resource operations are invoked only after explicit approval.
    for item,key in requested:
        state=states['resources'][key]
        if state.get('withdrawal_pending'):
            try:
                revoke_backend(item['request'],worker_backend(item['project_id'],authority(),root=ROOT)/'connections.json')
                state.pop('withdrawal_pending')
                state['status']='REVOKED'
            except (OSError,ValueError,RuntimeError,TypeError):
                state['status']='DRIFT'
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
            verification=postgres_verifications.get(key)
            if status=='VERIFIED' and verification is not None and verification.verified_until is not None:
                state['verified_until']=verification.verified_until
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
    folder=state_root(root=ROOT)/'generated/approved'
    for kind in sorted({item['kind'] for item,_ in requested}):
        snapshot={'schema':1,'resources':{k:v for k,v in states['resources'].items() if v['kind']==kind}}
        atomic_json(folder/(kind+'.json'),snapshot)
    for item,key in requested:
        reconcile_issue(item,states['resources'][key],known.get(key))
        if effective_project is None:
            supersede_verified_requests(item,states['resources'][key],inventory,p,commit)
    link_deployment_resources(deployment_issue,p,requested,states,known)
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
