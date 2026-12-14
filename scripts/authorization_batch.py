"""Bounded metadata for one data-only approval PR per consumer project."""
import json
import re

from approval_registry import record_path

PREFIX='<!-- resource-authorization-batch '
LEGACY='<!-- resource-authorization '


def marker(project_id):
    if not re.fullmatch(r'[a-z][a-z0-9_-]{2,47}',project_id):raise ValueError('Invalid approval project')
    return PREFIX+project_id+' -->'


def batch_project(body):
    match=re.match(r'^<!-- resource-authorization-batch ([a-z][a-z0-9_-]{2,47}) -->',body or '')
    return match[1] if match else None


def data_only(pr,files,values,repo):
    from validation.approval import validate_record
    if (pr['state']!='open' or pr['user']['login']!='github-actions[bot]'
        or pr['base']['ref']!='main' or pr['base']['repo']['full_name']!=repo
        or pr['head']['repo']['full_name']!=repo
        or not pr['head']['ref'].startswith('resource-authorization/')
        or not files or len(files)!=len(values) or len(files)>200):return False
    if any(f['status'] not in ['added','modified'] or validate_record(v,f['filename']) for f,v in zip(files,values)):
        return False
    ids={v['project_id'] for v in values}
    if len(ids)!=1:return False
    project_id=next(iter(ids))
    if batch_project(pr.get('body'))==project_id:
        return pr['head']['ref']=='resource-authorization/'+project_id+'/pending'
    if len(values)!=1:return False
    value=values[0]
    legacy=LEGACY+':'.join(value[k] for k in ['project_id','kind','id','request_sha256','decision'])+' -->'
    return (pr.get('body') or '').startswith(legacy)


def read_records(repo,files,api):
    import base64
    records=[]
    if not files or len(files)>200:raise ValueError('Expected 1..200 approval records')
    for f in files:
        if (f['status'] not in ['added','modified'] or not f['filename'].startswith('policies/approvals/')
            or f.get('changes',0)>100):raise ValueError('Not bounded approval data')
        blob=api('GET',f"repos/{repo}/git/blobs/{f['sha']}")
        if blob['size']>32768:raise ValueError('Oversized approval record')
        value=json.loads(base64.b64decode(blob['content']))
        if record_path(value)!=f['filename']:raise ValueError('Approval path mismatch')
        records.append(value)
    return records
