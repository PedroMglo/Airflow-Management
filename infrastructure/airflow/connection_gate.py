"""Legacy v1 data adapter; all enforcement uses the common resource gate."""
from resource_gate import apply_gate as apply_resources
from resource_gate import pending_resources, task_instance_mutation_hook


def converted(project,states):
    if 'resource_requirements' in project:return project,states
    requests=[{'kind':'connection','id':conn_id,**value} for conn_id,value in project.get('connection_requirements',{}).items()]
    resources={project['id']+':connection:'+conn_id:value for conn_id,value in states.get('connections',{}).items()}
    return project|{'resource_requirements':requests},{**states,'resources':resources}


def pending_connections(dag_id,project,states):
    project,states=converted(project,states)
    return [v['id'] for v in pending_resources(dag_id,project,states) if v['kind']=='connection']


def apply_gate(dag,project,states):
    project,states=converted(project,states)
    return [v['id'] for v in apply_resources(dag,project,states) if v['kind']=='connection']


__all__=['apply_gate','pending_connections','task_instance_mutation_hook']
