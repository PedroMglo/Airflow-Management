"""Maintain native CI for the manager's data-only authorization PRs.

Approving a workflow run is not approving its resource or merging its PR.
Only reviewed-main code runs here; consumer code is never downloaded/executed.
"""
import json

from authorization_batch import data_only, read_records
from resource_requests import authority, gh, pages


def eligible(pr,files,value,repo):
    # Keep the legacy single-record interface for existing callers.
    return data_only(pr,files,[value],repo)


def reconcile():
    repo=authority()['repository'];prefix=f'repos/{repo}'
    branch=gh('GET',prefix+'/branches/main')
    if not branch.get('protected'):raise ValueError('Protected administrative main required')
    main=branch['commit']['sha'];results=[]
    for pr in pages(prefix+'/pulls?state=open'):
        if pr['user']['login']!='github-actions[bot]' or not pr['head']['ref'].startswith('resource-authorization/'):
            continue
        head=pr['head']['sha']
        # Compare immutable Git objects, never a mutable PR files response.
        comparison=gh('GET',prefix+'/compare/'+main+'...'+head)
        files=comparison['files']
        try:values=read_records(repo,files,gh)
        except (ValueError,KeyError):continue
        if not data_only(pr,files,values,repo):continue
        if comparison['merge_base_commit']['sha']!=main:
            gh('PUT',prefix+f"/pulls/{pr['number']}/update-branch",{'expected_head_sha':head})
            results.append({'pull_request':pr['number'],'status':'BRANCH_UPDATE_REQUESTED'})
            continue
        runs=gh('GET',prefix+'/actions/workflows/validate.yml/runs?event=pull_request&head_sha='+head)['workflow_runs']
        for run in runs:
            if (run['head_sha']==head and run['conclusion']=='action_required'
                and run['actor']['login']=='github-actions[bot]'
                and run['path']=='.github/workflows/validate.yml'):
                # The diff contains bounded, schema-checked JSON records. The
                # immutable workflow/code is inherited from protected main.
                gh('POST',prefix+f"/actions/runs/{run['id']}/approve")
                results.append({'pull_request':pr['number'],'run_id':run['id'],'status':'DATA_ONLY_CI_APPROVED'})
    return results


if __name__=='__main__':print(json.dumps(reconcile(),indent=2))
