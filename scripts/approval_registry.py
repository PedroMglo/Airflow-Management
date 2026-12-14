"""Resource grants come only from authorization PRs merged into protected main.

Issue comments can request a PR, never directly grant/provision a resource.
The authorization record stores identity/provenance, not a second configuration.
"""
import json
import subprocess
from pathlib import Path

from jsonschema import Draft202012Validator

ROOT=Path(__file__).resolve().parents[1]


class StaleAdministrativeSnapshot(ValueError):
    """The administrative snapshot cannot decide the current authorization."""


def scope(item):
    # Existing unscoped records belong exclusively to conformance.
    return {'conformance':'','development':'dev/','production':'prd/'}[item.get('environment','conformance')]


def record_path(item):
    return 'policies/approvals/'+scope(item)+item['project_id']+'/'+item['kind']+'/'+item['id']+'/'+item['request_sha256']+'.json'


def marker(item, decision):
    key = ':'.join(item[k] for k in ('project_id','kind','id','request_sha256'))
    return '<!-- resource-authorization '+scope(item)+key+':'+decision+' -->'


def proposal(item,issue_number,environment,decision='approve'):
    if item.get('environment','conformance')!=environment:raise ValueError('Authorization environment mismatch')
    if decision not in ['approve','reject']:raise ValueError('Unknown authorization decision')
    return {'contract_version':1,'project_id':item['project_id'],'kind':item['kind'],'id':item['id'],
        'request_sha256':item['request_sha256'],'environment':environment,'issue_number':issue_number,
        'decision':decision,'source':{'repository':item['repository'],'branch':item['branch'],
            'commit_sha':item['commit'],'path':item['path']}}


def approved_decision(item):
    from resource_requests import authority, envelope, fetch_request, gh, project
    repo=authority()['repository']
    branch=gh('GET',f'repos/{repo}/branches/main')
    if not branch.get('protected'):
        return None  # No effective grants from an unprotected administrative source.
    local=subprocess.run(['git','-C',str(ROOT),'rev-parse','origin/main'],text=True,capture_output=True,check=False)
    if local.returncode or local.stdout.strip()!=branch['commit']['sha']:
        # A concurrent merge is not a missing/revoked resource approval. Abort
        # before reconciliation overwrites grants or reopens approved issues.
        raise StaleAdministrativeSnapshot('Administrative source changed; revalidate before deciding resource approval')
    path=record_path(item)
    result=subprocess.run(['git','-C',str(ROOT),'show','origin/main:'+path],text=True,capture_output=True,check=False)
    if result.returncode:return None
    value=json.loads(result.stdout)
    schema=json.loads((ROOT/'contracts/v1/approval.schema.json').read_text())
    if list(Draft202012Validator(schema).iter_errors(value)):raise ValueError('Invalid authorization registry record')
    if any(value.get(key)!=item.get(key) for key in ['project_id','kind','id','request_sha256']):return None
    p=project(item['project_id'],target_environment=item.get('environment','conformance'))
    if value['environment']!=p['environment'] or value['environment']!=item.get('environment','conformance'):return None
    origin=value['source']
    expected_repository=repo if item['kind']=='security_exception' else p['repository_slug']
    expected_branch='main' if item['kind']=='security_exception' else p['branch']
    if origin['repository']!=expected_repository or origin['branch']!=expected_branch:return None
    try:
        requested=fetch_request(p,origin['commit_sha'],origin['path'])
        bound=envelope(p,origin['commit_sha'],origin['path'],requested)
    except (ValueError,OSError,subprocess.SubprocessError):return None
    if any(bound.get(key)!=item.get(key) for key in ['project_id','kind','id','request_sha256']):return None
    commit=subprocess.check_output(['git','-C',str(ROOT),'log','--first-parent','-1','--format=%H','origin/main','--',path],text=True).strip()
    if not commit:return None
    # An edited working tree or a direct push cannot stand in for administrator PR merge.
    pulls=gh('GET',f'repos/{repo}/commits/{commit}/pulls')
    for brief in pulls:
        pr=gh('GET',f"repos/{repo}/pulls/{brief['number']}")
        if pr.get('merge_commit_sha')!=commit:continue
        actor=pr.get('merged_by') or {}
        if not pr.get('merged') or pr['base']['ref']!='main' or actor.get('login') not in authority()['administrators']:continue
        permission=gh('GET',f"repos/{repo}/collaborators/{actor['login']}/permission")['permission']
        if permission!='admin':continue
        return {'decision':value['decision'],'approved_by':actor['login'],'approved_at':pr['merged_at'],
            'request_sha256':value['request_sha256'],'pull_request':pr['number'],'merge_commit':pr['merge_commit_sha'],
            'source':'protected-main-authorization-pr'}
    return None
