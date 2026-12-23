"""Continuous native GitHub issue hierarchy/Projects reconciliation.

Administrative projection only: no contracts, approvals, deployments, credentials
or effective resource permissions are changed by this script.
"""
import argparse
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
from operations_hierarchy import project_label
from proposal_publisher import managed_proposal
from resource_requests import (
    LEGACY_MARKER,
    MARKER,
    RESOURCE_STATES,
    api_metrics,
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


def trusted_marker(item,config):
    return (item.get('user') or {}).get('login') in ('github-actions[bot]',config['owner'])


def classify(issue,config,known):
    if deployment:=deployment_classification(issue):return deployment
    if str(issue['number']) in config['engineering']['issues']:
        return {'lane':'engineering','area':config['engineering']['issues'][str(issue['number'])]}
    raw=issue.get('body') or ''
    if trusted_marker(issue,config) and raw.startswith(PARENT_MARKER):
        value=json.loads(raw[len(PARENT_MARKER):raw.index(' -->')])
        result={'lane':'operations','project_id':value['project_id'],'parent':True,'category':'consumer'}
        if 'environment' in value:
            if value['environment'] not in config['operations']['environments']:
                raise ValueError('Invalid hierarchy environment')
            result['environment']=value['environment']
        if 'level' in value:
            if (not result.get('environment') or type(value['level']) is not int or not 0<=value['level']<=4
                or type(value.get('segment')) is not int or value['segment']<0):
                raise ValueError('Invalid hierarchy segment')
            result.update(level=value['level'],segment=value['segment'])
        return result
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
    origin=value.get('source') or {}
    if any(origin.get(key)!=item.get(key) for key in ('repository','branch')):
        return 'historical'  # A same-hash record from another origin is not this request's current decision.
    return value['decision']


def request_lifecycle(issues,classified,*,sources=None):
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
        source=(sources or {}).get((item['project_id'],item.get('environment','conformance')))
        if source and item['kind']!='security_exception' and any(item.get(k)!=source.get(k) for k in ('repository','branch')):
            value['historical_source']=True
        decision=approval_display(item)
        if decision:value['approval']=decision
        elif latest[identity(item)]>number:
            value['approval']='historical'
    return classified


def deployment_classification(item, *, proposal=False):
    if proposal:
        if not managed_proposal(item):return None
    elif (item.get('user') or {}).get('login')!=BOT:return None
    match=re.match(r'^<!-- platform-deployment ([a-z][a-z0-9-]{2,47}) (development|production) ([0-9a-f]{64}) -->',item.get('body') or '')
    if match:
        return {'lane':'operations','project_id':match[1],'parent':False,'request':True,
                'environment':match[2],'category':'deployments','digest':match[3]}


def deployment_evidence(repo, issue,*,comments=None):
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
    for comment in pages(prefix+'/comments') if comments is None else comments:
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
            if (rollout and rollout[1]=='DEPLOYED_WITH_PENDING_CHECKS'
                    and manifest['environment']=='development'):
                observed = ROLLOUT_STATUS[rollout[1]]
            else:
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
    if detail.get('mergeable') is True and detail.get('mergeable_state')=='blocked':
        requested={v['login'] for v in detail.get('requested_reviewers',[])}
        if requested & set(authority()['administrators']):return 'Awaiting review'
    if detail.get('mergeable_state') in ('dirty', 'blocked') or detail.get('mergeable') is False:
        return 'Review blocked'
    return 'Ready for merge' if detail.get('mergeable') is True else 'Awaiting CI'


def deployment_lifecycle(issues,pulls,classified,pull_classified,*,repo=None,read_comments=None):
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
        if merged:c['approval']='approve'
        observed = (deployment_evidence(repo,item,comments=read_comments(number)) if read_comments
                    else deployment_evidence(repo,item)) if repo and (merged or item['state']=='closed') else None
        if merged:
            c['deployment_status'] = observed or 'Awaiting rollout'
        elif opened := next((pc for p,pc in related if p['state']=='open'), None):
            c['proposal_number']=next(p['number'] for p,pc in related if pc is opened)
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
        batch = batch_scope(p.get('body')) if state and managed_proposal(p) else None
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
                c['proposal_number'] = number
    return classified


HISTORY = {'Done','Superseded','Rejected','Revoked','Expired','Cancelled','Historical review','Closed without verification'}
AUTOMATIC = {'Awaiting CI','Awaiting proposal','Awaiting provisioning','Awaiting rollout','Provisioning','Verifying'}
NEXT_ACTION = {
    'Ready for merge': 'Administrator · merge', 'Awaiting approval': 'Administrator · authorization',
    'Awaiting credentials': 'Credential custodian', 'Blocked': 'Operator · dependency',
    'Failed': 'Operator · failure', 'CI failed': 'Operator · failure',
    'Review blocked': 'Operator · dependency', 'Draft': 'Author · review',
}


def action_fields(issue,classification,blockers=()):
    """Orthogonal administrative projection; never an authorization source.

    Only an exact-head eligible proposal requiring a registered administrator
    enters My Actions. Technical remediation belongs to its operator/author.
    """
    status=status_for(issue,classification,[])  # Dependencies do not erase state.
    native={v['name'].removeprefix('resource-state:').upper() for v in issue.get('labels',[])
            if v['name'].startswith('resource-state:')}
    if classification.get('resource_request') and issue['state']=='open' and len(native)==1:
        state=next(iter(native))
        if state in RESOURCE_STATES and state!='PENDING_APPROVAL':
            status='Verifying' if state=='VERIFIED' else RESOURCE_STATES[state]
    terminal=status in HISTORY-{'Historical review','Closed without verification'} or classification.get('parent',False)
    decision={'approve':'Approved','reject':'Rejected','historical':'Unknown'}.get(classification.get('approval'),'Pending')
    if classification.get('parent') or not (classification.get('resource_request') or classification.get('request')):
        decision='Not applicable'
    if issue.get('merged_at'):decision='Approved'
    if status in ('Rejected','Cancelled') and classification.get('approval') not in ('approve','reject'):decision=status
    owner='Automation';cause='None';action='Reconcile';intervention='No'
    if terminal:
        owner='None';action='None'
    elif blockers:
        owner='Automation';cause='Dependency';action='Wait for dependency'
    elif status in ('Ready for merge','Awaiting review'):
        owner='Owner';cause='Administrative decision';action='Review and merge';intervention='Yes'
    elif status in ('Awaiting approval','Awaiting proposal'):
        # Discovery creates proposals; the owner must not be asked to run it.
        cause='Proposal pending';action='Prepare proposal'
    elif status=='Awaiting credentials':
        owner='Credential custodian';cause='Credentials';action='Provide credential'
    elif status in ('Failed','CI failed','Review blocked','Blocked'):
        owner='Operator';cause='Technical failure' if status in ('Failed','CI failed') else 'Evidence missing'
        action='Investigate'
    elif status=='Draft':owner='Author';cause='Draft';action='Complete proposal'
    elif status=='Awaiting CI':cause='CI pending';action='Wait for CI'
    elif status in ('Historical review','Closed without verification'):
        owner='Operator';cause='Evidence missing';action='Inspect history'
    # One intervention is represented by its native PR, not two action cards.
    if classification.get('proposal_number'):intervention='No'
    return {'Operational state':status,'Administrative decision':decision,'Action owner':owner,
            'Blocker cause':cause,'Required action':action,'Owner intervention':intervention}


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
        if c['lane']!='engineering' or n==root:continue
        explicit=next((int(parent) for parent,children in groups.items() if n in children),None)
        if n in roots and explicit is None:continue
        milestone=(issues or {}).get(n,{}).get('milestone') or {}
        if explicit is not None:result[n]=explicit
        elif str(n) in config['engineering']['issues']:result[n]=root
        elif (target:=config['engineering'].get('milestone_roots',{}).get(str(milestone.get('number')))) in roots:result[n]=target
    return result


def parent_state(children):
    return 'closed' if children and all(v['state']=='closed' for v in children) else 'open'


def dependency_inventory(repo,issue):
    """Use GitHub's zero-total summary; missing/uncertain summaries still read.

    total_blocked_by includes completed blockers. Reading only blocked_by would
    lose historical dependency edges. This is projection, never authorization.
    """
    summary=issue.get('issue_dependencies_summary')
    if (isinstance(summary,dict) and type(summary.get('total_blocked_by')) is int
        and type(summary.get('blocked_by')) is int and summary['blocked_by']==summary['total_blocked_by']==0):return []
    return list(pages(f"repos/{repo}/issues/{issue['number']}/dependencies/blocked_by"))


def comment_inventory(repo,issues):
    """Live native batches, not a persisted cache of receipts or authorization."""
    result={n:[] for n,i in issues.items() if not i.get('comments',0)};failed=set()
    pending=[(n,i) for n,i in issues.items() if i.get('comments',0)]
    query='''query($ids:[ID!]!){nodes(ids:$ids){... on Issue{id comments(first:100){
      nodes{databaseId body createdAt updatedAt url author{login __typename}}
      pageInfo{hasNextPage}}}}}'''
    for offset in range(0,len(pending),20):
        batch=pending[offset:offset+20]
        native=[(n,i) for n,i in batch if i.get('node_id')]
        fallback=[n for n,i in batch if not i.get('node_id')]
        if native:
            try:
                response=gh('POST','graphql',{'query':query,'variables':{'ids':[i['node_id'] for _,i in native]}})
                if response.get('errors'):raise RuntimeError('Native comment batch not verified')
                nodes={v['id']:v for v in response['data']['nodes'] if v}
                for n,issue in native:
                    node=nodes.get(issue['node_id'])
                    if not node or 'comments' not in node:failed.add(n);continue
                    comments=node['comments']
                    if comments['pageInfo']['hasNextPage']:
                        fallback.append(n);continue  # Preserve the complete history.
                    if any(type(v['databaseId']) is not int or v['databaseId']<=0 for v in comments['nodes']):
                        raise ValueError('Native comment identity not verified')
                    result[n]=[{'id':v['databaseId'],'body':v['body'],'created_at':v['createdAt'],
                                'updated_at':v['updatedAt'],'html_url':v['url'],
                                'user':{'login':((v['author']['login']+'[bot]') if v['author']
                                        and v['author']['__typename']=='Bot' and not v['author']['login'].endswith('[bot]')
                                        else (v['author'] or {}).get('login')),
                                        'type':(v['author'] or {}).get('__typename')}} for v in comments['nodes']]
            except (OSError,ValueError,RuntimeError,KeyError,TypeError):
                failed.update(n for n,_ in native)
        for n in fallback:
            try:result[n]=list(pages(f'repos/{repo}/issues/{n}/comments'))
            except (OSError,ValueError,RuntimeError,KeyError):failed.add(n)
    return result,failed


def classify_pr(pr,config):
    if deployment:=deployment_classification(pr,proposal=True):return deployment
    raw=pr.get('body') or ''
    batch=batch_scope(raw) if managed_proposal(pr) or trusted_marker(pr,config) else None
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
            if native=={'REJECTED'}:return 'Rejected'
            if native=={'REVOKED'}:return 'Revoked'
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
    if (classification.get('historical_source') or classification.get('approval')=='historical') and native in (set(),{'PENDING_APPROVAL'}):
        return 'Historical review'
    if dependencies:return 'Blocked'
    if issue.get('draft'):return 'Draft'
    if classification.get('pr_status'):return classification['pr_status']
    if classification.get('deployment_status'):return classification['deployment_status']
    if classification.get('proposal_status'):return classification['proposal_status']
    if classification.get('approval')=='historical' and not native:return 'Historical review'
    if classification.get('approval')=='reject' and not native:return 'Rejected'
    if resource and len(native)==1:
        state=next(iter(native))
        if state=='VERIFIED':return 'Verifying'  # Issue closure is the completion receipt.
        if state=='PENDING_APPROVAL' and classification.get('approval')=='approve':return 'Awaiting provisioning'
        if state in RESOURCE_STATES:return RESOURCE_STATES[state]
    if classification.get('approval')=='approve':return 'Awaiting provisioning'
    if classification['lane']=='operations':return 'Awaiting approval' if classification.get('request',True) and not classification.get('parent') else 'Todo'
    return 'In Progress'


def verify_projection(observed,items,classification,lane,issue_classification,expected_statuses=None,expected_fields=None):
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
        if expected_fields and any(fields.get(k)!=v for k,v in expected_fields.get(n,{}).items()):
            raise RuntimeError('Project action dimensions mismatch #'+str(n))
        states[str(n)]=fields['Status']
    return states


def await_projection(project_id,items,classification,lane,issue_classification,expected_statuses,expected_fields=None):
    """Retry readback only: GitHub's Project index can lag successful mutations."""
    for attempt in range(5):
        observed=project_items(project_id)
        try:
            return verify_projection(observed,items,classification,lane,issue_classification,expected_statuses,expected_fields)
        except RuntimeError:
            if attempt==4:raise
            time.sleep(2**attempt)


def reconcile(*,with_projects=True,dry_run=False,consumer=None,environment=None):
    config=json.loads(CONFIG.read_text());repo=config['repository'];changes=[];errors=[];scope_reports=[]
    registrations=[v for env in ('dev','prd') for v in load_manifests(target_environment=env)]
    manifests={v['project_id']:v for v in registrations}
    sources={(v['project_id'],v['environment']):v for v in registrations}
    issues={v['number']:v for v in pages(f'repos/{repo}/issues?state=all') if 'pull_request' not in v}
    pulls={v['number']:v for v in pages(f'repos/{repo}/pulls?state=all')}
    pull_classified={n:classify_pr(pr,config) for n,pr in pulls.items()}
    labels={v['name'] for v in pages(f'repos/{repo}/labels')}
    wanted={'engineering':'0969da','operations':'1a7f37'}
    wanted.update({'category:'+v:'8250df' for v in config['operations']['categories'].values()})
    classified={}
    for number,issue in issues.items():
        try:classified[number]=classify(issue,config,manifests)
        except (ValueError,TypeError,KeyError,IndexError):
            errors.append({'issue':number,'status':'INVALID_METADATA'})
    classified={number:value for number,value in classified.items() if value}
    classified=request_lifecycle(issues,classified,sources=sources)
    def selected(c):
        return (c['lane']=='operations' and (not consumer or c['project_id']==consumer)
                and (not environment or c.get('environment')==environment))
    comment_cache={};dependency_cache={};failed_evidence_scopes=set()
    if with_projects:
        evidence_scopes={}
        for n,c in classified.items():
            if selected(c) and not c.get('parent'):
                scope=(c['project_id'],c.get('environment','Unspecified'))
                evidence_scopes.setdefault(scope,{})[n]=issues[n]
        for scope,candidates in evidence_scopes.items():
            observed,unreadable=comment_inventory(repo,candidates)
            comment_cache.update(observed)
            if unreadable:failed_evidence_scopes.add(scope)
            errors.extend({'issue':n,'status':'COMMENTS_NOT_VERIFIED'} for n in unreadable)
    def read_comments(number):
        if number not in comment_cache:
            comment_cache[number]=list(pages(f'repos/{repo}/issues/{number}/comments')) if issues[number].get('comments',0) else []
        return comment_cache[number]
    if with_projects:
        for number, classification in pull_classified.items():
            if selected(classification) and pulls[number]['state']=='open':
                try:classification['pr_status']=pull_status(repo,pulls[number])
                except (OSError,ValueError,RuntimeError,KeyError):
                    classification['pr_status']='Awaiting CI'
                    errors.append({'pull_request':number,'status':'CI_NOT_VERIFIED'})
        deployment_lifecycle(issues,pulls,{n:c for n,c in classified.items() if selected(c)
            and (c['project_id'],c.get('environment','Unspecified')) not in failed_evidence_scopes},pull_classified,repo=repo,read_comments=read_comments)
        classified=resource_pr_lifecycle(issues,pulls,classified,pull_classified)
    consumers=sorted({c['project_id'] for c in [*classified.values(),*pull_classified.values()] if c['lane']=='operations'})
    if any(not re.fullmatch(r'[a-z][a-z0-9_-]{2,47}',v) for v in consumers):
        raise ValueError('Invalid consumer identity in issue metadata')
    scopes=sorted({(c['project_id'],c.get('environment','Unspecified')) for c in classified.values()
                   if selected(c) and not c.get('parent')})
    if dry_run:
        from operations_hierarchy import layout
        plans=[]
        for project_id,env in scopes:
            numbers=[n for n,c in classified.items() if selected(c) and not c.get('parent')
                     and c['project_id']==project_id and c.get('environment','Unspecified')==env]
            nodes,leaves=layout(project_id,env,numbers)
            plans.append({'consumer':project_id,'environment':env,'requests':sorted(leaves),'hierarchy_nodes':len(nodes)})
        return {'status':'NOT_VERIFIED' if errors else 'PLANNED','dry_run':True,'mutations':0,
                'scopes':plans,'issues':sorted(classified),'pull_requests':sorted(pulls),'errors':errors,'api':api_metrics()}
    wanted.update({project_label(v):'0e8a16' for v in consumers})
    for name,color in wanted.items():
        if name not in labels:
            gh('POST',f'repos/{repo}/labels',{'name':name,'color':color,'description':'Classificação automática do Airflow-Management'})
            changes.append('create label '+name)
    from operations_hierarchy import reconcile_scope
    parents={};failed_scopes=set(failed_evidence_scopes)
    for project_id,env in scopes:
        try:
            result=reconcile_scope(project_id,env,issues,classified,config,changes,api=gh)
            scope_reports.append(result);parents[project_id]=result['root']
        except (OSError,ValueError,RuntimeError,KeyError):
            failed_scopes.add((project_id,env))
            errors.append({'consumer':project_id,'environment':env,'status':'HIERARCHY_NOT_VERIFIED'})
        print(json.dumps({'stage':'hierarchy','consumer':project_id,'environment':env,
                          'status':'NOT_VERIFIED' if (project_id,env) in failed_scopes else 'PASS','api':api_metrics()}))
    # Scoped retries never mutate unrelated Engineering or consumers.
    if consumer or environment:
        classified={n:c for n,c in classified.items() if selected(c)}
        pull_classified={n:c for n,c in pull_classified.items() if selected(c)}
    desired_parents=engineering_parents(classified,config,issues)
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
        number=int(number)
        if number not in classified:continue
        existing={v['number'] for v in pages(f'repos/{repo}/issues/{number}/dependencies/blocked_by')}
        for blocker in required:
            if blocker not in existing:
                gh('POST',f'repos/{repo}/issues/{number}/dependencies/blocked_by',{'issue_id':issues[blocker]['id']})
                # The inventory preceded this write; its zero summary is stale.
                issues[number].pop('issue_dependencies_summary',None)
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
    # Lifecycle is native issue state; resource closure remains the provisioner's
    # responsibility. Only managed parent issues are closed/reopened here.
    for parent in sorted(set(desired_parents.values())):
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
            try:
                project=ensure_project(config['owner'],config[lane]['project_title'],lane,repository['node_id'],changes)
                project=ensure_select(project,'Status',config['statuses'],changes)
                if lane=='operations':
                    project=ensure_select(project,'Consumer',consumers,changes)
                    project=ensure_select(project,'Category',['consumer',*config['operations']['categories'].values()],changes)
                    project=ensure_select(project,'Environment',config['operations']['environments'],changes)
                    actions=sorted(set(NEXT_ACTION.values())|{'History','Automation','Operator · triage'})
                    project=ensure_select(project,'Next action',actions,changes)
                    dimensions={
                        'Operational state':config['statuses'],
                        'Administrative decision':['Pending','Approved','Rejected','Cancelled','Unknown','Not applicable'],
                        'Action owner':['Owner','Automation','Operator','Author','Credential custodian','None'],
                        'Blocker cause':['None','Dependency','Administrative decision','Proposal pending','Credentials','Technical failure','Evidence missing','Draft','CI pending'],
                        'Required action':['None','Reconcile','Wait for dependency','Review and merge','Prepare proposal','Provide credential','Investigate','Complete proposal','Wait for CI','Inspect history'],
                        'Owner intervention':['Yes','No'],
                    }
                    for name,options in dimensions.items():project=ensure_select(project,name,options,changes)
                    visible=['Title','Consumer','Environment','Category','Operational state','Administrative decision','Action owner','Blocker cause','Required action']
                    project=ensure_view(owner['login'],project,'My Actions','TABLE_LAYOUT','is:open "Owner intervention":Yes',visible,['Environment'],[],changes)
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
                all_classified={n:c for n,c in {**classified,**pull_classified}.items()
                                if c['lane']!='operations' or (c['project_id'],c.get('environment','Unspecified')) not in failed_scopes}
                all_items={**issues,**pulls}
                reconcile_item_membership(project,items,{all_items[n]['node_id']:c['lane']==lane for n,c in all_classified.items()},changes)
                expected_statuses={};expected_fields={};unverified=set()
                for number,classification in all_classified.items():
                    if classification['lane']!=lane:continue
                    if lane=='operations' and (classification['project_id'],classification.get('environment','Unspecified')) in failed_scopes:continue
                    try:
                        if number in issues and number not in dependency_cache:
                            dependency_cache[number]=dependency_inventory(repo,issues[number])
                        blockers=[v['number'] for v in dependency_cache.get(number,[]) if v['state']!='closed']
                        item=issues.get(number,pulls.get(number))
                        values={'Status':status_for(item,classification,blockers)}
                        expected_statuses[number]=values['Status']
                        if lane=='operations':values.update(Consumer=classification['project_id'],Category=classification['category'],
                                                            Environment=operations_environment(classification,classified),
                                                            **{'Next action':next_action(values['Status'])},
                                                            **action_fields(item,classification,blockers))
                        else:values['Area']=classification['area']
                        expected_fields[number]=values
                        set_issue_fields(project,item,values,items,changes)
                    except (OSError,ValueError,RuntimeError,KeyError):
                        unverified.add(number);expected_statuses.pop(number,None);expected_fields.pop(number,None)
                        errors.append({'issue':number,'consumer':classification.get('project_id'),'environment':classification.get('environment'),'status':'PROJECT_ITEM_NOT_VERIFIED'})
                # Native readback: verify each managed item after writes. A successful
                # mutation is not by itself proof that the projection converged.
                readback=await_projection(project['id'],all_items,{n:c for n,c in all_classified.items() if n not in unverified},lane,classified,expected_statuses,expected_fields)
                project_report.append({'lane':lane,'id':project['id'],'number':project['number'],'url':project['url'],
                                       'managed_readback':readback})
            except (OSError,ValueError,RuntimeError,KeyError):
                errors.append({'lane':lane,'status':'PROJECT_NOT_VERIFIED'})
    lineage=None
    if with_projects:
        from operation_lineage import graph, publish
        revision=gh('GET',f'repos/{repo}/git/ref/heads/main')['object']['sha']
        operational={n:c for n,c in classified.items() if c['lane']=='operations' and not c.get('parent')
                     and (c['project_id'],c.get('environment','Unspecified')) not in failed_scopes}
        for n in operational:read_comments(n)
        records={}
        from validation.approval import validate_record
        for path in (ROOT/'policies/approvals').rglob('*.json'):
            if path.is_symlink():continue
            relative=path.relative_to(ROOT).as_posix()
            value=json.loads(path.read_text())
            if not validate_record(value,relative):records[relative]=value
        lineage=graph(repo,issues,pulls,operational,comment_cache,dependency_cache,revision=revision,registry_records=records,
                      historical_publishers=authority()['administrators'])
        import os
        if os.getenv('GITHUB_ACTIONS')=='true':changes.extend(publish(repo,lineage,issues,comment_cache,api=gh,errors=errors))
    return {'status':'NOT_VERIFIED' if errors else 'PASS','projects':project_report,'consumer_parents':parents,'lineage':lineage,
            'scopes':scope_reports,'errors':errors,'issues':sorted(classified),'pull_requests':sorted(pulls),'changes':changes,'mutations':len(changes),'api':api_metrics()}


def event_scope(config,known,*,event=None,name=None):
    """Narrow relevant native events; periodic/explicit reconciliation stays full."""
    import os
    name=name or os.getenv('GITHUB_EVENT_NAME')
    if name not in ('issues','pull_request_target'):return {}
    if event is None:
        path=os.getenv('GITHUB_EVENT_PATH')
        if not path:return {}
        event=json.loads(Path(path).read_text())
    value=event.get('issue') or event.get('pull_request')
    if not value:return {}
    c=classify_pr(value,config) if 'pull_request' in event else classify(value,config,known)
    if c['lane']!='operations':return {}
    return {'consumer':c['project_id'],'environment':c.get('environment')}


def write_summary(result,path):
    lines=['## Reconciliação GitOps de Operations','',f"Resultado: **{result['status']}** · mutações: {result['mutations']}",'',
           '| Consumidor | Ambiente | Estado | Pedidos |','|---|---|---|---:|']
    for scope in result.get('scopes',[]):
        count=len(scope.get('requests',[]))
        lines.append(f"| {scope['consumer']} | {scope['environment']} | {scope.get('status','PLANNED')} | {count} |")
    index=result.get('lineage') or {}
    for project in result.get('projects',[]):
        readback=project['managed_readback']
        lines+=['',f"Project [{project['lane']}]({project['url']}): {len(readback)} cartões com readback verificado."]
    lines+=['',f"Lineage: {len(index.get('nodes',{}))} nós, {len(index.get('edges',[]))} ligações bidirecionais.",
            'Chamadas API observadas: `'+json.dumps(result.get('api',{}),sort_keys=True)+'`.',
            'A apresentação não concede autorização. Os pedidos só terminam com evidência efetiva.']
    for error in result.get('errors',[]):lines.append('\n- `'+json.dumps(error,sort_keys=True)+'`')
    with Path(path).open('a') as stream:stream.write('\n'.join(lines)+'\n')


def execution_digest(result):
    """Log public change identities/counters; keep the full graph in the report."""
    return {key:result[key] for key in ('status','mutations','errors','api','changes') if key in result}


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--without-projects',action='store_true');parser.add_argument('--report')
    parser.add_argument('--summary')
    parser.add_argument('--dry-run',action='store_true');parser.add_argument('--consumer');parser.add_argument('--environment')
    args=parser.parse_args()
    config=json.loads(CONFIG.read_text())
    known={m['project_id'] for env in ('dev','prd') for m in load_manifests(target_environment=env)}
    scope=event_scope(config,known) if not args.consumer and not args.environment else {}
    result=reconcile(with_projects=not args.without_projects,dry_run=args.dry_run,
                     consumer=args.consumer or scope.get('consumer'),environment=args.environment or scope.get('environment'))
    text=json.dumps(result,indent=2,ensure_ascii=False)+'\n'
    if args.report:Path(args.report).write_text(text)
    if args.summary:write_summary(result,args.summary)
    print(json.dumps(execution_digest(result)) if args.report else text)
    raise SystemExit(1 if result['status']=='NOT_VERIFIED' else 0)
