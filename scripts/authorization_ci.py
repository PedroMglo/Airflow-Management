"""Maintain native CI for the manager's data-only administrative PRs.

Approving a workflow run is not approving its resource or merging its PR.
Only reviewed-main code runs here; consumer code is never downloaded/executed.
"""
import base64
import json
import re

from authorization_batch import data_only, read_records
from deployments import project_binding, validate_manifest
from resource_requests import authority, gh, pages


def eligible(pr,files,value,repo):
    # Keep the legacy single-record interface for existing callers.
    return data_only(pr,files,[value],repo)


def deployment_data_only(pr,files,repo,api):
    """Admit CI for one registered manifest, never approve its deployment."""
    if (pr['state']!='open' or pr['user']['login']!='github-actions[bot]'
        or pr['base']['ref']!='main' or pr['base']['repo']['full_name']!=repo
        or not pr['head'].get('repo') or pr['head']['repo']['full_name']!=repo
        or len(files)!=1):return False
    branch=re.fullmatch(r'deployment/(development|production)/([a-z][a-z0-9-]{2,47})/([0-9a-f]{64})-([0-9a-f]{8})',pr['head']['ref'])
    if not branch:return False
    env,project,digest,_=branch.groups()
    folder={'development':'dev','production':'prd'}[env]
    file=files[0]
    if (file['filename']!=f'projects/{folder}/{project}.json'
        or file['status'] not in ['added','modified'] or file.get('changes',0)>100):return False
    if not re.match(re.escape(f'<!-- platform-deployment {project} {env} {digest} -->')+r'\n\nRefs #[1-9][0-9]* ',pr.get('body') or ''):
        return False
    blob=api('GET',f"repos/{repo}/git/blobs/{file['sha']}")
    if blob.get('encoding')!='base64' or blob['size']>32768:return False
    try:
        value=json.loads(base64.b64decode(blob['content']))
        validate_manifest(value)
        if value['project_id']!=project or value['environment']!=env or value['enabled'] is not True:return False
        project_binding(value)
    except (ValueError,TypeError,KeyError):return False
    return True


def reconcile():
    repo=authority()['repository'];prefix=f'repos/{repo}'
    branch=gh('GET',prefix+'/branches/main')
    if not branch.get('protected'):raise ValueError('Protected administrative main required')
    main=branch['commit']['sha'];results=[]
    for pr in pages(prefix+'/pulls?state=open'):
        if pr['user']['login']!='github-actions[bot]' or not pr['head']['ref'].startswith(('resource-authorization/','deployment/')):
            continue
        head=pr['head']['sha']
        # Compare immutable Git objects, never a mutable PR files response.
        comparison=gh('GET',prefix+'/compare/'+main+'...'+head)
        files=comparison['files']
        if pr['head']['ref'].startswith('deployment/'):
            if not deployment_data_only(pr,files,repo,gh):continue
        else:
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
