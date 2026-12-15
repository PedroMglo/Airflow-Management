"""Continuous native GitHub issue hierarchy/Projects reconciliation.

Administrative projection only: no contracts, approvals, deployments, credentials
or effective resource permissions are changed by this script.
"""
import argparse
import hashlib
import json
import re
import time
from pathlib import Path

from approval_registry import record_path
from authorization_batch import batch_scope
from deployment_requests import (
    BOT,
    ROLLOUT_STATUS,
    SUPERSEDED_LABEL,
    decode_deployment_request,
    merge_only_request,
)
from deployments import load_manifests
from github_projects import (
    ensure_project,
    ensure_select,
    ensure_view,
    project_items,
    reconcile_item_membership,
    set_issue_fields,
)
from resource_requests import (
    LEGACY_MARKER,
    MARKER,
    RESOURCE_STATES,
    authority,
    gh,
    marker_item,
    normalized,
    pages,
)

from validation.evidence import wire_validator

ROOT=Path(__file__).resolve().parents[1]
CONFIG=ROOT/'policies/issue-organization.json'
PARENT_MARKER='<!-- airflow-consumer-operations:'
PR_MARKER='<!-- resource-authorization '


def project_label(project_id):
    value='project:'+project_id
    return value if len(value)<=50 else value[:41]+'-'+hashlib.sha256(value.encode()).hexdigest()[:8]


def trusted_marker(item,config):
    return (item.get('user') or {}).get('login') in ('github-actions[bot]',config['owner'])


def classify(issue,config,known):
    if deployment:=deployment_classification(issue):return deployment
    if str(issue['number']) in config['engineering']['issues']:
        return {'lane':'engineering','area':config['engineering']['issues'][str(issue['number'])]}
    raw=issue.get('body') or ''
    if trusted_marker(issue,config) and raw.startswith(PARENT_MARKER):
        value=json.loads(raw[len(PARENT_MARKER):raw.index(' -->')])
        return {'lane':'operations','project_id':value['project_id'],'parent':True,'category':'consumer'}
    if trusted_marker(issue,config) and raw.startswith((MARKER,LEGACY_MARKER)):
        item=normalized(marker_item(issue))
        if item['request']['request']['project_id']!=item['project_id']:raise ValueError('Issue project scope mismatch')
        category=config['operations']['categories'].get(item['kind'])
        if category:return {'lane':'operations','project_id':item['project_id'],'category':category,'parent':False,
                            'environment':item.get('environment','conformance'),'resource_request':True}
    # An explicit project label routes general consumer operations too. This is
    # presentation only: it never registers a project or authorizes resources.
    labels={v['name'] for v in issue.get('labels',[])}
    consumers=[name.removeprefix('project:') for name in labels if name.startswith('project:')]
    if len(consumers)==1 and consumers[0] in known:
        categories=[c.removeprefix('category:') for c in labels if c.startswith('category:')]
        category=next((c for c in categories if c in config['operations']['categories'].values()),'consumer')
        return {'lane':'operations','project_id':consumers[0],'parent':False,'category':category,'request':False}
    # New platform work needs no manual administrative classification.
    return {'lane':'engineering','area':'General'}


def approval_display(item):
    """Git administrative projection only, never an effective resource grant."""
    from validation.approval import validate_record
    path=record_path(item)
    target=ROOT/path
    if not target.is_file() or target.is_symlink():return None
    try:
        value=json.loads(target.read_text())
        if validate_record(value,path):return None
    except (ValueError,KeyError,OSError):return None
    return value['decision']


def request_lifecycle(issues,classified):
    # A later issue is only a presentation hint, not proof of supersession.
    # The effective provisioner alone records verified supersession.
    requests={n:normalized(marker_item(i)) for n,i in issues.items()
        if classified.get(n,{}).get('resource_request')}
    def identity(item):
        return (item.get('environment','conformance'),item['project_id'],item['kind'],item['id'],
                item.get('repository'),item.get('branch'))
    latest={}
    for number,item in requests.items():
        key=identity(item)
        latest[key]=max(number,latest.get(key,0))
    for number,item in requests.items():
        value=classified.get(number)
        if not value:continue
        decision=approval_display(item)
        if decision:value['approval']=decision
        elif latest[identity(item)]>number:
            value['approval']='historical'
    return classified


def deployment_classification(item):
    if (item.get('user') or {}).get('login')!='github-actions[bot]':return None
    match=re.match(r'^<!-- platform-deployment ([a-z][a-z0-9-]{2,47}) (development|production) ([0-9a-f]{64}) -->',item.get('body') or '')
    if match:
        return {'lane':'operations','project_id':match[1],'parent':False,'request':True,
                'environment':match[2],'category':'deployments','digest':match[3]}


def deployment_evidence(repo, issue):
    """Display reports from the native publisher in their exact request scope."""
    try:
        manifest, previous, _, digest = decode_deployment_request(issue, allow_merge_only=True)
    except (ValueError, KeyError, TypeError):
        return None
    match_scope = {
        'project': manifest['project_id'], 'environment': manifest['environment'],
        'branch': manifest['branch'], 'sha': manifest['commit_sha'],
    }
    prefix = f"repos/{repo}/issues/{issue['number']}"
    observed = None
    # Before all publication moved to Actions, completed local rollouts could
    # publish the same receipt under the registered human administrator.
    historical_publishers = set()
    if (issue['state']=='closed' and issue.get('state_reason')=='completed'
        and not merge_only_request(manifest,previous,digest)):
        historical_publishers.update(authority()['administrators'])
    for comment in pages(prefix+'/comments'):
        body = comment.get('body') or ''
        actor = (comment.get('user') or {}).get('login')
        if actor != BOT and actor not in historical_publishers:
            continue
        if not body.startswith('<!-- deployment-matrix '):
            continue
        try:
            evidence = json.loads(body.split('\n```json\n', 1)[1].split('\n```', 1)[0])
        except (ValueError, IndexError):
            continue
        if not wire_validator().is_valid(evidence) or any(evidence.get(k) != v for k,v in match_scope.items()):
            continue
        if evidence['status']=='PASS' and evidence['pre_ready'] and all(
            check['status']=='PASS' for check in evidence['checks'] if check['id'].startswith('POST-')
        ):
            return 'Done'
        if actor == BOT:
            rollout = re.match(r'^<!-- deployment-matrix [^\n]+ -->\n<!-- deployment-rollout ([A-Z_]+) -->', body)
            observed = ('Failed' if evidence['status'] == 'FAIL'
                        else ROLLOUT_STATUS.get(rollout[1]) if rollout else None)
    return observed


def pull_status(repo, pull):
    """Project native checks for this exact SHA. GitHub remains the merge gate."""
    number = pull['number']
    prefix = f'repos/{repo}'
    detail = gh('GET', f'{prefix}/pulls/{number}')
    if detail.get('draft'):
        return 'Draft'
    head = (pull.get('head') or {}).get('sha')
    if not head or detail['state'] != 'open' or detail['head']['sha'] != head:
        return 'Awaiting CI'
    app_id = 15368  # Native GitHub Actions, as configured for platform-required.
    endpoint = f'{prefix}/commits/{head}'
    checks = gh('GET', endpoint+'/check-runs?check_name=platform-required&filter=latest')['check_runs']
    trusted = [c for c in checks if (c.get('app') or {}).get('id') == app_id and c.get('head_sha') == head]
    if trusted:
        if any(c['status'] != 'completed' for c in trusted):
            return 'Awaiting CI'
        if any(c.get('conclusion') not in ('success', 'skipped') for c in trusted):
            return 'CI failed'
    passed = any(c.get('conclusion') == 'success' for c in trusted)
    if not passed:
        # Suppressed PR events may be recovered by a native workflow dispatch.
        from authorization_ci import successful_dispatched_validation
        statuses = gh('GET', endpoint+'/statuses')
        runs = gh('GET', f'{prefix}/actions/workflows/validate.yml/runs?head_sha={head}')['workflow_runs']
        urls = {r['html_url'] for r in runs if successful_dispatched_validation(r, detail, repo)}
        passed = any(s.get('context') == 'platform-required' and s.get('state') == 'success'
                     and (s.get('creator') or {}).get('login') == BOT and s.get('target_url') in urls
                     for s in statuses)
    if not passed or detail.get('mergeable_state') in ('unknown', 'behind'):
        return 'Awaiting CI'
    if detail.get('mergeable_state') in ('dirty', 'blocked') or detail.get('mergeable') is False:
        return 'Review blocked'
    return 'Ready for merge' if detail.get('mergeable') is True else 'Awaiting CI'


def deployment_lifecycle(issues,pulls,classified,pull_classified,*,repo=None):
    by_scope={}
    for n,c in pull_classified.items():
        if c.get('category') != 'deployments':
            continue
        pr = pulls[n]
        ref = re.match(r'^<!-- platform-deployment [^\n]+ -->\n\nRefs #([1-9][0-9]*) ', pr.get('body') or '')
        if ref:
            key = int(ref[1]), c['project_id'], c['environment'], c['digest']
            by_scope.setdefault(key, []).append((pr, c))
    for number,c in classified.items():
        if 'digest' not in c:continue
        item = issues[number]
        related = by_scope.get((number, c['project_id'], c['environment'], c['digest']), [])
        superseded = any(label.get('name') == SUPERSEDED_LABEL for label in item.get('labels', []))
        if item['state'] == 'closed' and superseded:
            for pr, projection in related:
                if not pr.get('merged_at'):
                    projection['pr_status'] = 'Superseded'
            c['deployment_status'] = 'Superseded'
            continue
        merged = any(p.get('merged_at') for p,_ in related)
        observed = deployment_evidence(repo,item) if repo and (merged or item['state']=='closed') else None
        if merged:
            c['deployment_status'] = observed or 'Awaiting rollout'
        elif opened := next((pc for p,pc in related if p['state']=='open'), None):
            if item['state']=='closed' and 'Protocolo de autorização · merge-only/v1.' in (item.get('body') or ''):
                opened['pr_status'] = 'Cancelled'
            c['deployment_status'] = opened.get('pr_status','Awaiting CI')
        elif related:
            c['deployment_status'] = 'Rejected'
        elif '· **FAIL (' in (item.get('body') or ''):
            c['deployment_status'] = 'Failed'
        elif 'Protocolo de autorização · merge-only/v1.' in (item.get('body') or ''):
            c['deployment_status'] = 'Awaiting proposal'
    return classified


def resource_pr_lifecycle(issues, pulls, classified, pull_classified):
    pattern = re.compile(r'^\| #([1-9][0-9]*) \| ([a-z_]+) \| ([a-z0-9_-]+) \| (?:approve|reject) \| `([0-9a-f]{64})` \|$', re.MULTILINE)
    for number, p in pulls.items():
        state = pull_classified[number].get('pr_status')
        batch = batch_scope(p.get('body')) if state and (p.get('user') or {}).get('login') == BOT else None
        if not batch:
            continue
        for issue_number, kind, resource, digest in pattern.findall(p['body']):
            n = int(issue_number)
            c = classified.get(n, {})
            if not c.get('resource_request') or c.get('approval') or issues[n]['state'] != 'open':
                continue
            item = normalized(marker_item(issues[n]))
            key = item.get('environment','conformance'), item['project_id']
            if key == batch and (item['kind'],item['id'],item['request_sha256']) == (kind,resource,digest):
                c['proposal_status'] = state
    return classified


HISTORY = {'Done','Superseded','Rejected','Revoked','Expired','Cancelled','Historical review','Closed without verification'}
AUTOMATIC = {'Awaiting CI','Awaiting proposal','Awaiting provisioning','Awaiting rollout','Provisioning','Verifying'}
NEXT_ACTION = {
    'Ready for merge': 'Administrator · merge', 'Awaiting approval': 'Administrator · authorization',
    'Awaiting credentials': 'Credential custodian', 'Blocked': 'Operator · dependency',
    'Failed': 'Operator · failure', 'CI failed': 'Operator · failure',
    'Review blocked': 'Operator · dependency', 'Draft': 'Author · review',
}


def next_action(status):
    if status in HISTORY:
        return 'History'
    if status in AUTOMATIC:
        return 'Automation'
    return NEXT_ACTION.get(status, 'Operator · triage')


def operations_environment(classification,classified):
    if classification.get('environment'):return classification['environment']
    if classification.get('parent'):
        scopes={c['environment'] for c in classified.values()
                if c.get('project_id')==classification['project_id'] and c.get('environment')}
        if len(scopes)==1:return next(iter(scopes))
        if scopes:return 'Multiple'
    return 'Unspecified'


def engineering_parents(classified,config,issues=None):
    root=config['engineering']['parent_issue']
    groups=config['engineering'].get('groups',{})
    roots={root,*(int(n) for n in groups)}
    result={}
    for n,c in classified.items():
        if c['lane']!='engineering' or n in roots:continue
        explicit=next((int(parent) for parent,children in groups.items() if n in children),None)
        milestone=(issues or {}).get(n,{}).get('milestone') or {}
        if explicit is not None:result[n]=explicit
        elif str(n) in config['engineering']['issues']:result[n]=root
        elif (target:=config['engineering'].get('milestone_roots',{}).get(str(milestone.get('number')))) in roots:result[n]=target
    return result


def parent_state(children):
    return 'closed' if children and all(v['state']=='closed' for v in children) else 'open'


def classify_pr(pr,config):
    if deployment:=deployment_classification(pr):return deployment
    raw=pr.get('body') or ''
    batch=batch_scope(raw) if trusted_marker(pr,config) else None
    if batch:return {'lane':'operations','project_id':batch[1],'environment':batch[0],'category':'consumer','request':True,'parent':False}
    match=re.match(r'^<!-- resource-authorization (?:(dev|prd)/)?([a-z][a-z0-9_-]{2,47}):(connection|runtime|resource|access|security_exception):([a-z0-9_-]+):([0-9a-f]{64}):(approve|reject) -->',raw) if trusted_marker(pr,config) else None
    if match:
        return {'lane':'operations','project_id':match[2],
            'environment':{None:'conformance','dev':'development','prd':'production'}[match[1]],
            'category':config['operations']['categories'][match[3]],'request':True,'parent':False}
    return {'lane':'engineering','area':'General'}


def status_for(issue,classification,dependencies):
    labels={v['name'] for v in issue.get('labels',[])}
    resource=classification.get('resource_request',False)
    native={v.removeprefix('resource-state:').upper() for v in labels if v.startswith('resource-state:')}
    if issue['state']=='closed':
        if SUPERSEDED_LABEL in labels or classification.get('pr_status') == 'Superseded':return 'Superseded'
        if 'merged_at' in issue:return 'Done' if issue['merged_at'] else 'Cancelled'
        if resource:
            if native in ({'REJECTED'},{'REVOKED'}):return 'Rejected'
            if issue.get('state_reason') in ('not_planned','duplicate'):return 'Cancelled'
            if native=={'VERIFIED'}:return 'Done'
            return 'Closed without verification'
        if classification.get('category')=='deployments':
            status=classification.get('deployment_status')
            if status in ('Rejected','Done'):return status
            if issue.get('state_reason') in ('not_planned','duplicate'):return 'Cancelled'
            return 'Closed without verification'
        if issue.get('state_reason') in ('not_planned','duplicate'):return 'Cancelled'
        return 'Done'
    if dependencies:return 'Blocked'
    if issue.get('draft'):return 'Draft'
    if classification.get('pr_status'):return classification['pr_status']
    if classification.get('deployment_status'):return classification['deployment_status']
    if classification.get('proposal_status'):return classification['proposal_status']
    if classification.get('approval')=='historical':return 'Historical review'
    if classification.get('approval')=='reject' and not native:return 'Rejected'
    if resource and len(native)==1:
        state=next(iter(native))
        if state=='VERIFIED':return 'Verifying'  # Issue closure is the completion receipt.
        if state=='PENDING_APPROVAL' and classification.get('approval')=='approve':return 'Awaiting provisioning'
        if state in RESOURCE_STATES:return RESOURCE_STATES[state]
    if classification.get('approval')=='approve':return 'Awaiting provisioning'
    if classification['lane']=='operations':return 'Awaiting approval' if classification.get('request',True) and not classification.get('parent') else 'Todo'
    return 'In Progress'


def verify_projection(observed,items,classification,lane,issue_classification,expected_statuses=None):
    by_content={v.get('content',{}).get('id'):v for v in observed if v.get('content')}
    states={}
    for n,c in classification.items():
        item=by_content.get(items[n]['node_id'])
        if c['lane']!=lane:
            if item and not item.get('isArchived'):raise RuntimeError('Misclassified active Project card #'+str(n))
            continue
        if not item or item.get('isArchived'):raise RuntimeError('Missing active Project card #'+str(n))
        fields={v['field']['name']:v['name'] for v in item['fieldValues']['nodes'] if v.get('field')}
        if not fields.get('Status') or (expected_statuses is not None and fields['Status']!=expected_statuses[n]):
            raise RuntimeError('Project status mismatch #'+str(n))
        if lane=='operations':
            expected={'Consumer':c['project_id'],'Category':c['category'],'Environment':operations_environment(c,issue_classification)}
            if expected_statuses is not None:expected['Next action']=next_action(expected_statuses[n])
            if any(fields.get(k)!=v for k,v in expected.items()):raise RuntimeError('Project scope mismatch #'+str(n))
        elif fields.get('Area')!=c['area']:raise RuntimeError('Project area mismatch #'+str(n))
        states[str(n)]=fields['Status']
    return states


def await_projection(project_id,items,classification,lane,issue_classification,expected_statuses):
    """Retry readback only: GitHub's Project index can lag successful mutations."""
    for attempt in range(5):
        observed=project_items(project_id)
        try:
            return verify_projection(observed,items,classification,lane,issue_classification,expected_statuses)
        except RuntimeError:
            if attempt==4:raise
            time.sleep(2**attempt)


def reconcile(*,with_projects=True):
    config=json.loads(CONFIG.read_text());repo=config['repository'];changes=[]
    manifests={v['project_id']:v for env in ('dev','prd') for v in load_manifests(target_environment=env)}
    issues={v['number']:v for v in pages(f'repos/{repo}/issues?state=all') if 'pull_request' not in v}
    pulls={v['number']:v for v in pages(f'repos/{repo}/pulls?state=all')}
    pull_classified={n:classify_pr(pr,config) for n,pr in pulls.items()}
    labels={v['name'] for v in pages(f'repos/{repo}/labels')}
    wanted={'engineering':'0969da','operations':'1a7f37'}
    wanted.update({'category:'+v:'8250df' for v in config['operations']['categories'].values()})
    classified={number:classify(issue,config,manifests) for number,issue in issues.items()}
    classified={number:value for number,value in classified.items() if value}
    classified=request_lifecycle(issues,classified)
    if with_projects:
        for number, classification in pull_classified.items():
            if classification['lane']=='operations' and pulls[number]['state']=='open':
                classification['pr_status']=pull_status(repo,pulls[number])
        classified=deployment_lifecycle(issues,pulls,classified,pull_classified,repo=repo)
        classified=resource_pr_lifecycle(issues,pulls,classified,pull_classified)
    consumers=sorted({c['project_id'] for c in [*classified.values(),*pull_classified.values()] if c['lane']=='operations'})
    if any(not re.fullmatch(r'[a-z][a-z0-9_-]{2,47}',v) for v in consumers):
        raise ValueError('Invalid consumer identity in issue metadata')
    wanted.update({project_label(v):'0e8a16' for v in consumers})
    for name,color in wanted.items():
        if name not in labels:
            gh('POST',f'repos/{repo}/labels',{'name':name,'color':color,'description':'Classificação automática do Airflow-Management'})
            changes.append('create label '+name)
    parents={}
    for project_id in consumers:
        candidates=[n for n,c in classified.items() if c['lane']=='operations' and c['project_id']==project_id]
        if not candidates:continue  # No empty aggregator for projects without operational requests.
        found=[n for n in candidates if classified[n].get('parent')]
        if len(found)>1:raise ValueError('Duplicate managed consumer parent; refuse destructive consolidation')
        if found:parents[project_id]=found[0];continue
        marker=PARENT_MARKER+json.dumps({'project_id':project_id},sort_keys=True)+' -->'
        repository=manifests.get(project_id,{}).get('repository','registo administrativo pendente')
        body=marker+'\n\nPedidos operacionais do projeto `'+project_id+'`, repositório `'+repository+'`.\n\nHierarquia, classificação e acompanhamento mantidos automaticamente. Este issue não aprova recursos nem código. Fecha quando os sub-issues terminarem e reabre perante novos pedidos.'
        payload={'title':project_id+' — Operations','body':body,'labels':['operations',project_label(project_id)]}
        issue=gh('POST',f'repos/{repo}/issues',payload)
        issues[issue['number']]=issue;classified[issue['number']]=classify(issue,config,manifests)
        parents[project_id]=issue['number'];changes.append('create consumer parent #'+str(issue['number']))
    desired_parents=engineering_parents(classified,config,issues)
    desired_parents.update({n:parents[c['project_id']] for n,c in classified.items() if c['lane']=='operations' and not c.get('parent')})
    managed_engineering_parents={config['engineering']['parent_issue'],*(int(n) for n in config['engineering'].get('groups',{}))}
    for parent in managed_engineering_parents:
        for child in pages(f'repos/{repo}/issues/{parent}/sub_issues'):
            number=child['number']
            if number in classified and desired_parents.get(number) is None:
                gh('DELETE',f'repos/{repo}/issues/{parent}/sub_issue',{'sub_issue_id':child['id']})
                changes.append('detach obsolete parent #'+str(number)+' from #'+str(parent))
    for parent in set(desired_parents.values()):
        children={v['number'] for v in pages(f'repos/{repo}/issues/{parent}/sub_issues')}
        for number,expected in desired_parents.items():
            if expected==parent and number not in children:
                gh('POST',f'repos/{repo}/issues/{parent}/sub_issues',{'sub_issue_id':issues[number]['id'],'replace_parent':True})
                changes.append('parent #'+str(number)+' -> #'+str(parent))
    for number,required in config['engineering']['dependencies'].items():
        number=int(number);existing={v['number'] for v in pages(f'repos/{repo}/issues/{number}/dependencies/blocked_by')}
        for blocker in required:
            if blocker not in existing:
                gh('POST',f'repos/{repo}/issues/{number}/dependencies/blocked_by',{'issue_id':issues[blocker]['id']})
                changes.append('dependency #'+str(number)+' blocked by #'+str(blocker))
    for number,classification in classified.items():
        desired={classification['lane']}
        if classification['lane']=='operations':
            desired.add(project_label(classification['project_id']))
            if not classification.get('parent'):desired.add('category:'+classification['category'])
        existing={v['name'] for v in issues[number]['labels']}
        if not desired<=existing:
            gh('POST',f'repos/{repo}/issues/{number}/labels',{'labels':sorted(desired-existing)})
            changes.append('classify #'+str(number))
        managed={v for v in existing if v in ('engineering','operations') or v.startswith(('category:','project:'))}
        for obsolete in sorted(managed-desired):
            gh('DELETE',f'repos/{repo}/issues/{number}/labels/'+obsolete)
            changes.append('remove obsolete classification #'+str(number)+' '+obsolete)
        if classification['lane']=='operations' and issues[number].get('milestone'):
            issues[number]=gh('PATCH',f'repos/{repo}/issues/{number}',{'milestone':None})
            changes.append('remove engineering milestone from operations #'+str(number))
    # Lifecycle is native issue state; resource closure remains the provisioner's
    # responsibility. Only managed parent issues are closed/reopened here.
    for parent in sorted(set(desired_parents.values())|set(parents.values())):
        children=[n for n,p in desired_parents.items() if p==parent]
        if not children:continue
        # Include existing native sub-issues, so a new organizational rule cannot
        # close a parent while another team's child remains open.
        native_children=list(pages(f'repos/{repo}/issues/{parent}/sub_issues'))
        wanted_state=parent_state(native_children)
        if issues[parent]['state']!=wanted_state:
            values={'state':wanted_state}
            if wanted_state=='closed':values['state_reason']='completed'
            issues[parent]=gh('PATCH',f'repos/{repo}/issues/{parent}',values)
            changes.append('set parent #'+str(parent)+' '+wanted_state)
    project_report=[]
    if with_projects:
        repository=gh('GET',f'repos/{repo}');owner=gh('GET','users/'+config['owner'])
        for lane in ['engineering','operations']:
            project=ensure_project(config['owner'],config[lane]['project_title'],lane,repository['node_id'],changes)
            project=ensure_select(project,'Status',config['statuses'],changes)
            if lane=='operations':
                project=ensure_select(project,'Consumer',consumers,changes)
                project=ensure_select(project,'Category',['consumer',*config['operations']['categories'].values()],changes)
                project=ensure_select(project,'Environment',config['operations']['environments'],changes)
                actions=sorted(set(NEXT_ACTION.values())|{'History','Automation','Operator · triage'})
                project=ensure_select(project,'Next action',actions,changes)
                visible=['Title','Consumer','Environment','Category','Status','Next action']
                project=ensure_view(owner['login'],project,'Por consumidor','BOARD_LAYOUT','',visible,['Consumer'],['Status'],changes)
                project=ensure_view(owner['login'],project,'Aprovações','TABLE_LAYOUT','is:open Status:"Awaiting approval","Ready for merge"',visible,['Consumer'],[],changes)
                project=ensure_view(owner['login'],project,'Por categoria','TABLE_LAYOUT','is:open',visible,['Category'],[],changes)
                project=ensure_view(owner['login'],project,'Provisioning','TABLE_LAYOUT','is:open Status:"Awaiting provisioning",Provisioning,"Awaiting rollout",Verifying,"Awaiting proposal","Awaiting CI"',visible,['Consumer'],[],changes)
                project=ensure_view(owner['login'],project,'Action Required','TABLE_LAYOUT','is:open Status:"Awaiting credentials",Blocked,Failed,"CI failed","Review blocked"',visible,['Consumer'],[],changes)
                project=ensure_view(owner['login'],project,'Deployments','TABLE_LAYOUT','Category:deployments',visible,['Environment'],[],changes)
                project=ensure_view(owner['login'],project,'Por ambiente','TABLE_LAYOUT','is:open',visible,['Environment'],[],changes)
                project=ensure_view(owner['login'],project,'PR Review','TABLE_LAYOUT','is:pr is:open',visible,['Environment'],[],changes)
                project=ensure_view(owner['login'],project,'History','TABLE_LAYOUT','"Next action":History',visible,['Consumer'],[],changes)
            else:
                project=ensure_select(project,'Area',sorted({'General',*config[lane]['issues'].values()}),changes)
                visible=['Title','Area','Status','Milestone']
                project=ensure_view(owner['login'],project,'Engineering','BOARD_LAYOUT','',visible,['Area'],['Status'],changes)
                project=ensure_view(owner['login'],project,'Bloqueios','TABLE_LAYOUT','Status:Blocked',visible,[],[],changes)
            items=project_items(project['id'])
            all_classified={**classified,**pull_classified}
            all_items={**issues,**pulls}
            reconcile_item_membership(project,items,{all_items[n]['node_id']:c['lane']==lane for n,c in all_classified.items()},changes)
            expected_statuses={}
            for number,classification in all_classified.items():
                if classification['lane']!=lane:continue
                blockers=[v['number'] for v in pages(f'repos/{repo}/issues/{number}/dependencies/blocked_by') if v['state']!='closed'] if number in issues else []
                item=issues.get(number,pulls.get(number))
                values={'Status':status_for(item,classification,blockers)}
                expected_statuses[number]=values['Status']
                if lane=='operations':values.update(Consumer=classification['project_id'],Category=classification['category'],
                                                    Environment=operations_environment(classification,classified),
                                                    **{'Next action':next_action(values['Status'])})
                else:values['Area']=classification['area']
                set_issue_fields(project,item,values,items,changes)
            # Native readback: verify each managed item after writes. A successful
            # mutation is not by itself proof that the projection converged.
            readback=await_projection(project['id'],all_items,all_classified,lane,classified,expected_statuses)
            project_report.append({'lane':lane,'id':project['id'],'number':project['number'],'url':project['url'],
                                   'managed_readback':readback})
    return {'status':'PASS','projects':project_report,'consumer_parents':parents,'issues':sorted(classified),'pull_requests':sorted(pulls),'changes':changes,'mutations':len(changes)}


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--without-projects',action='store_true');parser.add_argument('--report')
    args=parser.parse_args();result=reconcile(with_projects=not args.without_projects);text=json.dumps(result,indent=2,ensure_ascii=False)+'\n'
    if args.report:Path(args.report).write_text(text)
    print(text)
