"""Open a narrow authorization PR using GitHub's verified App commit API.

No local unsigned commits, custom signing identity, automatic merge, consumer
execution or direct provisioning. Existing approvals and open PRs are reused.
"""
import argparse
import json
import os
import subprocess
from pathlib import Path

from approval_registry import approved_decision, proposal, record_path
from request_presentation import yaml_block
from resource_requests import authority, decode_issue, gh, pages, project, risk_notes


def require_current_main(repo):
    base=gh('GET',f'repos/{repo}/git/ref/heads/main')['object']['sha']
    root=Path(__file__).resolve().parents[1]
    local=subprocess.run(['git','-C',str(root),'rev-parse','origin/main'],text=True,capture_output=True,check=False)
    if local.returncode or local.stdout.strip()!=base:
        raise RuntimeError('Administrative snapshot changed; retry with fresh main. No authorization PR created.')
    return base


def close_redundant_prs(repo,marker):
    closed=[]
    for pr in pages(f'repos/{repo}/pulls?state=open'):
        if marker not in (pr.get('body') or ''):continue
        # Already-authorized identical request + no remaining diff. Never close
        # another scope, a changed decision or a PR with outstanding changes.
        if gh('GET',f"repos/{repo}/pulls/{pr['number']}/files?per_page=1"):continue
        gh('POST',f"repos/{repo}/issues/{pr['number']}/comments",{'body':
            'Pedido já autorizado na main protegida e sem diferenças pendentes. PR redundante encerrado automaticamente; a autorização e o histórico mantêm-se.'})
        gh('PATCH',f"repos/{repo}/pulls/{pr['number']}",{'state':'closed'})
        closed.append(pr['number'])
    return closed


def open_pr(issue_number,*,dry_run=False,decision='approve'):
    repo=authority()['repository']
    issue=gh('GET',f'repos/{repo}/issues/{issue_number}')
    item=decode_issue(issue)
    migrated=Path(__file__).resolve().parents[1]/'policies/legacy-approvals.json'
    legacy=json.loads(migrated.read_text()).get('approvals',{}).get(item['request_sha256']) if migrated.exists() else None
    if item['kind']=='security_exception' and legacy and legacy.get('migration_only') and decision=='approve':
        return {'status':'MIGRATED_AUTHORIZATION_PENDING_VERIFICATION','issue':issue_number}
    marker='<!-- resource-authorization '+item['project_id']+':'+item['kind']+':'+item['id']+':'+item['request_sha256']+':'+decision+' -->'
    existing=approved_decision(item)
    if existing and existing['decision']==decision:
        closed=close_redundant_prs(repo,marker) if not dry_run and os.environ.get('GITHUB_ACTIONS')=='true' else []
        return {'status':'ALREADY_AUTHORIZED','pull_request':existing.get('pull_request'),'redundant_prs_closed':closed}
    if existing and existing['decision']=='reject' and decision=='approve':
        return {'status':'REJECTED','pull_request':existing.get('pull_request')}
    record=proposal(item,issue_number,project(item['project_id'])['environment'],decision)
    path=record_path(item)
    for pr in pages(f'repos/{repo}/pulls?state=open'):
        if marker in (pr.get('body') or ''):
            return {'status':'EXISTING_PR','number':pr['number'],'url':pr['html_url']}
    body=(marker+'\n\nRelated request #'+str(issue_number)+'\n\n'
        'This PR authorizes only this immutable resource request. It does not deploy or approve consumer code. '
        'Provisioning runs only after administrator merge and native validation; the issue closes after success.\n\n'
        f"Project: `{item['project_id']}` · Environment: `{record['environment']}`\n\n"
        f"Source: `{item['repository']}` at `{item['commit']}` / `{item['path']}`\n\n"
        +yaml_block(item['request'])+'\n'
        'Resolved artifacts:\n```json\n'+json.dumps(item['bindings'],sort_keys=True,indent=2)+'\n```\n\n'
        'Controls and limitations: '+risk_notes(item)+'\n\n'
        'Validation lane: authorization schema, immutable source/hash and administrative scope only. '
        'Full DAG/runtime/deployment CI is separate. No automatic merge.\n')
    if dry_run:return {'path':path,'record':record,'body':body}
    if os.environ.get('GITHUB_ACTIONS')!='true':
        raise ValueError('Automatic authorization PRs must use the scoped GitHub Actions App token; use --dry-run locally')
    branch='resource-authorization/'+item['project_id']+'/'+item['kind']+'/'+decision+'/'+item['request_sha256'][:12]
    title=decision.title()+' '+item['kind']+' / '+item['id']
    return verified_pr(repo,branch,path,record,title,body,mode='authorization')


def verified_pr(repo,branch,path,record,title,body,*,mode):
    if os.environ.get('GITHUB_ACTIONS')!='true':
        raise ValueError('Scoped GitHub Actions identity required')
    base=require_current_main(repo)
    branch+='-'+base[:8]
    tree=gh('GET',f'repos/{repo}/git/commits/{base}')['tree']['sha']
    content=json.dumps(record,sort_keys=True,indent=2)+'\n'
    blob=gh('POST',f'repos/{repo}/git/blobs',{'content':content,'encoding':'utf-8'})['sha']
    tree=gh('POST',f'repos/{repo}/git/trees',{'base_tree':tree,'tree':[{'path':path,'mode':'100644','type':'blob','sha':blob}]})['sha']
    # No custom author, committer or signature: GitHub verifies App-authenticated bot commits.
    commit=gh('POST',f'repos/{repo}/git/commits',{'message':title,
        'tree':tree,'parents':[base]})
    if not commit.get('verification',{}).get('verified'):
        raise RuntimeError('GitHub did not verify the App commit; no branch or PR published')
    refs=gh('GET',f'repos/{repo}/git/matching-refs/heads/{branch}')
    refs=[ref for ref in refs if ref['ref']=='refs/heads/'+branch]
    if refs:
        existing_commit=gh('GET',f"repos/{repo}/git/commits/{refs[0]['object']['sha']}")
        if (existing_commit['tree']['sha']!=tree or not existing_commit['verification']['verified']
                or [p['sha'] for p in existing_commit['parents']]!=[base]):
            raise ValueError('Authorization branch already exists with different content; do not overwrite')
    else:gh('POST',f'repos/{repo}/git/refs',{'ref':'refs/heads/'+branch,'sha':commit['sha']})
    result=gh('POST',f'repos/{repo}/pulls',{'title':title,
        'body':body,'head':branch,'base':'main','maintainer_can_modify':False})
    # App-created PR events may be suppressed or await workflow approval.
    # Manifest PRs take full validation. Only approvals may use the short lane.
    gh('POST',f'repos/{repo}/actions/workflows/validate.yml/dispatches',
        {'ref':branch,'inputs':{'mode':mode,'base_sha':base}})
    return {'status':'OPENED_PR','number':result['number'],'url':result['html_url']}


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--issue',type=int,required=True)
    parser.add_argument('--dry-run',action='store_true')
    parser.add_argument('--decision',choices=['approve','reject'],default='approve')
    args=parser.parse_args()
    print(json.dumps(open_pr(args.issue,dry_run=args.dry_run,decision=args.decision),indent=2))
