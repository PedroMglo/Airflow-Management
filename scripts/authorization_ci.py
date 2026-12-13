"""Maintain native CI for the manager's data-only authorization PRs.

Approving a workflow run is not approving its resource or merging its PR.
Only reviewed-main code runs here; consumer code is never downloaded/executed.
"""
import base64
import json
import subprocess

from approval_registry import marker
from resource_requests import ROOT, authority, gh, pages

from validation.approval import validate_record


def eligible(pr,files,value,repo):
    if (pr['state']!='open' or pr['user']['login']!='github-actions[bot]'
        or pr['base']['ref']!='main' or pr['base']['repo']['full_name']!=repo
        or (pr['head'].get('repo') or {}).get('full_name')!=repo
        or not pr['head']['ref'].startswith('resource-authorization/')):
        return False
    if len(files)!=1 or files[0]['status'] not in ['added','modified']:
        return False
    if validate_record(value,files[0]['filename']):return False
    return (pr.get('body') or '').startswith(marker(value,value['decision']))


def reconcile():
    repo=authority()['repository'];prefix=f'repos/{repo}'
    branch=gh('GET',prefix+'/branches/main')
    if not branch.get('protected'):raise ValueError('Protected administrative main required')
    main=branch['commit']['sha'];results=[]
    if subprocess.check_output(['git','-C',str(ROOT),'rev-parse','HEAD'],text=True).strip()!=main:
        raise ValueError('Main changed before CI maintenance')
    for pr in pages(prefix+'/pulls?state=open'):
        if pr['user']['login']!='github-actions[bot]' or not pr['head']['ref'].startswith('resource-authorization/'):
            continue
        head=pr['head']['sha']
        # Compare immutable Git objects, never a mutable PR files response.
        comparison=gh('GET',prefix+'/compare/'+main+'...'+head)
        files=comparison['files']
        if (len(files)!=1 or files[0]['status'] not in ['added','modified']
            or not files[0]['filename'].startswith('policies/approvals/') or files[0].get('changes',0)>100):
            continue
        blob=gh('GET',prefix+'/git/blobs/'+files[0]['sha'])
        if blob['size']>32768:continue
        value=json.loads(base64.b64decode(blob['content']))
        if not eligible(pr,files,value,repo):continue
        if gh('GET',prefix+'/git/ref/heads/main')['object']['sha']!=main:
            raise ValueError('Main changed during CI maintenance')
        if comparison['merge_base_commit']['sha']!=main:
            gh('PUT',prefix+f"/pulls/{pr['number']}/update-branch",{'expected_head_sha':head})
            results.append({'pull_request':pr['number'],'status':'BRANCH_UPDATE_REQUESTED'})
            continue
        runs=gh('GET',prefix+'/actions/workflows/validate.yml/runs?event=pull_request&head_sha='+head)['workflow_runs']
        for run in runs:
            if (run['head_sha']==head and run['conclusion']=='action_required'
                and run['actor']['login']=='github-actions[bot]'
                and run['path']=='.github/workflows/validate.yml'):
                # The sole diff is a bounded, schema-checked JSON record. The
                # immutable workflow/code is inherited from protected main.
                gh('POST',prefix+f"/actions/runs/{run['id']}/approve")
                results.append({'pull_request':pr['number'],'run_id':run['id'],'status':'DATA_ONLY_CI_APPROVED'})
    return results


if __name__=='__main__':print(json.dumps(reconcile(),indent=2))
