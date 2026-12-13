"""Data-only planning/dispatch for native GitHub Actions resource workflows."""
import argparse
import json
import os
import re
import subprocess
from pathlib import Path

from deployments import get_project, load_manifests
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


def output(name,value):
    with Path(os.environ['GITHUB_OUTPUT']).open('a') as stream:
        stream.write(name+'='+value+'\n')


def source_config(project_id):
    p=get_project(project_id)
    secret=p['source_key_secret']
    if not re.fullmatch('[A-Z][A-Z0-9_]+',secret):raise ValueError('Invalid central source key reference')
    return {'id':project_id,'repository':p['repository_slug'],'branch':p['branch'],'source_key_secret':secret}


def plan(issue_number=None):
    ids=[p['project_id'] for p in load_manifests() if p['enabled']]
    if issue_number:
        issue=gh('GET',f"repos/{authority()['repository']}/issues/{issue_number}")
        if not managed_issue(issue):raise ValueError('Untrusted resource issue')
        ids=[marker_item(issue)['project_id']]
    return {'include':[source_config(project_id) for project_id in ids]}


def comment_dispatch(event):
    comment=event.get('comment');issue=event.get('issue')
    if not comment or not issue or not managed_issue(issue):return {'status':'IGNORED'}
    if not re.fullmatch(r'/(approve|reject) [0-9a-f]{64}',comment.get('body','').strip()):return {'status':'IGNORED'}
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
    from open_authorization_pr import open_pr
    if issue_number:
        issue=gh('GET',f"repos/{authority()['repository']}/issues/{issue_number}")
        if marker_item(issue)['project_id']!=project_id:raise ValueError('Wrong project for resource PR')
        items=[{'issue':issue_number}]
    else:
        p=project(project_id)
        items=publish(p,p['commit'])
    result=[open_pr(item['issue'],decision=decision) for item in items]
    gh('POST',f"repos/{authority()['repository']}/dispatches",{'event_type':'issue-organization'})
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('action',choices=['plan','source','comment','process','deployment-plan','deployment-request'])
    parser.add_argument('--issue',type=int);parser.add_argument('--project-id');parser.add_argument('--decision',choices=['approve','reject'],default='approve')
    args=parser.parse_args()
    if args.action.startswith('deployment-'):
        import deployment_requests
        entries=deployment_requests.plan()
        if args.action=='deployment-plan':
            result={'include':entries}
            output('enabled',str(bool(entries)).lower())
            output('matrix',json.dumps(result,separators=(',',':')))
        else:
            if len(entries)!=1:raise ValueError('One registered target required')
            result=deployment_requests.process(entries[0])
    elif args.action=='plan':
        result=plan(args.issue)
        output('matrix',json.dumps(result,separators=(',',':')))
    elif args.action=='source':
        # Authorization PRs contain one immutable record per resource/project.
        paths=[p for p in (ROOT/'policies/approvals').rglob('*.json') if p.is_file()]
        changed=subprocess.check_output(['git','-C',str(ROOT),'diff','--no-renames','--name-only',os.environ['BASE'],os.environ['HEAD']],text=True).splitlines()
        selected=[p for p in paths if str(p.relative_to(ROOT)) in changed]
        ids={json.loads(p.read_text())['project_id'] for p in selected}
        if len(ids)!=1:raise ValueError('Short authorization PRs must concern one project')
        result=source_config(ids.pop())
        for key,value in result.items():output(key,value)
    elif args.action=='comment':
        result=comment_dispatch(json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text()))
    else:result=process(args.project_id,args.issue,args.decision)
    print(json.dumps(result,indent=2))
