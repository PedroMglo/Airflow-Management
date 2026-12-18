"""Native Projects API, using a separate Projects-only credential."""
import os

from resource_requests import gh as repository_api


def gh(method,endpoint,payload=None):
    token=os.environ.get('PROJECTS_TOKEN')
    if not token:raise RuntimeError('A dedicated PROJECTS_TOKEN is required; no owner-keyring fallback')
    return repository_api(method,endpoint,payload,token=token)


def graphql(query,variables=None):
    result=gh('POST','graphql',{'query':query,'variables':variables or {}})
    if result.get('errors'):raise RuntimeError('GitHub Projects API rejected the operation')
    return result['data']


def project_details(project_id):
    return graphql('''query($id:ID!){node(id:$id){... on ProjectV2{id number title url readme public
        repositories(first:100){nodes{id}}
        fields(first:100){nodes{... on ProjectV2Field{id databaseId name} ... on ProjectV2SingleSelectField{id databaseId name options{id name color description}}}}
        views(first:100){nodes{id number name layout filter groupByFields(first:20){nodes{... on ProjectV2Field{id} ... on ProjectV2SingleSelectField{id}}} verticalGroupByFields(first:20){nodes{... on ProjectV2Field{id} ... on ProjectV2SingleSelectField{id}}}}}
    }}}''',{'id':project_id})['node']


def ensure_project(owner,title,key,repository_id,changes):
    marker='<!-- airflow-management-project:'+key+' -->'
    data=graphql('''query($owner:String!){user(login:$owner){id projectsV2(first:100){nodes{id title readme}}}}''',{'owner':owner})['user']
    project=next((p for p in data['projectsV2']['nodes'] if marker in (p['readme'] or '')),None)
    if project is None:
        project=graphql('''mutation($owner:ID!,$title:String!){createProjectV2(input:{ownerId:$owner,title:$title}){projectV2{id}}}''',{'owner':data['id'],'title':title})['createProjectV2']['projectV2']
        changes.append('create project '+title)
    details=project_details(project['id'])
    readme=marker+'\n\nGerido automaticamente pelo Airflow-Management. Classificação e acompanhamento apenas; este Project não concede autorizações.'
    if details['title']!=title or details['public'] or details['readme']!=readme:
        graphql('''mutation($id:ID!,$title:String!,$readme:String!){updateProjectV2(input:{projectId:$id,title:$title,readme:$readme,public:false}){projectV2{id}}}''',{'id':project['id'],'title':title,'readme':readme})
        changes.append('configure project '+title)
    # Existing native links need no new repository authorization. The dedicated
    # Projects credential cannot write repositories, even for an idempotent link.
    if repository_id not in {r["id"] for r in details["repositories"]["nodes"]}:
        graphql('''mutation($project:ID!,$repository:ID!){linkProjectV2ToRepository(input:{projectId:$project,repositoryId:$repository}){clientMutationId}}''',{'project':project['id'],'repository':repository_id})
    return project_details(project['id'])


def ensure_select(project,name,options,changes):
    current=next((f for f in project['fields']['nodes'] if f.get('name')==name),None)
    colors=['GRAY','BLUE','YELLOW','RED','GREEN','PURPLE','ORANGE','PINK']
    if current is None:
        values=[{'name':value,'color':colors[i%len(colors)],'description':''} for i,value in enumerate(options)]
        graphql('''mutation($id:ID!,$name:String!,$options:[ProjectV2SingleSelectFieldOptionInput!]){createProjectV2Field(input:{projectId:$id,name:$name,dataType:SINGLE_SELECT,singleSelectOptions:$options}){projectV2Field{... on ProjectV2SingleSelectField{id}}}}''',{'id':project['id'],'name':name,'options':values})
        changes.append('create field '+name)
    else:
        existing={v['name'].casefold() for v in current['options']}
        missing=[v for v in options if v.casefold() not in existing]
        if missing:
            values=[{k:v[k] for k in ['id','name','color','description']} for v in current['options']]
            values.extend({'name':value,'color':colors[(len(values)+i)%len(colors)],'description':''} for i,value in enumerate(missing))
            graphql('''mutation($id:ID!,$options:[ProjectV2SingleSelectFieldOptionInput!]){updateProjectV2Field(input:{fieldId:$id,singleSelectOptions:$options}){projectV2Field{... on ProjectV2SingleSelectField{id}}}}''',{'id':current['id'],'options':values})
            changes.append('extend field '+name)
        else:return project
    return project_details(project['id'])


def ensure_view(owner_id,project,name,layout,filter_query,visible,group,vertical,changes):
    fields={f['name']:f for f in project['fields']['nodes'] if f}
    selected=[fields[key]['id'] for key in visible if key in fields]
    current=next((v for v in project['views']['nodes'] if v['name']==name),None)
    wanted_group=[fields[key]['id'] for key in group]
    wanted_vertical=[fields[key]['id'] for key in vertical]
    grouped=(current and [v['id'] for v in current['groupByFields']['nodes']]==wanted_group
        and [v['id'] for v in current['verticalGroupByFields']['nodes']]==wanted_vertical)
    if current is None or not grouped:
        # REST supports native grouping on create. GraphQL's update input does
        # not expose grouping. Replace only this managed view when grouping drifts;
        # cards, issues, hierarchy, project IDs and approvals are never removed.
        suffix=' (reconciliar)' if current else ''
        response=gh('POST',f"users/{owner_id}/projectsV2/{project['number']}/views",{
            'name':name+suffix,'layout':layout.lower().replace('_layout',''),'filter':filter_query,
            'visible_fields':[fields[key]['databaseId'] for key in visible if key in fields],
            'group_by':[fields[key]['databaseId'] for key in group],
            'vertical_group_by':[fields[key]['databaseId'] for key in vertical]})
        new=response.get('value',response)
        if current:
            graphql('''mutation($id:ID!){deleteProjectV2View(input:{viewId:$id}){clientMutationId}}''',{'id':current['id']})
            graphql('''mutation($id:ID!,$name:String!){updateProjectV2View(input:{viewId:$id,name:$name}){projectV2View{id}}}''',{'id':new['node_id'],'name':name})
        changes.append('configure view '+name)
    elif current['layout']!=layout or (current['filter'] or '')!=filter_query:
        graphql('''mutation($id:ID!,$layout:ProjectV2ViewLayout,$filter:String!,$fields:[ID!]){updateProjectV2View(input:{viewId:$id,layout:$layout,filter:$filter,configuration:{visibleFieldIds:$fields}}){projectV2View{id}}}''',{'id':current['id'],'layout':layout,'filter':filter_query,'fields':selected})
        changes.append('update view '+name)
    else:return project
    return project_details(project['id'])


def project_items(project_id):
    result=[];cursor=None
    while True:
        data=graphql('''query($id:ID!,$cursor:String){node(id:$id){... on ProjectV2{items(first:100,after:$cursor){nodes{id isArchived content{... on Issue{id number state} ... on PullRequest{id number state}} fieldValues(first:30){nodes{... on ProjectV2ItemFieldSingleSelectValue{name field{... on ProjectV2SingleSelectField{id name}}}}}} pageInfo{hasNextPage endCursor}}}}}''',{'id':project_id,'cursor':cursor})['node']['items']
        result.extend(data['nodes'])
        if not data['pageInfo']['hasNextPage']:return result
        cursor=data['pageInfo']['endCursor']


def reconcile_item_membership(project,items,desired,changes):
    """Archive only misplaced managed repository items; preserve cards and history."""
    for item in items:
        content=(item.get('content') or {}).get('id')
        if content not in desired:continue
        archived=bool(item.get('isArchived'))
        if desired[content]==archived:
            action='unarchiveProjectV2Item' if archived else 'archiveProjectV2Item'
            graphql('mutation($project:ID!,$item:ID!){'+action+'(input:{projectId:$project,itemId:$item}){clientMutationId}}',{'project':project['id'],'item':item['id']})
            item['isArchived']=not archived
            changes.append(action+' '+item['id'])


def set_issue_fields(project,issue,values,items,changes):
    item=next((v for v in items if v.get('content') and v['content'].get('id')==issue['node_id']),None)
    if item is None:
        created=graphql('''mutation($project:ID!,$issue:ID!){addProjectV2ItemById(input:{projectId:$project,contentId:$issue}){item{id}}}''',{'project':project['id'],'issue':issue['node_id']})['addProjectV2ItemById']['item']
        item={'id':created['id'],'content':{'id':issue['node_id']},'fieldValues':{'nodes':[]}}
        items.append(item);changes.append('add issue #'+str(issue['number']))
    current={v['field']['name']:v['name'] for v in item['fieldValues']['nodes'] if v.get('field')}
    fields={v['name']:v for v in project['fields']['nodes'] if v and 'options' in v}
    pending=[]
    for name,value in values.items():
        field=fields[name];option=next((v for v in field['options'] if v['name'].casefold()==value.casefold()),None)
        if option is None:raise ValueError('Missing native Project field option')
        if current.get(name,'').casefold()==value.casefold():continue
        pending.append((name,value,field['id'],option['id']))
    if not pending:return
    # Native GraphQL aliases batch fields of one card. Authorization/liveness is
    # still read back; a partial mutation is retried from observed native state.
    variables={'project':project['id'],'item':item['id']};declarations=['$project:ID!','$item:ID!'];mutations=[]
    for i,(_,_,field,option) in enumerate(pending):
        declarations.extend([f'$field{i}:ID!',f'$option{i}:String!'])
        variables.update({f'field{i}':field,f'option{i}':option})
        mutations.append(f'f{i}:updateProjectV2ItemFieldValue(input:{{projectId:$project,itemId:$item,fieldId:$field{i},value:{{singleSelectOptionId:$option{i}}}}}){{projectV2Item{{id}}}}')
    graphql('mutation('+','.join(declarations)+'){'+''.join(mutations)+'}',variables)
    for name,value,_,_ in pending:
        changes.append('set #'+str(issue['number'])+' '+name+'='+value)
    item['fieldValues']['nodes']=[{'field':{'name':name},'name':value} for name,value in (current|values).items()]
