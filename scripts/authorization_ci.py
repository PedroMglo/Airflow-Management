"""Maintain native CI for the manager's data-only administrative PRs.

Approving a workflow run is not approving its resource or merging its PR.
Only reviewed-main code runs here; consumer code is never downloaded/executed.
"""
import argparse
import base64
import json
import re
import subprocess
import time

from authorization_batch import data_only, read_records
from deployments import project_binding, validate_manifest
from proposal_publisher import NATIVE_BOT, managed_proposal
from resource_requests import authority, gh, pages


def eligible(pr,files,value,repo):
    # Keep the legacy single-record interface for existing callers.
    return data_only(pr,files,[value],repo)


def deployment_data_only(pr,files,repo,api):
    return deployment_manifest(pr,files,repo,api) is not None


def deployment_manifest(pr,files,repo,api):
    """Admit CI for one registered manifest, never approve its deployment."""
    if (pr['state']!='open' or not managed_proposal(pr)
        or pr['base']['ref']!='main' or pr['base']['repo']['full_name']!=repo
        or not pr['head'].get('repo') or pr['head']['repo']['full_name']!=repo
        or len(files)!=1):return None
    branch=re.fullmatch(r'deployment/(development|production)/([a-z][a-z0-9-]{2,47})/([0-9a-f]{64})-([0-9a-f]{8})',pr['head']['ref'])
    if not branch:return None
    env,project,digest,_=branch.groups()
    folder={'development':'dev','production':'prd'}[env]
    file=files[0]
    if (file['filename']!=f'projects/{folder}/{project}.json'
        or file['status'] not in ['added','modified'] or file.get('changes',0)>100):return None
    if not re.match(re.escape(f'<!-- platform-deployment {project} {env} {digest} -->')+r'\n\nRefs #[1-9][0-9]* ',pr.get('body') or ''):
        return None
    blob=api('GET',f"repos/{repo}/git/blobs/{file['sha']}")
    if blob.get('encoding')!='base64' or blob['size']>32768:return None
    try:
        value=json.loads(base64.b64decode(blob['content']))
        validate_manifest(value)
        if value['project_id']!=project or value['environment']!=env or value['enabled'] is not True:return None
        project_binding(value)
    except (ValueError,TypeError,KeyError):return None
    return value


def deployment_request_for(pr,files,repo,api):
    """Resolve one canonical issue from a data-only deployment proposal."""
    from deployment_requests import decode_deployment_request, merge_only_request

    proposed = deployment_manifest(pr,files,repo,api)
    if proposed is None:
        return None
    match = re.match(r'^<!-- platform-deployment [^\n]+ -->\n\nRefs #([1-9][0-9]*) ', pr['body'])
    number = int(match[1])
    issue = api('GET', f'repos/{repo}/issues/{number}')
    manifest,previous,marker,digest = decode_deployment_request(issue, allow_merge_only=True)
    if issue['number'] != number or proposed != manifest or not pr['body'].startswith(marker):
        return None
    merge_only = merge_only_request(manifest,previous,digest)
    if merge_only and not pr['body'].startswith(f"{marker}\n\nRefs #{number} · merge-only/v1\n"):
        return None
    return issue, manifest, previous, digest, merge_only


def current_manifest_parent(main, path):
    # Use the same first-parent history rule as verify_promotion, not
    # the REST commits list (which can include the proposal's side branch).
    return subprocess.check_output(
        ['git','log','--first-parent','-1','--format=%H',main,'--',path],text=True,
    ).strip() or 'initial'


def pending_deployment_provenance(pr,files,repo,main,api):
    """Admit CI against the current administrative parent without granting authorization."""
    from deployment_requests import (
        approval,
        candidate_key,
        candidate_passed,
        closed_before,
    )

    try:
        request = deployment_request_for(pr,files,repo,api)
        if request is None:
            return False
        issue,manifest,previous,digest,merge_only = request
        if issue.get('state') != 'open' or previous != current_manifest_parent(main,files[0]['filename']):
            return False
        if merge_only:
            if closed_before(repo,issue['number'],api=api) or closed_before(repo,pr['number'],api=api):
                return False
            commit = api('GET',f"repos/{repo}/git/commits/{pr['head']['sha']}")
            return (commit.get('verification',{}).get('verified') is True
                    and candidate_passed(repo,issue['number'],candidate_key(manifest,main),api=api))
        decision = approval('repos/'+repo,issue,digest)
        return bool(decision and decision['decision']=='approve')
    except (ValueError,TypeError,KeyError,AttributeError,IndexError,subprocess.CalledProcessError):
        return False


def close_superseded_deployment(pr,files,repo,main):
    """Close an obsolete proposal after the rollout job recorded supersession."""
    from deployment_requests import SUPERSEDED_LABEL

    prefix = f'repos/{repo}'
    path = f"{prefix}/pulls/{pr['number']}"
    current = gh('GET',prefix+'/branches/main')
    if not current.get('protected') or current['commit']['sha'] != main:
        return False
    fresh = gh('GET',path)
    if (fresh['head']['sha'], fresh['head']['ref']) != (pr['head']['sha'], pr['head']['ref']):
        return False
    try:
        request = deployment_request_for(fresh,files,repo,gh)
        if request is None:
            return False
        issue,_,previous,_,merge_only = request
        if (not merge_only or issue.get('state') != 'closed' or issue.get('state_reason') != 'not_planned'
            or SUPERSEDED_LABEL not in {label['name'] for label in issue.get('labels', [])}
            or previous == current_manifest_parent(main,files[0]['filename'])):
            return False
    except (ValueError,TypeError,KeyError,AttributeError,IndexError,subprocess.CalledProcessError):
        return False
    gh('PATCH',path,{'state':'closed'})
    return True


def check_deployment_pr(branch,head):
    repo=authority()['repository'];prefix=f'repos/{repo}'
    current=gh('GET',prefix+'/branches/main')
    if not current.get('protected'):raise ValueError('Protected administrative main required')
    main=current['commit']['sha']
    matches=[p for p in pages(prefix+'/pulls?state=open&base=main')
             if p['head']['ref']==branch and p['head']['sha']==head
             and (p['head'].get('repo') or {}).get('full_name')==repo]
    if len(matches)!=1:raise ValueError('Expected one current internal deployment PR')
    comparison=gh('GET',prefix+'/compare/'+main+'...'+head)
    if comparison['merge_base_commit']['sha']!=main:
        raise ValueError('Deployment PR must incorporate current protected main')
    files = comparison['files']
    if not pending_deployment_provenance(matches[0],files,repo,main,gh):
        raise ValueError('Deployment PR has stale, missing or rejected provenance')
    entry = subprocess.check_output(['git', 'ls-tree', head, '--', files[0]['filename']], text=True)
    if not entry.startswith('100644 blob '+files[0]['sha']+'\t'):
        raise ValueError('Expected the exact regular manifest blob')
    if gh('GET',prefix+'/branches/main')['commit']['sha']!=main:
        raise ValueError('Main changed during deployment verification; rerun checks')
    return {'status':'PASS','pull_request':matches[0]['number'],'head':head,'base':main}


def admitted(pr,comparison,repo,main=None):
    try:
        files=comparison['files']
        if pr['head']['ref'].startswith('deployment/'):
            return (pending_deployment_provenance(pr,files,repo,main,gh) if main is not None
                    else deployment_data_only(pr,files,repo,gh))
        return data_only(pr,files,read_records(repo,files,gh),repo)
    except (ValueError,TypeError,KeyError):return False


def successful_dispatched_validation(run,pr,repo):
    """Only a real completed run of the reviewed workflow can supply evidence."""
    number=run.get('id')
    return (type(number) is int and number>0
        and run.get('event')=='workflow_dispatch' and run.get('status')=='completed'
        and run.get('conclusion')=='success'
        and run.get('path')=='.github/workflows/validate.yml'
        and run.get('head_sha')==pr['head']['sha']
        and run.get('head_branch')==pr['head']['ref']
        and (run.get('head_repository') or {}).get('full_name')==repo
        and (run.get('actor') or {}).get('login')=='github-actions[bot]'
        and run.get('html_url')==f'https://github.com/{repo}/actions/runs/{number}')


def report_dispatched_validation(pr,comparison,repo,main,runs):
    """Report actual CI via native status when no PR run exists to approve.

    workflow_dispatch job checks are not eligible required PR checks. A
    commit status reports their observed result; it never creates a test PASS.
    Only trusted-main admission has statuses:write, not the tested branch.
    """
    if any(run.get('event')=='pull_request' for run in runs):return None
    run=next((r for r in runs if successful_dispatched_validation(r,pr,repo)),None)
    if run is None:return None
    prefix='repos/'+repo;head=pr['head']['sha']
    statuses=gh('GET',prefix+'/commits/'+head+'/statuses')
    if any(s.get('context')=='platform-required' and s.get('state')=='success'
           and s.get('target_url')==run['html_url']
           and (s.get('creator') or {}).get('login')=='github-actions[bot]' for s in statuses):return None
    current=gh('GET',prefix+'/branches/main')
    fresh=gh('GET',prefix+f"/pulls/{pr['number']}")
    if (not current.get('protected') or current['commit']['sha']!=main
        or fresh['head']['sha']!=head or fresh['head']['ref']!=pr['head']['ref']
        or not admitted(fresh,comparison,repo,main)):return None
    gh('POST',prefix+'/statuses/'+head,{'state':'success','context':'platform-required',
        'description':'Reviewed administrative proposal: native CI passed',
        'target_url':run['html_url']})
    return {'pull_request':pr['number'],'head':head,'run_id':run['id'],'status':'NATIVE_CI_STATUS_REPORTED'}


def maintain_proposal(pr,repo,main):
    prefix=f'repos/{repo}';results=[]
    head=pr['head']['sha']
    # Compare immutable Git objects, never a mutable PR files response.
    comparison=gh('GET',prefix+'/compare/'+main+'...'+head)
    if not admitted(pr,comparison,repo,main):
        if pr['head']['ref'].startswith('deployment/') and close_superseded_deployment(pr,comparison.get('files', []),repo,main):
            results.append({'pull_request':pr['number'],'status':'SUPERSEDED_PROPOSAL_CLOSED'})
        return results
    if comparison['merge_base_commit']['sha']!=main:
        gh('PUT',prefix+f"/pulls/{pr['number']}/update-branch",{'expected_head_sha':head})
        results.append({'pull_request':pr['number'],'status':'BRANCH_UPDATE_REQUESTED'})
        # update-branch is asynchronous. GITHUB_TOKEN writes may suppress
        # follow-up events; do not wait for a scheduled reconciliation.
        for attempt in range(5):
            candidate=gh('GET',prefix+f"/pulls/{pr['number']}")
            if candidate['head']['sha']!=head:
                pr=candidate;head=pr['head']['sha'];break
            if attempt<4:time.sleep(1)
        else:return results
        comparison=gh('GET',prefix+'/compare/'+main+'...'+head)
        current=gh('GET',prefix+'/branches/main')
        if (not current.get('protected') or current['commit']['sha']!=main
            or comparison['merge_base_commit']['sha']!=main or not admitted(pr,comparison,repo,main)):return results
    runs=gh('GET',prefix+'/actions/workflows/validate.yml/runs?head_sha='+head)['workflow_runs']
    runs=[run for run in runs if run['head_sha']==head and run['path']=='.github/workflows/validate.yml']
    for run in runs:
        actor=run.get('actor') or {}
        if (run.get('event')=='pull_request' and run['conclusion']=='action_required'
            and (actor.get('login')==NATIVE_BOT or
                 (actor.get('login')==pr['user']['login'] and managed_proposal({'user':actor})))):
            # The diff contains bounded, schema-checked JSON records. The
            # immutable workflow/code is inherited from protected main.
            gh('POST',prefix+f"/actions/runs/{run['id']}/approve")
            results.append({'pull_request':pr['number'],'run_id':run['id'],'status':'DATA_ONLY_CI_APPROVED'})
    report=report_dispatched_validation(pr,comparison,repo,main,runs)
    if report:results.append(report)
    if not runs:
        # Dispatch is an official exception to GITHUB_TOKEN event
        # suppression. Reuse the existing CI lane; no reviews or grants.
        gh('POST',prefix+'/actions/workflows/validate.yml/dispatches',
            {'ref':pr['head']['ref'],'inputs':{'mode':'validate','base_sha':main}})
        results.append({'pull_request':pr['number'],'head':head,'status':'DATA_ONLY_CI_DISPATCHED'})
    return results


def reconcile():
    repo=authority()['repository'];prefix=f'repos/{repo}'
    branch=gh('GET',prefix+'/branches/main')
    if not branch.get('protected'):raise ValueError('Protected administrative main required')
    main=branch['commit']['sha'];results=[]
    for pr in pages(prefix+'/pulls?state=open'):
        if not managed_proposal(pr) or not pr['head']['ref'].startswith(('resource-authorization/','deployment/')):
            continue
        try:results.extend(maintain_proposal(pr,repo,main))
        except (OSError,ValueError,RuntimeError,KeyError,subprocess.SubprocessError) as exc:
            # A conflicting/ambiguous proposal never starves independent scopes.
            # Reads on the next native run determine whether any write completed.
            result={'pull_request':pr['number'],'status':'NOT_VERIFIED','reason':type(exc).__name__}
            if hasattr(exc,'code'):result['http_status']=exc.code
            results.append(result)
    return results


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--check-deployment-branch');parser.add_argument('--head')
    args=parser.parse_args()
    result=check_deployment_pr(args.check_deployment_branch,args.head) if args.check_deployment_branch else reconcile()
    print(json.dumps(result,indent=2))
