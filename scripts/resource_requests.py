"""One fixed GitHub Issues approval lifecycle for five resource contract types.

Data-only source discovery. No consumer imports, command evaluation or service.
"""
import argparse
import hashlib
import html
import json
import os
import re
import subprocess
import sys
import time
from http.client import IncompleteRead, RemoteDisconnected
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import yaml
from platform_environment import scoped_policy
from request_presentation import read_yaml_block, yaml_block

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from validation.connections import canonical
from validation.governance import (
    DEPENDENCY_AUDIT_EVIDENCE,
    EXPIRED_SECURITY_EXCEPTION,
    FOLDERS,
    bindings,
    fingerprint,
    identity,
    load,
    resolve_security_bindings,
    validate,
)

MARKER='<!-- airflow-resource-v1 '
LEGACY_MARKER='<!-- airflow-connection-v1 '
END=' -->'
DISPLAY_VERSION=5
CONDITIONAL_ADMIN_READ = re.compile(r'repos/[^/]+/[^/]+/(?:branches/main|collaborators/[^/]+/permission)')
_conditional_admin_responses = {}
_api_counts = {'rest_reads':0,'rest_mutations':0,'graphql_reads':0,'graphql_mutations':0,'retries':0,'not_modified':0}


def api_metrics():
    """Process-local transport counts only, without credentials or payloads."""
    return dict(_api_counts)


def count_api(method,endpoint,payload,attempt=0):
    if endpoint=='graphql':
        mutation=(payload or {}).get('query','').lstrip().startswith('mutation')
        key='graphql_mutations' if mutation else 'graphql_reads'
    else:key='rest_reads' if method=='GET' else 'rest_mutations'
    _api_counts[key]+=1
    if attempt:_api_counts['retries']+=1


def api_failure_kind(error):
    """Classify native rate failures without returning API bodies or payloads."""
    if not isinstance(error,HTTPError):return 'TRANSPORT_UNCONFIRMED'
    headers=error.headers or {}
    if error.code==429 or (error.code==403 and headers.get('x-ratelimit-remaining')=='0'):
        return 'RATE_LIMIT'
    if error.code==403:
        if headers.get('retry-after','').isdigit():return 'RATE_LIMIT'
        try:
            raw=error.read(32769)
            value=json.loads(raw) if raw and len(raw)<=32768 else {}
            message=value.get('message','')
            if isinstance(message,str) and message.startswith((
                'You have exceeded a secondary rate limit',
                'You have triggered an abuse detection mechanism',
                'was submitted too quickly',
            )):return 'SECONDARY_RATE_LIMIT'
        except (OSError,ValueError,TypeError,AttributeError):pass
        return 'FORBIDDEN'
    return 'API_FAILURE'


def read_retry_delay(error,attempt):
    """Honor bounded native backoff; permission failures are never rate limits."""
    if isinstance(error,HTTPError):
        headers=error.headers or {}
        if error.code in (403,429):
            retry=headers.get('retry-after','')
            reset=headers.get('x-ratelimit-reset','')
            if retry.isdigit():return max(1,int(retry))
            if headers.get('x-ratelimit-remaining')=='0' and reset.isdigit():
                return max(1,int(reset)-int(time.time())+1)
            return 2**(attempt+1) if error.code==429 else None
        if error.code not in (500,502,503,504):return None
    return 2**attempt

def gh(method, endpoint, payload=None, *, token=None):
    token = os.environ.get('GH_TOKEN') if token is None else token
    if token:
        headers = {'Authorization': 'Bearer ' + token, 'Accept': 'application/vnd.github+json',
                   'X-GitHub-Api-Version': '2022-11-28', 'Content-Type': 'application/json'}
        cache_key = None
        cached = None
        if method == 'GET' and payload is None and CONDITIONAL_ADMIN_READ.fullmatch(endpoint):
            cache_key = (hashlib.sha256(token.encode()).digest(), endpoint)
            cached = _conditional_admin_responses.get(cache_key)
            if cached:
                headers['If-None-Match'] = cached[0]
        request = Request('https://api.github.com/'+endpoint,
                          data=json.dumps(payload).encode() if payload is not None else None,
                          method=method, headers=headers)
        # A transient read failure must not be interpreted as missing authority.
        # Retry only idempotent GETs, never a possibly completed mutation.
        for attempt in range(3):
            count_api(method,endpoint,payload,attempt)
            try:
                with urlopen(request,timeout=30) as response:
                    raw=response.read()
                    result = json.loads(raw) if raw else None
                    if cache_key is not None:
                        etag = response.headers.get('ETag')
                        _conditional_admin_responses.pop(cache_key, None)
                        if etag and len(_conditional_admin_responses) < 128:
                            _conditional_admin_responses[cache_key] = (etag, raw)
                return result
            except (
                HTTPError, URLError, IncompleteRead, RemoteDisconnected, TimeoutError, ConnectionError
            ) as exc:
                # GitHub must revalidate access and the representation on every read.
                if isinstance(exc, HTTPError) and exc.code == 304 and cached:
                    _api_counts['not_modified']+=1
                    exc.close()
                    return json.loads(cached[1]) if cached[1] else None
                if isinstance(exc, HTTPError) and exc.code in (403, 429):
                    headers = exc.headers or {}
                    rate = [f'{name}={headers[name]}' for name in
                            ('x-ratelimit-remaining', 'x-ratelimit-reset', 'retry-after')
                            if re.fullmatch(r'[0-9]{1,20}', headers.get(name, ''))]
                    if rate:
                        note='GitHub API response headers: ' + ', '.join(rate)
                        if note not in getattr(exc,'__notes__',[]):exc.add_note(note)
                if method != 'GET' or attempt == 2:
                    raise
                delay=read_retry_delay(exc,attempt)
                # Longer resets recover through the existing periodic workflow;
                # never hold a mutation lock or spin until quota is exhausted.
                if delay is None or delay>30:raise
                exc.close() if isinstance(exc,HTTPError) else None
                time.sleep(delay)
    command = ['gh', 'api', '--method', method, endpoint]
    count_api(method,endpoint,payload)
    if payload is not None:
        command += ['--input', '-']
    result = subprocess.run(command, input=json.dumps(payload) if payload is not None else None,
                            text=True, capture_output=True, check=False)
    if result.returncode:
        # Never include bodies or API error content which may reflect secrets.
        raise RuntimeError('GitHub API request failed: '+method+' '+endpoint.split('?')[0])
    return json.loads(result.stdout) if result.stdout.strip() else None


def authority(target_environment=None):
    return scoped_policy(json.loads((ROOT/'policies/resource-authority.json').read_text()),target_environment)


def project(project_id,*,target_environment=None):
    from deployments import get_project
    return get_project(project_id,target_environment=target_environment)



def source(p, arguments):
    """Read immutable Git objects; no consumer code, hooks or provider plugins run."""
    root = os.environ.get('RESOURCE_SOURCE_REPOSITORY') or os.environ.get('CONNECTION_SOURCE_REPOSITORY')
    if not root:
        raise ValueError('CONNECTION_SOURCE_REPOSITORY must identify the authorized Git checkout')
    def run(args):
        return subprocess.run(['git','-C',root,*args],text=True,capture_output=True,check=True).stdout
    url = run(['remote','get-url','origin']).strip()
    allowed = ['git@github.com:'+p['repository_slug']+'.git',
               'https://github.com/'+p['repository_slug']+'.git',
               'https://github.com/'+p['repository_slug']]
    if url not in allowed:
        raise ValueError('Source checkout remote differs from authorized repository')
    return run(arguments)


def pages(endpoint, *, api=None):
    api = api or gh
    page = 1
    while True:
        values = api('GET', endpoint+('&' if '?' in endpoint else '?')+f'per_page=100&page={page}')
        yield from values
        if len(values) < 100:
            break
        page += 1


def legacy_body(item):
    # All request fields are required to be non-sensitive; passwords are always null.
    value = item['request']
    return (LEGACY_MARKER+canonical(item)+END+'\n\n'
            f"Connection request: `{value['connection']['conn_id']}`\n\n"
            f"Project: `{item['project_id']}`\nRepository: `{item['repository']}`\n"
            f"Branch: `{item['branch']}`\nCommit: `{item['commit']}`\n"
            f"Path: `{item['path']}`\nRequest SHA256: `{item['request_sha256']}`\n\n"
            'Dependent DAGs: '+', '.join('`'+d+'`' for d in value['request']['required_by'])+'\n\n'
            '```yaml\n'+yaml.safe_dump(value, sort_keys=True)+'```\n\n'
            'An authorized repository administrator must comment exactly:\n\n'
            f"`/approve {item['request_sha256']}`\n\n"
            'Approval authorizes only this immutable request content, not project code or DB privileges. '
            'Changes require a new request. Missing credentials or failed connectivity remain pending.\n')



def kind_for_path(path):
    if re.fullmatch(r'airflow/connections/[a-z][a-z0-9_]+\.yml',path):return 'connection'
    for folder,kind in FOLDERS.items():
        if re.fullmatch(r'airflow/contracts/'+folder+r'/[a-z][a-z0-9_-]+\.yml',path):return kind
    if re.fullmatch(r'policies/security-exceptions/[a-z][a-z0-9_-]+\.yml',path):return 'security_exception'
    raise ValueError('Unrecognized contract path')


def git_file(p,commit,path):
    if not re.fullmatch('[0-9a-f]{40}',commit):raise ValueError('Full immutable source commit required')
    metadata=source(p,['ls-tree','-l',commit,'--',path]).split('\t',1)[0].split()
    if len(metadata)!=4 or metadata[0]!='100644' or int(metadata[3])>1048576:
        raise ValueError('Expected regular immutable source file <=1MiB')
    return source(p,['show',commit+':'+path]).encode()


def manager_file(commit,path):
    if not re.fullmatch('[0-9a-f]{40}',commit):raise ValueError('Immutable manager commit required')
    allowed=['policies/resource-authority.json','policies/runtime-images.json',
             'docs/evidence/CASA-CANDIDATE-READINESS.json']
    if (path not in allowed and not re.fullmatch(r'policies/security-exceptions/[a-z][a-z0-9_-]+\.yml',path)
            and not DEPENDENCY_AUDIT_EVIDENCE.fullmatch(path)):
        raise ValueError('Unauthorized administrative source path')
    command=['git','-C',str(ROOT)]
    if subprocess.run([*command,'merge-base','--is-ancestor',commit,'origin/main'],capture_output=True,check=False).returncode:
        raise ValueError('Security requests must come from published manager main')
    metadata=subprocess.check_output([*command,'ls-tree','-l',commit,'--',path],text=True).split('\t',1)[0].split()
    if len(metadata)!=4 or metadata[0]!='100644' or int(metadata[3])>1048576:
        raise ValueError('Expected regular immutable manager file')
    return subprocess.check_output([*command,'show',commit+':'+path])


def security_bindings(p,commit,value):
    # Bind the exception to the immutable consumer Runtime Contract, never the
    # execution profile's historical default image. Profiles govern trust and
    # capacity; they do not choose a candidate's dependency graph.
    runtime_id=value['security_exception']['runtime_id']
    manifest=load(git_file(p,p['commit'],'airflow/project.yml'))
    # The registration's legacy default is not the selected immutable runtime.
    if manifest['resources']['runtime']!=runtime_id:
        raise ValueError('Exception runtime differs from selected project runtime')
    path='airflow/contracts/runtimes/'+runtime_id+'.yml'
    runtime=fetch_request(p,p['commit'],path)
    resolved=bindings('runtime',runtime,lambda f:git_file(p,p['commit'],f))
    image=runtime['runtime']['image']
    audited=json.loads(manager_file(commit,'policies/runtime-images.json'))['images'].get(image)
    if not audited or resolved['dependencies_sha256'] not in audited.get(
            'dependency_locks_sha256',[audited.get('dependencies_sha256')]):
        raise ValueError('Exception requires the exact audited image and dependency lock')
    return resolve_security_bindings(
        value,{runtime_id:{'image':image,**resolved}},lambda path:manager_file(commit,path),audit=audited,
    )



class ExpiredSecurityException(ValueError):
    """The manager exception is valid apart from its expiry."""


def fetch_request(p,commit,path):
    kind=kind_for_path(path)
    content=manager_file(commit,path) if kind=='security_exception' else git_file(p,commit,path)
    if len(content)>32768:raise ValueError('Contract exceeds32KiB')
    value=load(content.decode())
    errors=validate(kind,value,Path(path).name,p['id'],manager=kind=='security_exception')
    if kind=='security_exception' and errors==[EXPIRED_SECURITY_EXCEPTION]:
        raise ExpiredSecurityException(EXPIRED_SECURITY_EXCEPTION)
    if errors:raise ValueError('; '.join(errors))
    return value


def envelope(p,commit,path,value,*,resolved=None):
    kind=kind_for_path(path)
    resolved=resolved if resolved is not None else (security_bindings(p,commit,value) if kind=='security_exception' else bindings(kind,value,lambda f:git_file(p,commit,f),administrative=authority(p.get('environment'))))
    environment=p.get('environment','conformance')
    if kind=='security_exception' and value['security_exception']['environment']!=environment:
        raise ValueError('Security exception environment mismatch')
    return {**({'environment':environment} if environment!='conformance' else {}),
        'kind':kind,'id':identity(kind,value),'project_id':p['id'],
        'repository':authority()['repository'] if kind=='security_exception' else p['repository_slug'],
        'branch':'main' if kind=='security_exception' else p['branch'],'commit':commit,'path':path,
        'request_sha256':fingerprint(kind,value,resolved),'request':value,'bindings':resolved}



def normalized(item):
    if 'kind' in item:return item
    return item|{'kind':'connection','id':item['request']['connection']['conn_id'],'bindings':{}}


def risk_notes(item):
    kind=item['kind']
    notes={'connection':'Credentials resolve only from the approved Secrets Backend; connectivity does not isolate arbitrary code.',
        'runtime':'Only immutable audited images/locks can be activated; runtime drift blocks execution.',
        'resource':'CPU/RAM scope is the execution container. Shared workers have aggregate limits, never exclusive per-project reservations.',
        'access':'Approval requires effective network/storage controls. Unenforceable access remains pending or isolated preview only.',
        'security_exception':'Temporary exact artifact/runtime/environment scope. Expiry/rejection blocks new execution; resources/data are not deleted.'}
    return notes[kind]


def body_v1(item):
    if 'kind' not in item:return legacy_body(item)
    value=item['request']
    effective=dict(value[item['kind']])
    if item['kind']=='connection':
        effective['implied_network_access']={'host':effective['host'],'port':effective['port'],'protocol':'tcp'}
    # Differences are captured in the immutable envelope, not recomputed on comment handling.
    text=(MARKER+canonical(item)+END+'\n\n'
        f"Resource request: **{item['kind']} / {item['id']}**\n\n"
        f"Project: `{item['project_id']}`\nRepository: `{item['repository']}`\nBranch: `{item['branch']}`\n"
        f"Commit: `{item['commit']}`\nPath: `{item['path']}`\nRequest SHA256: `{item['request_sha256']}`\n\n"
        'Dependent DAGs: '+', '.join('`'+d+'`' for d in value['request']['required_by'])+'\n\n'
        'Configuration requested (all fields):\n```yaml\n'+yaml.safe_dump(value,sort_keys=True)+'```\n\n'
        'Effective configuration and resolved artifacts:\n```json\n'+json.dumps({'configuration':effective,'bindings':item.get('bindings',{})},sort_keys=True,indent=2)+'\n```\n\n'
        'Differences from last authorized content:\n```json\n'+json.dumps(item.get('differences',{'before':None,'after':effective}),sort_keys=True,indent=2)+'\n```\n\n'
        'Risks and enforcement: '+risk_notes(item)+'\n\n'
        f"Approve: `/approve {item['request_sha256']}`\n\nReject or revoke: `/reject {item['request_sha256']}`\n\n"
        'Only an unedited comment by an authorized human repository administrator is valid. '
        'Closing an issue is not approval. Approval of a resource does not approve consumer code.\n')
    return text


def body_expanded(item):
    if item.get('display_version')!=2:return body_v1(item)
    contract=item['request']
    text=(MARKER+canonical(item)+END+'\n\n'
        f"Pedido: **{item['kind']} / {item['id']}**\n\n"
        f"Projeto: `{item['project_id']}` · Repositório: `{item['repository']}` · Branch: `{item['branch']}`\n\n"
        f"Commit: `{item['commit']}`\nFicheiro: `{item['path']}`\nHash do pedido: `{item['request_sha256']}`\n\n"
        'DAGs dependentes: '+', '.join('`'+d+'`' for d in contract['request']['required_by'])+'\n\n'
        '**Contrato proposto**\n```yaml\n'+yaml.safe_dump(contract,sort_keys=False)+'```\n\n')
    resolved=item.get('bindings',{})
    if resolved:
        text+='**Valores adicionais resolvidos pelo manager**\n\n'
        for field,value in resolved.items():
            text+='- '+html.escape(field)+': <code>'+html.escape(json.dumps(value,sort_keys=True))+'</code>\n'
        text+='\n'
    if item['kind']=='connection':
        c=contract['connection']
        text+=f"Acesso de rede incluído neste pedido: TCP para `{c['host']}:{c['port']}`.\n\n"
    difference=item.get('differences',{})
    before=difference.get('before');after=difference.get('after',contract[item['kind']])
    text+='**Alterações**\n\n'
    if before is None:text+='Novo recurso; ainda sem configuração aprovada anterior.\n\n'
    else:
        changed=[key for key in sorted(set(before)|set(after)) if before.get(key)!=after.get(key)]
        if not changed:text+='Sem alterações à configuração aprovada.\n\n'
        else:
            text+='| Campo | Anterior | Proposto |\n|---|---|---|\n'
            def cell(value):return '<code>'+html.escape(json.dumps(value,ensure_ascii=False)).replace('|','&#124;')+'</code>'
            for key in changed:text+='| '+html.escape(key)+' | '+cell(before.get(key))+' | '+cell(after.get(key))+' |\n'
            text+='\n'
    text+='**Riscos e controlos:** '+risk_notes(item)+'\n\n'
    text+=f"Aprovar: `/approve {item['request_sha256']}`\n\nRejeitar ou revogar: `/reject {item['request_sha256']}`\n\n"
    text+='Aprovação apenas por administrador autorizado, para este conteúdo imutável. Fechar o issue não equivale a aprovar. O contrato de origem está no Git; este issue é gerado automaticamente.\n'
    return text


def body_v4(item):
    if item.get('display_version')!=4:return body_expanded(item)
    # The issue shows only the source contract. Provenance is minimal hidden
    # metadata; resolved artifacts/differences/risks belong to the approval PR.
    descriptor={key:value for key,value in item.items() if key not in ['request','differences']}
    return MARKER+canonical(descriptor)+END+'\n\n```yaml\n'+yaml.safe_dump(item['request'],sort_keys=True)+'```\n'


def body(item):
    if item.get('display_version')!=DISPLAY_VERSION:return body_v4(item)
    descriptor={key:value for key,value in item.items() if key!='request'}
    # JSON escapes preserve metadata values while preventing HTML comment escape.
    metadata=canonical(descriptor).replace('<',r'\u003c').replace('>',r'\u003e').replace('&',r'\u0026')
    return MARKER+metadata+END+'\n\n'+yaml_block(item['request'])


def marker_item(issue):
    raw=issue.get('body') or ''
    marker=next((m for m in [MARKER,LEGACY_MARKER] if raw.startswith(m)),None)
    if marker is None:raise ValueError('Not a resource request issue')
    value=json.loads(raw[len(marker):raw.index(END)])
    if value.get('display_version') in [2,4,DISPLAY_VERSION]:
        block=(read_yaml_block(raw[raw.index(END)+len(END)+2:])
               if value.get('display_version')==DISPLAY_VERSION else raw.split('```yaml\n',1)[1].split('```',1)[0])
        requested=load(block)
        if 'request' in value and value['request']!=requested:
            raise ValueError('Displayed contract differs from immutable metadata')
        value['request']=requested
    if raw!=body(value):raise ValueError('Issue integrity check failed')
    return value


def decode_issue(issue, *, effective_project=None):
    if 'number' in issue and not managed_issue(issue):
        raise ValueError('Untrusted resource request author')
    original=marker_item(issue)
    item=normalized(original)
    p=project(item['project_id'],target_environment=item.get('environment','conformance'))
    if effective_project is not None:
        # A retained release may use a different runtime from the desired SHA.
        # Only the administrative reconciler supplies this immutable export;
        # source identity/environment must still match the current registration.
        if any(effective_project.get(key)!=p.get(key) for key in ['id','repository_slug','branch','environment']):
            raise ValueError('Effective request source differs from registered project')
        p=effective_project
    repository=authority()['repository'] if item['kind']=='security_exception' else p['repository_slug']
    branch='main' if item['kind']=='security_exception' else p['branch']
    if item.get('environment','conformance')!=p.get('environment','conformance'):
        raise ValueError('Unauthorized request environment')
    if item['repository']!=repository or item['branch']!=branch:
        raise ValueError('Unauthorized request repository/branch')
    value=fetch_request(p,item['commit'],item['path'])
    resolved=security_bindings(p,item['commit'],value) if item['kind']=='security_exception' else bindings(item['kind'],value,lambda f:git_file(p,item['commit'],f),administrative=authority(p.get('environment')))
    if value!=item['request'] or resolved!=item['bindings'] or fingerprint(item['kind'],value,resolved)!=item['request_sha256']:
        raise ValueError('Immutable source/bindings differ from issue')
    return item



def find_issue(item, inventory=None):
    item=normalized(item)
    administrators=authority()['administrators']
    for issue in inventory if inventory is not None else issue_inventory():
        if not managed_issue(issue,administrators):continue
        raw=issue.get('body') or ''
        if not any(raw.startswith(m) for m in [MARKER,LEGACY_MARKER]):continue
        existing=normalized(marker_item(issue))
        if existing.get('environment','conformance')!=item.get('environment','conformance'):continue
        if all(existing.get(k)==item.get(k) for k in ['kind','id','project_id','repository','branch','request_sha256']):
            return issue
    return None



def find_pending_issue(item, inventory=None):
    # Wording/localization updates can reuse an unapproved request issue. A
    # previously authorized immutable request is never rewritten by this path.
    from approval_registry import approved_decision
    administrators=authority()['administrators']
    for issue in inventory if inventory is not None else pages(f"repos/{authority()['repository']}/issues?state=open"):
        if not managed_issue(issue,administrators) or issue['state']!='open':continue
        raw=issue.get('body') or ''
        if 'pull_request' in issue or not any(raw.startswith(m) for m in [MARKER,LEGACY_MARKER]):continue
        previous=normalized(marker_item(issue))
        if previous.get('environment','conformance')!=item.get('environment','conformance'):continue
        def technical_scope(value):
            contract=json.loads(json.dumps(value['request']))
            contract['request'].pop('justification',None)
            return contract,value.get('bindings',{})
        if (all(previous.get(k)==item.get(k) for k in ['kind','id','project_id','repository','branch'])
            and technical_scope(previous)==technical_scope(item) and approved_decision(previous) is None):
            return issue
    return None



def decision_comment(issue,item,comments,permission,*,suffix=''):
    for comment in reversed(comments):
        match=re.fullmatch(r'/(approve|reject)'+re.escape(suffix)+r' ([0-9a-f]{64})',comment['body'].strip())
        if not match or match[2]!=item['request_sha256']:continue
        user=comment['user']
        if user.get('type')!='User' or user['login'] not in authority()['administrators']:continue
        if comment.get('created_at')!=comment.get('updated_at') or permission(user['login'])!='admin':continue
        return {'decision':match[1],'approved_by':user['login'],'comment_id':comment['id'],
            'request_sha256':item['request_sha256'],'approved_at':comment['created_at']}
    return None



def approved_comment(issue,item,comments,permission):
    record=decision_comment(issue,item,comments,permission)
    return record if record and record['decision']=='approve' else None


def decision(issue,item):
    # The administrator's merged authorization PR is the only effective grant.
    # /approve on an issue requests a PR; it never provisions resources directly.
    from approval_registry import approved_decision
    return approved_decision(item)


def approval(issue,item):
    record=decision(issue,item)
    return record if record and record['decision']=='approve' else None


def ensure_native_dependencies(repo,number,resources,*,api=None,paginate=None):
    """Add only missing native edges; preserve manual edges and read back writes."""
    api=api or gh;paginate=paginate or pages
    resources=list(resources)
    if not resources:return
    path=f'repos/{repo}/issues/{number}/dependencies/blocked_by'
    existing={v['id'] for v in paginate(path)}
    added=set()
    for resource in resources:
        if resource['id'] not in existing:
            api('POST',path,{'issue_id':resource['id']})
            existing.add(resource['id']);added.add(resource['id'])
    if added and not added<={v['id'] for v in paginate(path)}:
        raise RuntimeError('Native dependency readback did not converge')


def link_discovered_resources(p,commit,items,inventory):
    """Trace desired contracts before rollout prerequisites can block rendering.

    Discovery is immutable Git data, not a grant or effective resource receipt.
    Reuse the canonical same-hash request across source commits, as find_issue
    already does; never infer dependencies from free-form references or labels.
    """
    from deployment_requests import decode_deployment_request
    if commit!=p.get('commit'):return
    resources=[issue for item in items if (issue:=find_issue(item,inventory))]
    if not resources:return
    expected={'project_id':p['id'],'environment':p.get('environment','conformance'),'repository':p['repository_slug'],
              'branch':p['branch'],'commit_sha':commit}
    repo=authority()['repository']
    for issue in inventory:
        if not (issue.get('body') or '').startswith('<!-- platform-deployment '):continue
        try:
            manifest,_,_,_=decode_deployment_request(issue,allow_merge_only=True,allow_failed=True)
        except (ValueError,TypeError,KeyError):continue
        if any(manifest[k]!=v for k,v in expected.items()):continue
        fresh=gh('GET',f"repos/{repo}/issues/{issue['number']}")
        current,_,_,_=decode_deployment_request(fresh,allow_merge_only=True,allow_failed=True)
        if current!=manifest or fresh['body']!=issue['body']:
            raise ValueError('Deployment dependency request changed during discovery')
        ensure_native_dependencies(repo,issue['number'],resources)


def publish(p,commit):
    if not re.fullmatch('[0-9a-f]{40}',commit):raise ValueError('Full immutable source commit required')
    if commit not in source(p,['rev-list','origin/'+p['branch']]).splitlines():
        raise ValueError('Commit must belong to authorized branch')
    tree=source(p,['ls-tree','-r','--name-only',commit,'--','airflow/contracts/','airflow/connections/']).splitlines()
    found={}
    for path in tree:
        if path.endswith('/.gitkeep'):continue
        value=fetch_request(p,commit,path)
        item=envelope(p,commit,path,value)
        key=(item['kind'],item['id'])
        if key in found:
            if found[key]['request_sha256']!=item['request_sha256']:raise ValueError('Conflicting contract aliases')
            continue
        found[key]=item
    # Administrative exceptions originate only from published manager main.
    manager_commit=subprocess.check_output(['git','-C',str(ROOT),'rev-parse','origin/main'],text=True).strip()
    manager_paths=subprocess.check_output(['git','-C',str(ROOT),'ls-tree','-r','--name-only',manager_commit,'--','policies/security-exceptions/'],text=True).splitlines()
    selected_runtime=None
    for path in manager_paths:
        if path.endswith('/.gitkeep'):continue
        value=load(manager_file(manager_commit,path).decode())
        if value.get('request',{}).get('project_id')!=p['id']:continue
        if value['security_exception']['environment']!=p['environment']:continue
        # Keep older exceptions for the installed worker and rollback. Only the
        # selected immutable runtime participates in new request discovery.
        if selected_runtime is None:
            selected_runtime=load(git_file(p,p['commit'],'airflow/project.yml'))['resources']['runtime']
        if value['security_exception']['runtime_id']!=selected_runtime:continue
        try:
            value=fetch_request(p,manager_commit,path)
        except ExpiredSecurityException:
            # An expired approval remains invalid without blocking other requests.
            continue
        item=envelope(p,manager_commit,path,value)
        found[(item['kind'],item['id'])]=item
    result=[]
    inventory=issue_inventory() if found else []
    for item in found.values():
        scan=subprocess.run(['gitleaks','stdin','--redact','--no-banner'],input=canonical(item),text=True,capture_output=True,check=False)
        if scan.returncode:raise ValueError('Secret scan failed; contract must not be published')
        catalog=ROOT/'policies/catalogs'/(item['kind']+'.json')
        before=json.loads(catalog.read_text()).get('resources',{}).get(item['project_id']+':'+item['id'],{}) if catalog.exists() else {}
        item['differences']={'before':before.get('configuration'),'after':item['request'][item['kind']]}
        item['display_version']=DISPLAY_VERSION
        issue=find_issue(item,inventory)
        if issue is None:issue=find_pending_issue(item,inventory)
        title=f"[{item['kind']}] {p['id']} / {item['id']} / {item['request_sha256'][:12]}"
        if item.get('environment'):title+=' / '+item['environment']
        if issue is None:
            issue=gh('POST',f"repos/{authority()['repository']}/issues",{'title':title,'body':body(item)})
        elif marker_item(issue)['request_sha256']!=item['request_sha256']:
            # Path-only migration preserves original hash, issue and prior decisions.
            issue=gh('PATCH',f"repos/{authority()['repository']}/issues/{issue['number']}",{'title':title,'body':body(item)})
        elif issue.get('state')=='open' and marker_item(issue).get('display_version')!=DISPLAY_VERSION:
            # Presentation-only migration retains the original commit/path and
            # every authorized value; never substitute the latest source here.
            previous=decode_issue(issue)
            issue=gh('PATCH',f"repos/{authority()['repository']}/issues/{issue['number']}",
                     {'body':body(previous|{'display_version':DISPLAY_VERSION})})
        result.append({'kind':item['kind'],'id':item['id'],'issue':issue['number'],'request_sha256':item['request_sha256'],'url':issue['html_url']})
        # Include newly created/updated requests in this round's shared inventory.
        inventory=[v for v in inventory if v['number']!=issue['number']]+[issue]
    link_discovered_resources(p,commit,found.values(),inventory)
    return result





def managed_issue(issue, administrators=None):
    if administrators is None:administrators=authority()['administrators']
    return 'pull_request' not in issue and issue.get('user',{}).get('login') in ('github-actions[bot]',*administrators)



def issue_inventory():
    return list(pages(f"repos/{authority()['repository']}/issues?state=all"))



RESOURCE_STATES = {
    "PENDING_APPROVAL": "Awaiting approval",
    "PENDING_CREDENTIALS": "Awaiting credentials",
    "PENDING_PROVISIONING": "Provisioning",
    "PENDING_RUNTIME_DEPLOYMENT": "Awaiting rollout",
    "PENDING_RESOURCE_DEPLOYMENT": "Awaiting rollout",
    "PENDING_ACCESS_DEPLOYMENT": "Awaiting rollout",
    "PENDING_CONNECTIVITY": "Blocked",
    "PENDING_WORKER_BACKEND": "Blocked",
    "PENDING_NETWORK_POLICY": "Blocked",
    "PENDING_PROVIDER": "Blocked",
    "PENDING_CONTROL": "Blocked",
    "PENDING_POSTGRES_AUTHORITY": "Blocked",
    "PENDING_AUDIT": "Blocked",
    "PENDING_SECURITY": "Blocked",
    "PROVISION_FAILED": "Failed",
    "DRIFT": "Failed",
    "EXPIRED": "Expired",
    "REVOKED": "Revoked",
    "REJECTED": "Rejected",
    "VERIFIED": "Ready",
}



if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--project-id',required=True)
    parser.add_argument('--commit',required=True)
    args=parser.parse_args()
    print(json.dumps(publish(project(args.project_id),args.commit),indent=2))
