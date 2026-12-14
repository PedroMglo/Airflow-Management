"""Continuous native GitHub issue hierarchy/Projects reconciliation.

Administrative projection only: no contracts, approvals, deployments, credentials
or effective resource permissions are changed by this script.
"""
import argparse
import hashlib
import json
import re
from pathlib import Path

from approval_registry import record_path
from authorization_batch import batch_scope
from deployments import load_manifests
from github_projects import (
    ensure_project,
    ensure_select,
    ensure_view,
    project_items,
    set_issue_fields,
)
from resource_requests import LEGACY_MARKER, MARKER, gh, marker_item, normalized, pages

ROOT=Path(__file__).resolve().parents[1]
CONFIG=ROOT/'policies/issue-organization.json'
PARENT_MARKER='<!-- airflow-consumer-operations:'
PR_MARKER='<!-- resource-authorization '


def project_label(project_id):
    value='project:'+project_id
    return value if len(value)<=50 else value[:41]+'-'+hashlib.sha256(value.encode()).hexdigest()[:8]


def classify(issue,config,known):
    if deployment:=deployment_classification(issue):return deployment
    if str(issue['number']) in config['engineering']['issues']:
        return {'lane':'engineering','area':config['engineering']['issues'][str(issue['number'])]}
    raw=issue.get('body') or ''
    if raw.startswith(PARENT_MARKER):
        value=json.loads(raw[len(PARENT_MARKER):raw.index(' -->')])
        return {'lane':'operations','project_id':value['project_id'],'parent':True,'category':'consumer'}
    if raw.startswith((MARKER,LEGACY_MARKER)):
        item=normalized(marker_item(issue))
        if item['request']['request']['project_id']!=item['project_id']:raise ValueError('Issue project scope mismatch')
        category=config['operations']['categories'].get(item['kind'])
        if category:return {'lane':'operations','project_id':item['project_id'],'category':category,'parent':False}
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
    # Compare request identities, not arbitrary title/label text. Historical
    # issues remain open for review; this projection closes/deletes no resources.
    requests={n:normalized(marker_item(i)) for n,i in issues.items()
        if (i.get('body') or '').startswith((MARKER,LEGACY_MARKER))}
    latest={}
    for number,item in requests.items():
        key=(item.get('environment','conformance'),item['project_id'],item['kind'],item['id'])
        latest[key]=max(number,latest.get(key,0))
    for number,item in requests.items():
        value=classified.get(number)
        if not value:continue
        decision=approval_display(item)
        if decision:value['approval']=decision
        elif latest[(item.get('environment','conformance'),item['project_id'],item['kind'],item['id'])]>number:
            value['approval']='historical'
    return classified


def deployment_classification(item):
    if (item.get('user') or {}).get('login')!='github-actions[bot]':return None
    match=re.match(r'^<!-- platform-deployment ([a-z][a-z0-9-]{2,47}) (development|production) [0-9a-f]{64} -->',item.get('body') or '')
    if match:
        return {'lane':'operations','project_id':match[1],'parent':False,'request':True,
                'environment':match[2],'category':'deployments'}


def engineering_parents(classified,config):
    root=config['engineering']['parent_issue']
    groups=config['engineering'].get('groups',{})
    return {n:next((int(parent) for parent,children in groups.items() if n in children),root)
            for n,c in classified.items() if c['lane']=='engineering' and n!=root}


def parent_state(children):
    return 'closed' if children and all(v['state']=='closed' for v in children) else 'open'


def classify_pr(pr,config):
    if deployment:=deployment_classification(pr):return deployment
    raw=pr.get('body') or ''
    batch=batch_scope(raw)
    if batch:return {'lane':'operations','project_id':batch[1],'environment':batch[0],'category':'consumer','request':True,'parent':False}
    match=re.match(r'^<!-- resource-authorization ([a-z][a-z0-9_-]{2,47}):(connection|runtime|resource|access|security_exception):([a-z0-9_-]+):([0-9a-f]{64}):(approve|reject) -->',raw)
    if match:
        return {'lane':'operations','project_id':match[1],
            'category':config['operations']['categories'][match[2]],'request':True,'parent':False}
    return {'lane':'engineering','area':'General'}


def status_for(issue,classification,dependencies):
    if issue['state']=='closed':return 'Done'
    if dependencies:return 'Blocked'
    if classification.get('approval') in ['reject','historical']:return 'Blocked'
    if classification.get('approval')=='approve':return 'In Progress'
    if classification['lane']=='operations':return 'Awaiting approval' if classification.get('request',True) and not classification.get('parent') else 'Todo'
    return 'In Progress'


def reconcile(*,with_projects=True):
    config=json.loads(CONFIG.read_text());repo=config['repository'];changes=[]
    manifests={v['project_id']:v for v in load_manifests()}
    issues={v['number']:v for v in pages(f'repos/{repo}/issues?state=all') if 'pull_request' not in v}
    pulls={v['number']:v for v in pages(f'repos/{repo}/pulls?state=all')}
    pull_classified={n:classify_pr(pr,config) for n,pr in pulls.items()}
    labels={v['name'] for v in pages(f'repos/{repo}/labels')}
    wanted={'engineering':'0969da','operations':'1a7f37'}
    wanted.update({'category:'+v:'8250df' for v in config['operations']['categories'].values()})
    classified={number:classify(issue,config,manifests) for number,issue in issues.items()}
    classified={number:value for number,value in classified.items() if value}
    classified=request_lifecycle(issues,classified)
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
        milestone=next((issues[n]['milestone']['number'] for n in candidates if issues[n].get('milestone')),None)
        payload={'title':project_id+' — Operations','body':body,'labels':['operations',project_label(project_id)]}
        if milestone:payload['milestone']=milestone
        issue=gh('POST',f'repos/{repo}/issues',payload)
        issues[issue['number']]=issue;classified[issue['number']]=classify(issue,config,manifests)
        parents[project_id]=issue['number'];changes.append('create consumer parent #'+str(issue['number']))
    desired_parents=engineering_parents(classified,config)
    desired_parents.update({n:parents[c['project_id']] for n,c in classified.items() if c['lane']=='operations' and not c.get('parent')})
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
    # Lifecycle is native issue state; resource closure remains the provisioner's
    # responsibility. Only managed parent issues are closed/reopened here.
    for parent in [*set(desired_parents.values()),*parents.values()]:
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
                visible=['Title','Consumer','Category','Status','Milestone']
                project=ensure_view(owner['login'],project,'Por consumidor','BOARD_LAYOUT','',visible,['Consumer'],['Status'],changes)
                project=ensure_view(owner['login'],project,'Aprovações','TABLE_LAYOUT','Status:"Awaiting approval"',visible,['Consumer'],[],changes)
                project=ensure_view(owner['login'],project,'Por categoria','TABLE_LAYOUT','is:open',visible,['Category'],[],changes)
            else:
                project=ensure_select(project,'Area',sorted({'General',*config[lane]['issues'].values()}),changes)
                visible=['Title','Area','Status','Milestone']
                project=ensure_view(owner['login'],project,'Engineering','BOARD_LAYOUT','',visible,['Area'],['Status'],changes)
                project=ensure_view(owner['login'],project,'Bloqueios','TABLE_LAYOUT','Status:Blocked',visible,[],[],changes)
            items=project_items(project['id'])
            for number,classification in {**classified,**pull_classified}.items():
                if classification['lane']!=lane:continue
                blockers=[v['number'] for v in pages(f'repos/{repo}/issues/{number}/dependencies/blocked_by') if v['state']!='closed'] if number in issues else []
                item=issues.get(number,pulls.get(number))
                values={'Status':status_for(item,classification,blockers)}
                if lane=='operations':values.update(Consumer=classification['project_id'],Category=classification['category'])
                else:values['Area']=classification['area']
                set_issue_fields(project,item,values,items,changes)
            project_report.append({'lane':lane,'id':project['id'],'number':project['number'],'url':project['url']})
    return {'status':'PASS','projects':project_report,'consumer_parents':parents,'issues':sorted(classified),'pull_requests':sorted(pulls),'changes':changes,'mutations':len(changes)}


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--without-projects',action='store_true');parser.add_argument('--report')
    args=parser.parse_args();result=reconcile(with_projects=not args.without_projects);text=json.dumps(result,indent=2,ensure_ascii=False)+'\n'
    if args.report:Path(args.report).write_text(text)
    print(text)
