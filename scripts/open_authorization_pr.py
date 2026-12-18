"""Reconcile a rolling, signed, data-only approval PR per consumer project.

The PR proposes immutable grants, never merges, provisions or executes consumers.
"""
import argparse
import json
import os
import subprocess
from pathlib import Path

from approval_registry import (
    StaleAdministrativeSnapshot,
    approved_decision,
    proposal,
    record_path,
    scope,
)
from authorization_batch import (
    batch_scope,
    data_only,
    marker,
    read_records,
)
from proposal_publisher import (
    NATIVE_BOT,
    create_proposal,
    managed_proposal,
    publication_token,
)
from request_presentation import yaml_block
from resource_requests import (
    LEGACY_MARKER,
    MARKER,
    authority,
    decode_issue,
    envelope,
    fetch_request,
    gh,
    managed_issue,
    marker_item,
    normalized,
    pages,
    project,
    risk_notes,
    source,
)


def require_current_main(repo):
    base=gh('GET',f'repos/{repo}/git/ref/heads/main')['object']['sha']
    root=Path(__file__).resolve().parents[1]
    local=subprocess.run(['git','-C',str(root),'rev-parse','HEAD'],text=True,capture_output=True,check=False)
    if local.returncode or local.stdout.strip()!=base:
        raise StaleAdministrativeSnapshot('Administrative snapshot changed; retry with fresh main. No authorization PR created.')
    return base


def close_redundant_prs(repo,marker):
    closed=[]
    for pr in pages(f'repos/{repo}/pulls?state=open'):
        if marker not in (pr.get('body') or ''):continue
        if gh('GET',f"repos/{repo}/pulls/{pr['number']}/files?per_page=1"):continue
        gh('POST',f"repos/{repo}/issues/{pr['number']}/comments",{'body':
            'Pedido já autorizado na main protegida e sem diferenças pendentes. PR redundante encerrado automaticamente; a autorização e o histórico mantêm-se.'})
        gh('PATCH',f"repos/{repo}/pulls/{pr['number']}",{'state':'closed'})
        closed.append(pr['number'])
    return closed


def request_at(item,p,commit):
    """Match one declared contract at an immutable revision, including legacy aliases."""
    paths=[item['path']]
    if item['kind']=='connection':
        paths.append(item['path'].replace('airflow/connections/','airflow/contracts/connections/')
            if item['path'].startswith('airflow/connections/') else item['path'].replace('airflow/contracts/connections/','airflow/connections/'))
    for path in paths:
        try:
            value=fetch_request(p,commit,path)
            current=envelope(p,commit,path,value)
        except (ValueError,subprocess.CalledProcessError):continue
        if current['request_sha256']==item['request_sha256']:return True
    return False


def approval_revisions(p):
    head = source(p,['rev-parse','origin/'+p['branch']]).strip()
    desired = p['commit'] if p['enabled'] else head
    if desired != head:
        try:
            source(p,['merge-base','--is-ancestor',desired,head])
        except subprocess.CalledProcessError as error:
            if error.returncode != 1:
                raise
            desired = head
    return desired, head


def request_priority(item,p,revisions):
    if item['kind']=='security_exception':
        commit = subprocess.check_output(['git','rev-parse','origin/main'],text=True).strip()
        return 0 if request_at(item,p,commit) else None
    for priority,commit in enumerate(dict.fromkeys(revisions)):
        if request_at(item,p,commit):
            return priority
    return None


def source_request_hashes(p,commit):
    """Complete, validated immutable source inventory; errors never mean absence."""
    found={}
    for path in source(p,['ls-tree','-r','--name-only',commit,'--','airflow/contracts/','airflow/connections/']).splitlines():
        if path.endswith('/.gitkeep'):continue
        item=envelope(p,commit,path,fetch_request(p,commit,path))
        key=(item['kind'],item['id'])
        if key in found and found[key]!=item['request_sha256']:
            raise ValueError('Conflicting source contract aliases')
        found[key]=item['request_sha256']
    return found


def retire_unapproved_history(p):
    """Retire only never-authorized, obsolete requests with a real current replacement.

    A desired manifest still using the old hash, an authorization PR, incomplete
    Git evidence or a historical grant all prevent this administrative closure.
    """
    if os.environ.get('GITHUB_ACTIONS')!='true':return []
    repo=authority()['repository'];prefix=f'repos/{repo}'
    base=require_current_main(repo)
    approval_branch='resource-authorization/'+scope({'environment':p['environment']})+p['id']+'/'
    if any((pr.get('head') or {}).get('ref','').startswith(approval_branch)
           for pr in pages(prefix+'/pulls?state=open')):return []
    head=source(p,['rev-parse','origin/'+p['branch']]).strip()
    current=source_request_hashes(p,head)
    desired=source_request_hashes(p,p['commit']) if p['commit']!=head else current
    inventory=[]
    for issue in pages(prefix+'/issues?state=all'):
        if not managed_issue(issue) or not (issue.get('body') or '').startswith((MARKER,LEGACY_MARKER)):continue
        item=normalized(marker_item(issue))
        if (item['project_id']!=p['id'] or item.get('environment','conformance')!=p['environment']
            or item.get('repository')!=p['repository_slug'] or item.get('branch')!=p['branch']
            or item['kind']=='security_exception'):continue
        inventory.append((issue,item))
    closed=[];label='request-lifecycle:superseded'
    root=Path(__file__).resolve().parents[1]
    for issue,item in inventory:
        key=(item['kind'],item['id']);digest=item['request_sha256'];replacement=current.get(key)
        if issue['state']!='open' or not replacement or replacement==digest or desired.get(key)==digest:continue
        candidates=[(v,w) for v,w in inventory if (w['kind'],w['id'])==key
                    and w['request_sha256']==replacement]
        if len(candidates)!=1:continue
        newer,new_item=candidates[0]
        if newer['number']<=issue['number']:continue
        # The grant registry is the authority. Never retire a previously granted
        # (or rejected) hash here, including one subsequently removed from main.
        if subprocess.check_output(['git','-C',str(root),'log','--format=%H',base,'--',record_path(item)],text=True).strip():continue
        try:
            decode_issue(issue);decode_issue(newer)
            source(p,['merge-base','--is-ancestor',item['commit'],head])
        except (ValueError,OSError,subprocess.CalledProcessError):continue
        if new_item['request_sha256']!=replacement:continue
        if require_current_main(repo)!=base:raise RuntimeError('Main changed; retry historical reconciliation')
        if any((pr.get('head') or {}).get('ref','').startswith(approval_branch)
               for pr in pages(prefix+'/pulls?state=open')):break
        path=prefix+'/issues/'+str(issue['number'])
        fresh=gh('GET',path)
        if fresh['state']!='open' or fresh['body']!=issue['body'] or not managed_issue(fresh):continue
        if not any(v['name']==label for v in pages(prefix+'/labels')):
            gh('POST',prefix+'/labels',{'name':label,'color':'8250df','description':'Pedido histórico substituído'})
        gh('POST',path+'/labels',{'labels':[label]})
        gh('POST',path+'/comments',{'body':f"Pedido sem autorização histórica, substituído por #{newer['number']} na origem atual e ausente do manifesto desejado. Encerramento administrativo, não verificação ou revogação de recurso."})
        gh('PATCH',path,{'state':'closed','state_reason':'not_planned'})
        closed.append(issue['number'])
    return closed


def pending_requests(project_id,issue_number=None,decision='approve'):
    repo=authority()['repository'];p=project(project_id);found={}
    revisions = approval_revisions(p)
    for issue in pages(f'repos/{repo}/issues?state=all'):
        if not managed_issue(issue) or not (issue.get('body') or '').startswith((MARKER,LEGACY_MARKER)):continue
        descriptor=normalized(marker_item(issue))
        if (descriptor['project_id']!=project_id or descriptor.get('environment','conformance')!=p['environment']
            or (descriptor['kind']!='security_exception' and
                (descriptor['repository']!=p['repository_slug'] or descriptor['branch']!=p['branch']))):continue
        # Older issues remain in history even when an unrelated artifact or
        # exception can no longer be decoded under the current policy.
        priority=request_priority(descriptor,p,revisions)
        if priority is None:continue
        item=decode_issue(issue)
        existing=approved_decision(item)
        if existing:continue  # Approved-but-unprovisioned is not a new approval.
        migrated=Path(__file__).resolve().parents[1]/'policies/legacy-approvals.json'
        legacy=json.loads(migrated.read_text()).get('approvals',{}).get(item['request_sha256']) if migrated.exists() else None
        if item['kind']=='security_exception' and legacy and legacy.get('migration_only'):continue
        key=(item['kind'],item['id'],priority)
        if key in found and found[key]['item']['request_sha256']!=item['request_sha256']:
            raise ValueError('Conflicting current requests; refuse ambiguous batch')
        if key not in found or issue['number']<found[key]['issue']:
            found[key]={'item':item,'issue':issue['number'],'decision':'approve','state':issue['state']}
    # Prefer the desired deployment for each resource. Keep discovery for
    # candidate-only resources and for a new hash after the desired decision.
    entries={}
    for key in sorted(found):
        entries.setdefault(key[:2],found[key])
    proposals={record_path(entry['item']):entry for entry in entries.values()}
    if issue_number:
        issue=gh('GET',f'repos/{repo}/issues/{issue_number}');item=decode_issue(issue)
        if item['project_id']!=project_id or item.get('environment','conformance')!=p['environment']:
            raise ValueError('Wrong project/environment for approval batch')
        existing=approved_decision(item)
        if not existing or existing['decision']!=decision:
            if decision=='approve' and existing and existing['decision']=='reject':
                raise ValueError('Explicitly rejected request cannot be auto-approved')
            if decision=='approve' and request_priority(item,p,revisions) is None:
                raise ValueError('Superseded request cannot enter approval batch')
            proposals[record_path(item)]={'item':item,'issue':issue_number,'decision':decision,'state':issue['state']}
    if len(proposals)>200:raise ValueError('Approval batch exceeds 200 requests; split project scope explicitly')
    return [proposals[path] for path in sorted(proposals)]


def batch_body(project_id,entries,environment):
    text=(marker(project_id,environment)+'\n\n'
        f'## Aprovações pendentes — {project_id}\n\n'
        f'Projeto: `{project_id}` · Ambiente: `{environment}`\n\n'
        'Este PR reúne pedidos do mesmo projeto. O merge por administrador autorizado aprova apenas '
        'os hashes e decisões abaixo; não aprova código nem faz deployment do consumidor. '
        'As issues fecham individualmente após provisionamento e validação efetivos.\n\n'
        'O lote dá prioridade aos hashes do manifesto desejado e mantém os contratos elegíveis da branch do consumidor. '
        'Novos pedidos e atualizações da main são reconciliados nesta branch. '
        'Qualquer alteração exige novos checks e invalida reviews anteriores conforme a proteção da main. '
        'Para excluir um pedido, comente `/reject HASH` na respetiva issue: o próximo conteúdo do PR terá a decisão reject.\n\n'
        '| Issue | Tipo | Recurso | Decisão | Hash |\n|---|---|---|---|---|\n')
    for entry in entries:
        i=entry['item']
        text+=f"| #{entry['issue']} | {i['kind']} | {i['id']} | {entry['decision']} | `{i['request_sha256']}` |\n"
    for entry in entries:
        i=entry['item']
        detail=(f"\n<details><summary>#{entry['issue']} — {i['kind']} / {i['id']}</summary>\n\n"
            f"Origem: `{i['repository']}` · branch `{i['branch']}` · commit `{i['commit']}` · `{i['path']}`\n\n"
            +'DAGs dependentes: '+', '.join('`'+d+'`' for d in i['request']['request']['required_by'])+'\n\n'
            +yaml_block(i['request'])+'\nArtefactos resolvidos:\n```json\n'+json.dumps(i['bindings'],sort_keys=True,indent=2)+'\n```\n\n'
            +'Diferenças face ao autorizado:\n```json\n'+json.dumps(i.get('differences',{}),sort_keys=True,indent=2)+'\n```\n\n'
            +'Riscos e controlos: '+risk_notes(i)+'\n\n</details>\n')
        if len((text+detail).encode())<35000:text+=detail
        else:
            text+=f"\nPedido #{entry['issue']}: contrato completo na issue, hash na tabela e proveniência imutável no ficheiro de autorização deste PR.\n"
    return text+'\nCI reduzido: schema, origem imutável, hash e âmbito administrativo. Sem execução de DAGs ou builds de runtime. Sem merge automático.\n'


def preserve_decisions(entries,values):
    # A periodic discovery must not turn a pending explicit rejection into approval.
    prior={v['request_sha256']:v for v in values}
    for entry in entries:
        previous=prior.get(entry['item']['request_sha256'])
        if previous and previous['decision']=='reject':entry['decision']='reject'
    return entries


def retain_revocations(entries,values):
    present={e['item']['request_sha256'] for e in entries}
    for value in values:
        if value['decision']!='reject' or value['request_sha256'] in present:continue
        issue=gh('GET',f"repos/{authority()['repository']}/issues/{value['issue_number']}")
        item=decode_issue(issue)
        if proposal(item,value['issue_number'],value['environment'],'reject')!=value:
            raise ValueError('Pending revocation provenance changed')
        existing=approved_decision(item)
        if not existing or existing['decision']!='reject':
            entries.append({'item':item,'issue':value['issue_number'],'decision':'reject'})
    return entries


def batch_identity(pr,repo,environment,project_id):
    branch='resource-authorization/'+scope({'environment':environment})+project_id+'/pending'
    return (managed_proposal(pr) and pr['base']['ref']=='main'
            and pr['base']['repo']['full_name']==repo
            and (pr['head'].get('repo') or {}).get('full_name')==repo
            and pr['head']['ref']==branch and batch_scope(pr.get('body'))==(environment,project_id))


def batch_commit_message(project_id, branch):
    return f'Reconciliar aprovações pendentes: {project_id}\n\nAirflow-Proposal-Ref: refs/heads/{branch}'


def closed_batch_parents(repo,base,branch,old,environment,project_id):
    """Reuse a canonical branch after squash or verified redundant closure.

    The new tree derives solely from current main and current requests, never
    from the previous branch. Only a native closed, reviewed, data-only batch
    at the exact old head can contribute a history parent.
    """
    prefix=f'repos/{repo}'
    ancestor=gh('GET',prefix+'/compare/'+old+'...'+base)
    if ancestor['merge_base_commit']['sha']==old:return [base]
    candidates=[pr for pr in pages(prefix+'/pulls?state=closed&base=main')
                if pr['head']['sha']==old and batch_identity(pr,repo,environment,project_id)]
    if not candidates:
        # A failed PR creation can leave a ref. Recover only a branch explicitly
        # marked by the signed native batch writer. Rebuild its tree from main
        # and revalidate current requests instead of carrying the old diff.
        commit=gh('GET',prefix+'/commits/'+old)
        details=commit.get('commit') or {}
        if ((commit.get('author') or {}).get('login')==NATIVE_BOT
            and (commit.get('committer') or {}).get('login')=='web-flow'
            and details.get('verification',{}).get('verified') is True
            and details.get('message')==batch_commit_message(project_id,branch)):
            return [old,base]
        raise ValueError('Unmerged orphan approval branch; refuse overwrite')
    latest=max(candidates,key=lambda pr:pr['number'])
    completed=latest.get('merged_at') or any(v['name']=='request-lifecycle:superseded' for v in latest.get('labels',[]))
    if not completed:raise ValueError('Unresolved prior approval batch; refuse overwrite')
    files=gh('GET',prefix+'/compare/'+base+'...'+old)['files']
    if files:
        records=read_records(repo,files,gh)
        if not data_only(latest|{'state':'open'},files,records,repo):
            raise ValueError('Previous branch contains untrusted changes')
    return [old,base]


def open_batch_pr(project_id,*,issue_number=None,dry_run=False,decision='approve'):
    repo=authority()['repository'];prefix=f'repos/{repo}';p=project(project_id)
    entries=pending_requests(project_id,issue_number,decision)
    pulls=list(pages(prefix+'/pulls?state=open'))
    existing=[v for v in pulls if batch_scope(v.get('body'))==(p['environment'],project_id)]
    if len(existing)>1:raise ValueError('Multiple approval batches for same project; refuse mutation')
    pr=existing[0] if existing else None
    base=require_current_main(repo)
    previous=[]
    if pr:
        if not batch_identity(pr,repo,p['environment'],project_id):raise ValueError('Untrusted approval batch identity')
        comparison=gh('GET',prefix+'/compare/'+base+'...'+pr['head']['sha'])
        files=comparison['files']
        if files:
            previous=read_records(repo,files,gh)
            if not data_only(pr,files,previous,repo):raise ValueError('Batch contains untrusted changes; refuse overwrite')
        entries=retain_revocations(preserve_decisions(entries,previous),previous)
        # An explicit new decision may supersede an earlier pending decision.
        if issue_number:
            for e in entries:
                if e['issue']==issue_number:e['decision']=decision
    if not entries:
        if pr and not dry_run and os.environ.get('GITHUB_ACTIONS')=='true':
            # Never close a data-only batch merely because discovery returned no
            # work. Require exact protected-main registry bytes (or empty diff).
            root=Path(__file__).resolve().parents[1]
            def integrated(value):
                path=root/record_path(value)
                return path.is_file() and not path.is_symlink() and json.loads(path.read_text())==value
            all_integrated=all(integrated(v) for v in previous)
            if all_integrated and require_current_main(repo)==base:
                fresh=gh('GET',prefix+'/pulls/'+str(pr['number']))
                if (fresh['state']=='open' and fresh['head']['sha']==pr['head']['sha']
                    and fresh['body']==pr['body'] and batch_identity(fresh,repo,p['environment'],project_id)):
                    gh('POST',prefix+f"/issues/{pr['number']}/labels",{'labels':['request-lifecycle:superseded']})
                    gh('POST',prefix+f"/issues/{pr['number']}/comments",{'body':'Lote redundante: as decisões exatas já constam da main protegida ou não existe diff. Nenhuma nova autorização foi concedida.'})
                    gh('PATCH',prefix+'/pulls/'+str(pr['number']),{'state':'closed'})
                    return {'status':'SUPERSEDED_PR','number':pr['number'],'project_id':project_id}
        return {'status':'NO_PENDING_REQUESTS','project_id':project_id}
    records={record_path(e['item']):proposal(e['item'],e['issue'],p['environment'],e['decision']) for e in entries}
    body=batch_body(project_id,entries,p['environment'])
    if len(body.encode())>60000:raise ValueError('Batch too large for safe GitHub PR presentation; reduce request scope')
    if dry_run:return {'records':records,'body':body,'pending_issues':[e['issue'] for e in entries]}
    if os.environ.get('GITHUB_ACTIONS')!='true':
        raise ValueError('Automatic authorization PRs require the scoped GitHub Actions App token')
    token=None if pr else publication_token(repo,gh)
    base_tree=gh('GET',prefix+'/git/commits/'+base)['tree']['sha']
    changes=[]
    for path,record in sorted(records.items()):
        blob=gh('POST',prefix+'/git/blobs',{'content':json.dumps(record,sort_keys=True,indent=2)+'\n','encoding':'utf-8'})['sha']
        changes.append({'path':path,'mode':'100644','type':'blob','sha':blob})
    tree=gh('POST',prefix+'/git/trees',{'base_tree':base_tree,'tree':changes})['sha']
    parents=[base]
    branch='resource-authorization/'+scope({'environment':p['environment']})+project_id+'/pending'
    old_ref=None
    if pr:
        old=pr['head']['sha'];old_commit=gh('GET',prefix+'/git/commits/'+old)
        if old_commit['tree']['sha']==tree and comparison['merge_base_commit']['sha']==base:
            return {'status':'UNCHANGED_PR','number':pr['number'],'url':pr['html_url']}
        parents=[old] if comparison['merge_base_commit']['sha']==base else [old,base]
    else:
        refs=gh('GET',prefix+'/git/matching-refs/heads/'+branch)
        refs=[r for r in refs if r['ref']=='refs/heads/'+branch]
        if refs:
            old_ref=refs[0]['object']['sha']
            parents=closed_batch_parents(repo,base,branch,old_ref,p['environment'],project_id)
    # Verified App commit; fast-forward preserves the old review/history, no force push.
    commit=gh('POST',prefix+'/git/commits',{'message':batch_commit_message(project_id,branch),'tree':tree,'parents':parents})
    if not commit.get('verification',{}).get('verified'):raise RuntimeError('Unverified App commit; no branch updated')
    if require_current_main(repo)!=base:raise StaleAdministrativeSnapshot('Main changed; retry without updating approval branch')
    if pr:
        fresh=gh('GET',prefix+'/pulls/'+str(pr['number']))
        if fresh['head']['sha']!=old or fresh['state']!='open':
            raise RuntimeError('Approval proposal changed; retry')
        gh('PATCH',prefix+'/git/refs/heads/'+branch,{'sha':commit['sha'],'force':False})
        result=gh('PATCH',prefix+'/pulls/'+str(pr['number']),{'body':body,'title':'Aprovações pendentes — '+project_id})
    else:
        if old_ref:
            if gh('GET',prefix+'/git/ref/heads/'+branch)['object']['sha']!=old_ref:
                raise RuntimeError('Approval branch changed; retry without updating')
            gh('PATCH',prefix+'/git/refs/heads/'+branch,{'sha':commit['sha'],'force':False})
        else:gh('POST',prefix+'/git/refs',{'ref':'refs/heads/'+branch,'sha':commit['sha']})
        result=create_proposal(gh,repo,{'title':'Aprovações pendentes — '+project_id,'body':body,
            'head':branch,'base':'main','maintainer_can_modify':False},token)
    gh('POST',prefix+'/actions/workflows/validate.yml/dispatches',{'ref':branch,'inputs':{'mode':'authorization','base_sha':base}})
    for entry in entries:
        if entry.get('state')=='closed':
            path=prefix+f"/issues/{entry['issue']}"
            fresh=gh('GET',path)
            if any(v['name']=='request-lifecycle:superseded' for v in fresh.get('labels',[])):
                gh('DELETE',path+'/labels/request-lifecycle:superseded')
            gh('PATCH',path,{'state':'open'})
    migrated=[]
    for legacy in pulls:
        if not (legacy.get('body') or '').startswith('<!-- resource-authorization '):continue
        files=list(pages(prefix+f"/pulls/{legacy['number']}/files"))
        try:values=read_records(repo,files,gh)
        except (ValueError,KeyError):continue
        if not data_only(legacy,files,values,repo):continue
        # Close only after equivalent immutable decisions are in the new PR.
        if not all(records.get(f['filename'])==v for f,v in zip(files,values)):continue
        gh('POST',prefix+f"/issues/{legacy['number']}/comments",{'body':f"Pedido preservado no PR agrupado #{result['number']}. Este PR individual foi substituído; nenhuma autorização foi concedida e a issue continua ligada ao pedido original."})
        gh('PATCH',prefix+f"/pulls/{legacy['number']}",{'state':'closed'})
        migrated.append(legacy['number'])
    return {'status':'UPDATED_PR' if pr else 'OPENED_PR','number':result['number'],'url':result['html_url'],
        'pending_issues':[e['issue'] for e in entries],'legacy_prs_replaced':migrated}


def open_pr(issue_number,*,dry_run=False,decision='approve'):
    issue=gh('GET',f"repos/{authority()['repository']}/issues/{issue_number}")
    return open_batch_pr(marker_item(issue)['project_id'],issue_number=issue_number,dry_run=dry_run,decision=decision)

def verified_pr(repo,branch,path,record,title,body):
    if os.environ.get('GITHUB_ACTIONS')!='true':
        raise ValueError('Scoped GitHub Actions identity required')
    token=publication_token(repo,gh)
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
    result=create_proposal(gh,repo,{'title':title,
        'body':body,'head':branch,'base':'main','maintainer_can_modify':False},token)
    # Reuse a native PR run when it exists. Trusted main decides whether a
    # validation dispatch is necessary after checking the exact proposal head.
    gh('POST',f'repos/{repo}/actions/workflows/resource-requests.yml/dispatches',
        {'ref':'main','inputs':{'ci_only':True}})
    return {'status':'OPENED_PR','number':result['number'],'url':result['html_url']}


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--issue',type=int,required=True)
    parser.add_argument('--dry-run',action='store_true');parser.add_argument('--decision',choices=['approve','reject'],default='approve')
    args=parser.parse_args();print(json.dumps(open_pr(args.issue,dry_run=args.dry_run,decision=args.decision),indent=2))
