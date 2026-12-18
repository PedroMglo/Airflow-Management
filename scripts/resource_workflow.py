"""Data-only planning/dispatch for native GitHub Actions resource workflows."""
import argparse
import json
import os
import re
import subprocess
from pathlib import Path

from approval_registry import StaleAdministrativeSnapshot
from deployments import get_project, load_manifests
from platform_environment import VARIABLE
from resource_requests import (
    ROOT,
    authority,
    decision_comment,
    gh,
    managed_issue,
    marker_item,
    project,
    publish,
)
from source_access import source_settings


def output(name,value):
    with Path(os.environ['GITHUB_OUTPUT']).open('a') as stream:
        stream.write(name+'='+value+'\n')


def source_config(project_id,target_environment=None):
    p=get_project(project_id,target_environment=target_environment)
    return {'id':project_id,'repository':p['repository_slug'],'branch':p['branch'],
            'environment':p['environment']} | source_settings(p)


def plan(issue_number=None):
    if issue_number:
        issue=gh('GET',f"repos/{authority()['repository']}/issues/{issue_number}")
        if not managed_issue(issue):raise ValueError('Untrusted resource request')
        item=marker_item(issue)
        configs=[source_config(item['project_id'],item.get('environment','conformance'))]
    else:
        configs=[source_config(p['project_id'],p['environment'])
                 for env in ('dev','prd') for p in load_manifests(target_environment=env) if p['enabled']]
    return {'include':configs}


def authorization_source(base,head):
    """Bound immutable Git data before any source credential becomes available."""
    if not all(re.fullmatch('[0-9a-f]{40}',v or '') for v in (base,head)):
        raise ValueError('Immutable revisions required')
    paths=subprocess.check_output(['git','-C',str(ROOT),'diff','--name-only',base,head],text=True).splitlines()
    pattern=r'policies/approvals/(?:(?:dev|prd)/)?[a-z0-9_-]+/(?:connection|runtime|resource|access|security_exception)/[a-z0-9_-]+/[0-9a-f]{64}\.json'
    if not paths or len(paths)>200 or any(not re.fullmatch(pattern,p) for p in paths):
        raise ValueError('Bounded authorization data only')
    values=[]
    from approval_registry import record_path
    for path in paths:
        row=subprocess.check_output(['git','-C',str(ROOT),'ls-tree','-l',head,'--',path],text=True).strip()
        metadata=row.split('\t',1)[0].split()
        if len(metadata)!=4 or metadata[:2]!=['100644','blob'] or int(metadata[3])>32768:
            raise ValueError('Expected regular bounded approval record')
        value=json.loads(subprocess.check_output(['git','-C',str(ROOT),'show',head+':'+path],text=True))
        if record_path(value)!=path:raise ValueError('Approval path mismatch')
        values.append(value)
    scopes={(v['project_id'],v['environment']) for v in values}
    if len(scopes)!=1:raise ValueError('Authorization PR must concern one project and environment')
    return source_config(*scopes.pop())


def comment_dispatch(event):
    comment=event.get('comment');issue=event.get('issue')
    if not comment or not issue or not managed_issue(issue):return {'status':'IGNORED'}
    if not re.fullmatch(r'/(approve|reject) [0-9a-f]{64}',comment.get('body','').strip()):return {'status':'IGNORED'}
    if (comment.get('user') or {}).get('login') not in authority()['administrators']:return {'status':'IGNORED'}
    item=marker_item(issue)
    def permission(login):
        return gh('GET',f"repos/{authority()['repository']}/collaborators/{login}/permission")['permission']
    request=decision_comment(issue,item,[comment],permission)
    if not request:return {'status':'IGNORED'}
    # This requests a data-only PR. It grants nothing and cannot provision.
    inputs={'mode':'resource-prs','issue_number':str(issue['number']),'decision':request['decision']}
    gh('POST',f"repos/{authority()['repository']}/actions/workflows/validate.yml/dispatches",{'ref':'main','inputs':inputs})
    return {'status':'PR_REQUESTED','issue':issue['number'],'decision':request['decision']}


def process(project_id,issue_number=None,decision='approve'):
    from open_authorization_pr import open_batch_pr, retire_unapproved_history
    if issue_number:
        issue=gh('GET',f"repos/{authority()['repository']}/issues/{issue_number}")
        if marker_item(issue)['project_id']!=project_id:raise ValueError('Wrong project for resource PR')
    else:
        p=project(project_id)
        publish(p,p['commit'])
    result=open_batch_pr(project_id,issue_number=issue_number,decision=decision)
    retired=retire_unapproved_history(p) if not issue_number else []
    if retired:result['historical_issues_closed']=retired
    if retired or result['status'] in ['OPENED_PR','UPDATED_PR','SUPERSEDED_PR']:
        gh('POST',f"repos/{authority()['repository']}/dispatches",{'event_type':'issue-organization'})
    return result



if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('action',choices=['plan','source','comment','process','deployment-plan','deployment-request'])
    parser.add_argument('--issue',type=int);parser.add_argument('--project-id');parser.add_argument('--decision',choices=['approve','reject'],default='approve')
    args=parser.parse_args()
    if args.action=='plan':
        result=plan(args.issue)
        output('matrix',json.dumps(result,separators=(',',':')))
    elif args.action=='source':
        result=authorization_source(os.environ['BASE'],os.environ['HEAD'])
        for key,value in result.items():output(key,value)
    elif args.action=='comment':
        result=comment_dispatch(json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text()))
    elif args.action=='deployment-plan':
        from deployment_requests import plan as deployment_plan
        entries=deployment_plan()
        result={'include':entries}
        output('enabled',str(bool(entries)).lower())
        output('matrix',json.dumps(result,separators=(',',':')))
    elif args.action=='deployment-request':
        from deployment_requests import plan as deployment_plan
        from deployment_requests import process as deployment_process
        entries=deployment_plan()
        if len(entries)!=1:raise ValueError('One registered environment required')
        os.environ[VARIABLE]=entries[0]['environment']
        try:result=deployment_process(entries[0])
        except StaleAdministrativeSnapshot:
            from administrative_recovery import recover_revision
            result=recover_revision({'status':'DEFERRED_REVISION'},'request-deployment.yml')
    else:
        try:result=process(args.project_id,args.issue,args.decision)
        except StaleAdministrativeSnapshot:
            from administrative_recovery import recover_revision
            result=recover_revision({'status':'DEFERRED_REVISION'},'resource-requests.yml')
    print(json.dumps(result,indent=2))
