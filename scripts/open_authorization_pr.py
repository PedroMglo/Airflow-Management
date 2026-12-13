"""Open a narrow authorization PR using GitHub's verified App commit API.

No local unsigned commits, custom signing identity, automatic merge, consumer
execution or direct provisioning. Existing approvals and open PRs are reused.
"""
import argparse
import json
import os
from pathlib import Path

import yaml
from approval_registry import approved_decision, proposal, record_path
from resource_requests import authority, decode_issue, gh, pages, project, risk_notes


def open_pr(issue_number,*,dry_run=False,decision='approve'):
    repo=authority()['repository']
    issue=gh('GET',f'repos/{repo}/issues/{issue_number}')
    item=decode_issue(issue)
    migrated=Path(__file__).resolve().parents[1]/'policies/legacy-approvals.json'
    legacy=json.loads(migrated.read_text()).get('approvals',{}).get(item['request_sha256']) if migrated.exists() else None
    if item['kind']=='security_exception' and legacy and legacy.get('migration_only') and decision=='approve':
        return {'status':'MIGRATED_AUTHORIZATION_PENDING_VERIFICATION','issue':issue_number}
    existing=approved_decision(item)
    if existing and existing['decision']==decision:
        return {'status':'ALREADY_AUTHORIZED','pull_request':existing.get('pull_request')}
    if existing and existing['decision']=='reject' and decision=='approve':
        return {'status':'REJECTED','pull_request':existing.get('pull_request')}
    record=proposal(item,issue_number,project(item['project_id'])['environment'],decision)
    path=record_path(item)
    marker='<!-- resource-authorization '+item['project_id']+':'+item['kind']+':'+item['id']+':'+item['request_sha256']+':'+decision+' -->'
    for pr in pages(f'repos/{repo}/pulls?state=open'):
        if marker in (pr.get('body') or ''):
            return {'status':'EXISTING_PR','number':pr['number'],'url':pr['html_url']}
    body=(marker+'\n\nRelated request #'+str(issue_number)+'\n\n'
        'This PR authorizes only this immutable resource request. It does not deploy or approve consumer code. '
        'Provisioning runs only after administrator merge and native validation; the issue closes after success.\n\n'
        f"Project: `{item['project_id']}` · Environment: `{record['environment']}`\n\n"
        f"Source: `{item['repository']}` at `{item['commit']}` / `{item['path']}`\n\n"
        '```yaml\n'+yaml.safe_dump(item['request'],sort_keys=True,allow_unicode=True)+'```\n\n'
        'Resolved artifacts:\n```json\n'+json.dumps(item['bindings'],sort_keys=True,indent=2)+'\n```\n\n'
        'Controls and limitations: '+risk_notes(item)+'\n\n'
        'Validation lane: authorization schema, immutable source/hash and administrative scope only. '
        'Full DAG/runtime/deployment CI is separate. No automatic merge.\n')
    if dry_run:return {'path':path,'record':record,'body':body}
    if os.environ.get('GITHUB_ACTIONS')!='true':
        raise ValueError('Automatic authorization PRs must use the scoped GitHub Actions App token; use --dry-run locally')
    base=gh('GET',f'repos/{repo}/git/ref/heads/main')['object']['sha']
    tree=gh('GET',f'repos/{repo}/git/commits/{base}')['tree']['sha']
    content=json.dumps(record,sort_keys=True,indent=2)+'\n'
    blob=gh('POST',f'repos/{repo}/git/blobs',{'content':content,'encoding':'utf-8'})['sha']
    tree=gh('POST',f'repos/{repo}/git/trees',{'base_tree':tree,'tree':[{'path':path,'mode':'100644','type':'blob','sha':blob}]})['sha']
    # No custom author, committer or signature: GitHub verifies App-authenticated bot commits.
    commit=gh('POST',f'repos/{repo}/git/commits',{'message':decision+' '+item['kind']+' '+item['id'],
        'tree':tree,'parents':[base]})
    if not commit.get('verification',{}).get('verified'):
        raise RuntimeError('GitHub did not verify the App commit; no branch or PR published')
    branch='resource-authorization/'+item['project_id']+'/'+item['kind']+'/'+decision+'/'+item['request_sha256'][:12]+'-'+base[:8]
    refs=gh('GET',f'repos/{repo}/git/matching-refs/heads/{branch}')
    if refs:
        existing_commit=gh('GET',f"repos/{repo}/git/commits/{refs[0]['object']['sha']}")
        if existing_commit['tree']['sha']!=tree:
            raise ValueError('Authorization branch already exists with different content; do not overwrite')
    else:gh('POST',f'repos/{repo}/git/refs',{'ref':'refs/heads/'+branch,'sha':commit['sha']})
    result=gh('POST',f'repos/{repo}/pulls',{'title':decision.title()+' '+item['kind']+' / '+item['id'],
        'body':body,'head':branch,'base':'main','maintainer_can_modify':False})
    # App-created PR events may be suppressed or await workflow approval.
    # Explicit native dispatch runs only the data-only fast validation lane.
    gh('POST',f'repos/{repo}/actions/workflows/validate.yml/dispatches',
        {'ref':branch,'inputs':{'mode':'authorization','base_sha':base}})
    return {'status':'OPENED_PR','number':result['number'],'url':result['html_url']}


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--issue',type=int,required=True)
    parser.add_argument('--dry-run',action='store_true')
    parser.add_argument('--decision',choices=['approve','reject'],default='approve')
    args=parser.parse_args()
    print(json.dumps(open_pr(args.issue,dry_run=args.dry_run,decision=args.decision),indent=2))
