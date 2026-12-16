"""Resource grants come only from authorization PRs merged into protected main.

Issue comments can request a PR, never directly grant/provision a resource.
The authorization record stores identity/provenance, not a second configuration.
"""
import base64
import json
import os
import subprocess
from functools import lru_cache
from pathlib import Path

from jsonschema import Draft202012Validator

ROOT=Path(__file__).resolve().parents[1]


class StaleAdministrativeSnapshot(ValueError):
    """The administrative snapshot cannot decide the current authorization."""


@lru_cache(maxsize=32)
def require_approval_snapshot(snapshot, latest):
    """Keep a validated release pinned across strictly additive approvals only.

    New records never become grants in this transaction: readers use snapshot.
    Revocation, code, manifest, policy and any existing-record changes abort.
    Git objects make a successful check of this immutable pair reusable.
    """
    if snapshot==latest:return
    from resource_requests import authority
    git=['git','-C',str(ROOT)]
    found=subprocess.run([*git,'cat-file','-e',latest+'^{commit}'],capture_output=True,check=False)
    if found.returncode:
        # Fetch objects only, without checking out code or persisting credentials.
        env=dict(os.environ)
        token=env.get('GH_TOKEN')
        if token:
            credential=base64.b64encode(('x-access-token:'+token).encode()).decode()
            env.update(GIT_CONFIG_COUNT='1',GIT_CONFIG_KEY_0='http.https://github.com/.extraheader',
                       GIT_CONFIG_VALUE_0='AUTHORIZATION: basic '+credential)
        try:
            subprocess.run([*git,'fetch','--no-tags','--no-recurse-submodules',
                'https://github.com/'+authority()['repository']+'.git',latest],
                env=env,capture_output=True,check=True,timeout=60)
        except (OSError,subprocess.SubprocessError) as exc:
            raise StaleAdministrativeSnapshot('Unable to verify newer administrative objects') from exc
    if subprocess.run([*git,'merge-base','--is-ancestor',snapshot,latest],capture_output=True,check=False).returncode:
        raise StaleAdministrativeSnapshot('Administrative snapshot is not published main history')
    changes=subprocess.check_output([*git,'diff','--name-status','--no-renames',snapshot,latest],text=True).splitlines()
    if not changes or len(changes)>200:
        raise StaleAdministrativeSnapshot('Administrative changes require a fresh release')
    validator=Draft202012Validator(json.loads((ROOT/'contracts/v1/approval.schema.json').read_text()))
    for row in changes:
        fields=row.split('\t')
        if len(fields)!=2 or fields[0]!='A' or not fields[1].startswith('policies/approvals/') or not fields[1].endswith('.json'):
            raise StaleAdministrativeSnapshot('Administrative code, policy or existing grants changed')
        path=fields[1]
        metadata=subprocess.check_output([*git,'ls-tree','-l',latest,'--',path],text=True).split('\t',1)[0].split()
        if len(metadata)!=4 or metadata[:2]!=['100644','blob'] or int(metadata[3])>32768:
            raise StaleAdministrativeSnapshot('Additional authorization must be bounded regular JSON')
        try:
            from deployments import _unique_mapping
            value=json.loads(subprocess.check_output([*git,'show',latest+':'+path],text=True),object_pairs_hook=_unique_mapping)
            if list(validator.iter_errors(value)) or value['decision']!='approve' or record_path(value)!=path:
                raise ValueError('Not an additive approval')
        except (ValueError,TypeError,KeyError):
            raise StaleAdministrativeSnapshot('New administrative record is not an additive approval') from None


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


@lru_cache(maxsize=256)
def merged_pull_requests(repo, commit):
    """Reuse historical merge metadata across records from the same commit."""
    from resource_requests import gh

    merged = []
    for brief in gh('GET', f'repos/{repo}/commits/{commit}/pulls'):
        pr = gh('GET', f"repos/{repo}/pulls/{brief['number']}")
        if pr.get('merged') and pr.get('merge_commit_sha') == commit and pr['base']['ref'] == 'main':
            merged.append(pr)
    return tuple(merged)


def approved_decision(item):
    from resource_requests import authority, envelope, fetch_request, gh, project
    repo=authority()['repository']
    branch=gh('GET',f'repos/{repo}/branches/main')
    if not branch.get('protected'):
        return None  # No effective grants from an unprotected administrative source.
    local=subprocess.run(['git','-C',str(ROOT),'rev-parse','HEAD'],text=True,capture_output=True,check=False)
    if local.returncode:raise StaleAdministrativeSnapshot('Missing administrative snapshot')
    snapshot=local.stdout.strip()
    require_approval_snapshot(snapshot,branch['commit']['sha'])
    path=record_path(item)
    result=subprocess.run(['git','-C',str(ROOT),'show',snapshot+':'+path],text=True,capture_output=True,check=False)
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
    commit=subprocess.check_output(['git','-C',str(ROOT),'log','--first-parent','-1','--format=%H',snapshot,'--',path],text=True).strip()
    if not commit:return None
    # An edited working tree or a direct push cannot stand in for administrator PR merge.
    for pr in merged_pull_requests(repo,commit):
        actor=pr.get('merged_by') or {}
        if actor.get('login') not in authority()['administrators']:continue
        permission=gh('GET',f"repos/{repo}/collaborators/{actor['login']}/permission")['permission']
        if permission!='admin':continue
        return {'decision':value['decision'],'approved_by':actor['login'],'approved_at':pr['merged_at'],
            'request_sha256':value['request_sha256'],'pull_request':pr['number'],'merge_commit':pr['merge_commit_sha'],
            'source':'protected-main-authorization-pr'}
    return None
