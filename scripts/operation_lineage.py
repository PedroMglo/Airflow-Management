"""Bidirectional public operational evidence over existing native identities.

This index is presentation, never a grant or replacement for private receipts.
It also describes the manager boundary for #263 without another repository writer.
"""
import json
import re
import time

from approval_registry import record_path
from authorization_batch import batch_scope
from proposal_publisher import managed_proposal
from resource_requests import (
    LEGACY_MARKER,
    MARKER,
    api_failure_kind,
    marker_item,
    normalized,
)

MARKER_LINEAGE='<!-- airflow-operational-lineage:v1 -->'


def graph(repo,issues,pulls,classified,comments,dependencies,*,revision,registry_records=None,historical_publishers=()):
    nodes={};edges=set();requests={};proposals={}
    base='https://github.com/'+repo
    def node(key,kind,url=None):
        nodes.setdefault(key,{'kind':kind,'url':url})
        return key
    def edge(left,right,relation):edges.add((left,right,relation))
    for number,c in classified.items():
        if c.get('parent') or c.get('lane')!='operations':continue
        issue=issues[number];scope=(c['project_id'],c.get('environment','conformance'))
        request=node(f'issue:{number}','request',base+f'/issues/{number}');requests[number]=scope
        consumer=node('consumer:'+':'.join(scope),'consumer')
        edge(consumer,request,'requests')
        body=issue.get('body') or ''
        item=None
        if body.startswith((MARKER,LEGACY_MARKER)):
            try:item=normalized(marker_item(issue))
            except (ValueError,TypeError,KeyError):continue
            source_repo=item.get('repository');sha=item.get('commit');path=item.get('path')
            digest=item['request_sha256']
            contract=node('contract:'+':'.join((*scope,source_repo,item.get('branch',''),item['kind'],item['id'],digest)),'contract',
                          f'https://github.com/{source_repo}/blob/{sha}/{path}')
            edge(request,contract,'declares')
            record=(registry_records or {}).get(record_path(item))
            if (record and record.get('request_sha256')==digest and record.get('environment')==scope[1]
                and all((record.get('source') or {}).get(k)==item.get(k) for k in ('repository','branch'))):
                registry=node('registry:'+record_path(item),'recorded '+record['decision'],base+'/blob/'+revision+'/'+record_path(item))
                edge(contract,registry,'administrative record')
        elif c.get('category')=='deployments':
            from deployment_requests import decode_deployment_request
            try:
                manifest,_,_,_=decode_deployment_request(issue,allow_merge_only=True,allow_failed=True)
            except (ValueError,TypeError,KeyError,IndexError):continue
            source_repo=manifest['repository'];sha=manifest['commit_sha'];path='airflow/project.yml'
        else:continue
        if (re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+',source_repo or '')
            and re.fullmatch('[0-9a-f]{40}',sha or '')):
            kind='administrative source commit' if item and item['kind']=='security_exception' else 'consumer commit'
            commit=node(f'commit:{source_repo}:{sha}',kind,f'https://github.com/{source_repo}/commit/{sha}')
            edge(request,commit,'source revision')
        for blocker in dependencies.get(number,[]):
            if blocker.get('url') or blocker.get('html_url'):
                target=blocker.get('number');known=issues.get(target,{})
                selected=classified.get(target,{})
                if (type(blocker.get('id')) is int and blocker['id']>0 and known.get('id')==blocker['id']
                    and selected.get('lane')=='operations' and not selected.get('parent')):
                    # Join by native identity only inside this reconciliation.
                    # An out-of-scope blocker must not acquire an index comment.
                    other=node(f'issue:{target}','request',base+f'/issues/{target}')
                else:
                    other=node('dependency:'+str(blocker['id']),'dependency',blocker.get('html_url') or blocker['url'])
                edge(request,other,'blocked by')
        for comment in comments.get(number,[]):
            actor=(comment.get('user') or {}).get('login')
            historical=(actor!='github-actions[bot]' and actor in historical_publishers and issue.get('state')=='closed'
                        and issue.get('state_reason')=='completed')
            if actor!='github-actions[bot]' and not historical:continue
            text=comment.get('body') or ''
            if not text.startswith(('Verificação nativa do recurso: PASS\n','<!-- deployment-matrix ')):continue
            try:value=json.loads(text.split('\n```json\n',1)[1].split('\n```',1)[0])
            except (ValueError,IndexError):continue
            if item and (value.get('request_sha256')!=item['request_sha256'] or value.get('status')!='VERIFIED'):continue
            if item and value.get('scope') and any(value['scope'].get(k)!=item.get(k)
                for k in ('project_id','environment','kind','id','repository','commit','path')):continue
            if not item and any(value.get(k)!=v for k,v in {
                'project':scope[0],'environment':scope[1],'branch':manifest['branch'],'sha':sha}.items()):continue
            effective=not historical
            if not item:
                from validation.evidence import wire_validator
                if not wire_validator().is_valid(value):continue
                effective=not historical and value['status']=='PASS' and value['pre_ready'] and all(
                    v['status']=='PASS' for v in value['checks'] if v['id'].startswith('POST-'))
            url=comment.get('html_url') or comment.get('url')
            if not url:continue
            kind='historical administrator report' if historical else 'reported effective receipt' if effective else 'validation report'
            receipt=node('receipt:'+str(comment['id']),kind,url)
            edge(request,receipt,'reports')
            if item and effective:edge(receipt,node('provisioning:'+str(comment['id']),'provisioning evidence',url),'effective result')
            manager=value.get('administrative_commit') or value.get('manager')
            if re.fullmatch('[0-9a-f]{40}',manager or ''):
                edge(receipt,node('manager:'+manager,'administrative revision',base+'/commit/'+manager),'administrative revision')
            pr=value.get('authorization_pr')
            if type(pr) is int and pr in pulls:
                target=node(f'pr:{pr}','proposal',base+f'/pull/{pr}');edge(receipt,target,'authorization provenance')
            run=value.get('run_id') or value.get('run')
            workflow=value.get('workflow_run')
            if workflow and re.fullmatch(re.escape(base)+r'/actions/runs/[1-9][0-9]*',workflow):
                edge(receipt,node('workflow:'+workflow,'workflow',workflow),'produced by')
            elif re.fullmatch('[1-9][0-9]*',str(run or '')):
                url=base+'/actions/runs/'+str(run);edge(receipt,node('workflow:'+url,'workflow',url),'produced by')
    for n,pr in pulls.items():
        actor=(pr.get('user') or {}).get('login')
        if not managed_proposal(pr) and not (actor==repo.split('/')[0] and pr.get('merged_at')):continue
        body=pr.get('body') or '';targets=[]
        if match:=re.match(r'^<!-- platform-deployment [^\n]+ -->\n\nRefs #([1-9][0-9]*) ',body):
            number=int(match[1])
            if number in requests and body.split('\n',1)[0]==(issues[number]['body'] or '').split('\n',1)[0]:targets=[number]
        elif batch_scope(body):
            scope=batch_scope(body)
            for number,kind,resource,digest in re.findall(r'^\| #([1-9][0-9]*) \| ([a-z_]+) \| ([a-z0-9_-]+) \| (?:approve|reject) \| `([0-9a-f]{64})` \|$',body,re.MULTILINE):
                number=int(number)
                if number not in requests or requests[number]!=(scope[1],scope[0]):continue
                item=normalized(marker_item(issues[number]))
                if (kind,resource,digest)==(item['kind'],item['id'],item['request_sha256']):targets.append(number)
        elif match:=re.match(r'^<!-- resource-authorization (?:(dev|prd)/)?([a-z][a-z0-9_-]{2,47}):(connection|runtime|resource|access|security_exception):([a-z0-9_-]+):([0-9a-f]{64}):(approve|reject) -->',body):
            env,project,kind,resource,digest,_=match.groups()
            scope=(project,{None:'conformance','dev':'development','prd':'production'}[env])
            for number,request_scope in requests.items():
                if request_scope!=scope or not classified[number].get('resource_request'):continue
                item=normalized(marker_item(issues[number]))
                if (kind,resource,digest)==(item['kind'],item['id'],item['request_sha256']):targets.append(number)
        if not targets:continue
        proposal=node(f'pr:{n}','proposal',base+f'/pull/{n}');proposals[n]=targets
        for number in targets:edge(f'issue:{number}',proposal,'proposed by')
        if pr.get('merged_at') and re.fullmatch('[0-9a-f]{40}',pr.get('merge_commit_sha') or ''):
            sha=pr['merge_commit_sha'];merged=node(f'manager:{sha}','administrative merge',base+'/commit/'+sha)
            edge(proposal,merged,'merged as')
    adjacency={k:[] for k in nodes}
    for left,right,relation in sorted(edges):
        adjacency[left].append({'node':right,'relation':relation,'direction':'out'})
        adjacency[right].append({'node':left,'relation':relation,'direction':'in'})
    return {'schema':1,'authority':'presentation only','administrative_revision':revision,
            'nodes':nodes,'edges':[list(v) for v in sorted(edges)],'adjacency':adjacency,'proposals':proposals}


def publish(repo,index,issues,comments,*,api,errors=None,max_changes=200,write_interval=2):
    """One bot-owned index comment; read before write, preserve every receipt."""
    changes=[];last_write=None;failures=0
    for n in issues:
        key=f'issue:{n}'
        if key not in index['nodes']:continue
        links=[]
        for neighbor in index['adjacency'][key]:
            target=index['nodes'][neighbor['node']]
            relation=neighbor['relation']
            if relation=='blocked by' and neighbor.get('direction')=='in':relation='blocks'
            if target['url']:links.append(f"- {relation}: [{target['kind']}]({target['url']})")
        body=MARKER_LINEAGE+'\n\nRastreabilidade operacional (não concede autorização):\n\n'+'\n'.join(sorted(set(links)))
        existing=[v for v in comments.get(n,[]) if (v.get('user') or {}).get('login')=='github-actions[bot]'
                  and (v.get('body') or '').startswith(MARKER_LINEAGE)]
        if len(existing)>1:continue  # Preserve ambiguous history for inspection.
        if existing and existing[0]['body']==body:continue
        if len(changes)>=max_changes:
            if errors is not None:errors.append({'stage':'lineage','issue':n,'status':'DEFERRED_PUBLICATION_BUDGET'})
            break
        try:
            if last_write is not None:
                delay=write_interval-(time.monotonic()-last_write)
                if delay>0:time.sleep(delay)
            if existing:
                fresh=api('GET',f"repos/{repo}/issues/comments/{existing[0]['id']}")
                if fresh['body']!=existing[0]['body']:continue
                api('PATCH',f"repos/{repo}/issues/comments/{fresh['id']}",{'body':body})
            else:api('POST',f'repos/{repo}/issues/{n}/comments',{'body':body})
            last_write=time.monotonic()
        except (OSError,RuntimeError) as exc:
            reason=api_failure_kind(exc);failures+=1
            if errors is not None:errors.append({'stage':'lineage','issue':n,'status':'LINEAGE_NOT_VERIFIED','reason':reason})
            if reason in ('RATE_LIMIT','SECONDARY_RATE_LIMIT','TRANSPORT_UNCONFIRMED') or failures>=5:break
            continue  # Preserve an inaccessible issue; do not starve other scopes.
        changes.append(f'lineage #{n}')
    return changes
