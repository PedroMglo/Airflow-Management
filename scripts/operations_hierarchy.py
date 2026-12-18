"""Bounded native issue hierarchy. Presentation only, with no grant authority."""
import hashlib
import json

from resource_requests import gh, pages

MARKER='<!-- airflow-consumer-operations:'
FANOUT=80  # Keep headroom under GitHub's 100 direct sub-issues.


def project_label(project_id):
    value='project:'+project_id
    return value if len(value)<=50 else value[:41]+'-'+hashlib.sha256(value.encode()).hexdigest()[:8]


def key_for(value):
    key=(value['project_id'],)
    if value.get('environment'):key+=(value['environment'],)
    if 'level' in value:key+=(value['level'],value['segment'])
    return key


def descriptor(key):
    result={'project_id':key[0]}
    if len(key)>1:result['environment']=key[1]
    if len(key)>2:result.update(level=key[2],segment=key[3])
    return result


def layout(project,environment,numbers,existing=()):
    """Stable number ranges, independent of status/order/other consumers.

    Add radix levels as history grows; IDs of existing ranges never change.
    Root + environment + at most five range levels + leaf respects depth 8.
    """
    segments={(n-1)//FANOUT for n in numbers}
    segments.update(k[3]*FANOUT**k[2] for k in existing if len(k)==4)
    if not segments:return {},{}
    highest=max(segments);level=0
    while highest>=FANOUT:
        highest//=FANOUT;level+=1
    if level>4:raise ValueError('Native hierarchy depth capacity exceeded')
    nodes={(project,environment):(project,)};leaves={}
    for segment in segments:
        for depth in range(level+1):
            key=(project,environment,depth,segment//FANOUT**depth)
            parent=((project,environment,depth+1,segment//FANOUT**(depth+1))
                    if depth<level else (project,environment))
            nodes[key]=parent
    for number in numbers:leaves[number]=(project,environment,0,(number-1)//FANOUT)
    return nodes,leaves


def ensure_node(key,issues,classified,config,changes,*,api=gh):
    found=[n for n,c in classified.items() if c.get('parent') and key_for(c)==key]
    if len(found)>1:raise ValueError('Duplicate managed hierarchy identity')
    if found:return found[0]
    label=project_label(key[0])
    title=key[0]+' — Operations'
    if len(key)>1:title+=' / '+key[1]
    if len(key)>2:
        width=FANOUT**(key[2]+1);start=key[3]*width+1
        title+=f' / #{start}–#{start+width-1}'
    body=(MARKER+json.dumps(descriptor(key),sort_keys=True)+' -->\n\n'
          'Agregação operacional por consumidor e ambiente. Não concede autorização. '
          'Conserva os pedidos e o histórico; fecha apenas quando todos os sub-issues terminarem.')
    issue=api('POST',f"repos/{config['repository']}/issues",{
        'title':title,'body':body,'labels':['operations',label]})
    number=issue['number'];issues[number]=issue
    classified[number]={'lane':'operations','parent':True,'category':'consumer',**descriptor(key)}
    changes.append('create hierarchy #'+str(number))
    return number


def reconcile_scope(project,environment,issues,classified,config,changes,*,api=gh):
    """Move leaves first, freeing a saturated legacy root before adding groups.

    Every write is preceded by readback. A later run resumes completed moves.
    Unmanaged parents are never replaced. Milestones and request state untouched.
    """
    repo=config['repository'];prefix=f'repos/{repo}/issues'
    numbers=[n for n,c in classified.items() if c['lane']=='operations' and not c.get('parent')
             and c['project_id']==project and c.get('environment','Unspecified')==environment]
    existing=[key_for(c) for c in classified.values() if c.get('parent')
              and c['project_id']==project and c.get('environment')==environment]
    nodes,leaves=layout(project,environment,numbers,existing)
    root=ensure_node((project,),issues,classified,config,changes,api=api)
    ids={(project,):root}
    for key in sorted(nodes,key=lambda k:(len(k),k)):
        ids[key]=ensure_node(key,issues,classified,config,changes,api=api)
    desired={n:ids[k] for n,k in leaves.items()}
    desired.update({ids[k]:ids[parent] for k,parent in nodes.items()})
    managed={n for n,c in classified.items() if c.get('parent') and c['project_id']==project}
    children={n:list(pages(f'{prefix}/{n}/sub_issues',api=api)) for n in ids.values()}
    parents={child['number']:n for n,values in children.items() for child in values}
    # Leaf first, then small ranges, then environment. This frees #225 at 100.
    order=sorted(desired,key=lambda n: (classified[n].get('parent',False),
                 classified[n].get('level',5),n))
    for number in order:
        parent=desired[number]
        if parents.get(number)==parent:continue
        if len(children[parent])>=100:raise ValueError('Target hierarchy capacity occupied; preserve external children')
        fresh=api('GET',f'{prefix}/{number}')
        if fresh['body']!=issues[number]['body']:raise ValueError('Issue changed during hierarchy reconciliation')
        if number not in parents:
            from urllib.error import HTTPError
            try:old=api('GET',f'{prefix}/{number}/parent')
            except HTTPError as exc:
                if exc.code!=404:raise
                old=None
            if old and old['number'] not in managed:
                raise ValueError('Unmanaged parent requires explicit migration')
        api('POST',f'{prefix}/{parent}/sub_issues',{'sub_issue_id':fresh['id'],'replace_parent':True})
        observed=api('GET',f'{prefix}/{number}/parent')
        if not observed or observed['number']!=parent:raise RuntimeError('Hierarchy readback did not converge')
        old_parent=parents.get(number)
        if old_parent in children:children[old_parent]=[v for v in children[old_parent] if v['number']!=number]
        children[parent].append(fresh);parents[number]=parent
        changes.append(f'parent #{number} -> #{parent}')
    # Bottom-up aggregation includes unmanaged native children as well.
    for number in sorted(ids.values(),key=lambda n:(-len(key_for(classified[n])),classified[n].get('level',5))):
        expected='closed' if children[number] and all(v['state']=='closed' for v in children[number]) else 'open'
        if issues[number]['state']==expected:continue
        # Re-read native children/parent before a state change, not for a no-op.
        values=list(pages(f'{prefix}/{number}/sub_issues',api=api))
        state='closed' if values and all(v['state']=='closed' for v in values) else 'open'
        fresh=api('GET',f'{prefix}/{number}')
        if fresh['state']!=state:
            payload={'state':state}
            if state=='closed':payload['state_reason']='completed'
            issues[number]=api('PATCH',f'{prefix}/{number}',payload)
            for group in children.values():
                for child in group:
                    if child['number']==number:child.update(issues[number])
            changes.append(f'set parent #{number} {state}')
    return {'consumer':project,'environment':environment,'root':root,'parents':desired,
            'requests':sorted(numbers),'status':'PASS'}
