"""Generate immutable project index + native Airflow config from GitOps manifests.

Reads only Git objects/YAML/JSON. Never imports or executes consumer code.
Consumer checkouts are transient validation inputs, never manager source code.
"""
import argparse
import hashlib
import json
import os
import subprocess
from pathlib import Path

from catalog import render
from dbt_profiles import DbtPostgresMetadataNotProvisioned
from dbt_profiles import write as write_dbt_profile
from deployments import _read_json, load_manifests, project_binding, validate_manifest
from platform_environment import environment, state_root
from resource_requests import authority, envelope, fetch_request, git_file, source
from workload import deployment_envelopes, groups, overlay

from validation.governance import discover_security, fingerprint, load

ROOT=Path(__file__).resolve().parents[1]


class ExecutionProfileNotProvisioned(ValueError):
    """The environment has no usable execution profile assignment."""


def generate(sources,output,*,manifests=None,index_only=False):
    projects=[]
    for manifest in load_manifests() if manifests is None else manifests:
        validate_manifest(manifest)
        p=project_binding(manifest)
        policy=authority()
        profile_id = policy['project_profiles'].get(p['id'])
        assigned = policy['execution_profiles'].get(profile_id)
        if assigned is None:
            raise ExecutionProfileNotProvisioned('EXECUTION_PROFILE_NOT_PROVISIONED')
        p['execution_queue']=assigned['queue']
        if not p['enabled']:
            projects.append(p);continue
        if p['id'] not in sources:raise ValueError('Missing authorized source repository: '+p['id'])
        os.environ['RESOURCE_SOURCE_REPOSITORY']=str(Path(sources[p['id']]).resolve())
        if p['commit'] not in source(p,['rev-list','origin/'+p['branch']]).splitlines():
            raise ValueError('Selected immutable commit is not published on authorized source branch')
        project_manifest=load(git_file(p,p['commit'],'airflow/project.yml'))
        if p['environment']!='conformance':
            selected=project_manifest['components']
            if not isinstance(selected,list) or not set(selected)<=set(p['components']):
                raise ValueError('Component outside administrative registration')
            p['components']=selected
        names=source(p,['ls-tree','-r','--name-only',p['commit'],'--','airflow/']).splitlines()
        declarations={}
        for name in names:
            if not name.startswith(('airflow/contracts/','airflow/connections/')) or name.endswith('/.gitkeep'):
                continue
            value=fetch_request(p,p['commit'],name)
            item=envelope(p,p['commit'],name,value)
            key=item['kind']+':'+item['id']
            if key in declarations and declarations[key]['request_sha256']!=item['request_sha256']:
                raise ValueError('Conflicting contract aliases')
            declarations[key]=item
        # Select the runtime requested by this immutable source revision. The
        # matching Runtime Contract, audit and administrative approval remain
        # mandatory gates; a legacy default must not pin every future revision.
        requested_runtime=project_manifest.get('resources',{}).get('runtime')
        runtime_ids=[v['id'] for v in declarations.values() if v['kind']=='runtime']
        if runtime_ids != [requested_runtime]:
            raise ValueError('Project requires exactly one matching Runtime Contract')
        p['runtime_id']=requested_runtime
        p['resource_requirements']=[{'kind':v['kind'],'id':v['id'],'request_sha256':v['request_sha256'],
            'required_by':v['request']['request']['required_by']} for v in declarations.values()]
        # Retain approved resource provenance with each immutable code/runtime
        # export, so a newer desired deployment cannot replace an active run's
        # resource identities while it drains.
        p['resource_envelopes']=list(declarations.values())
        runtimes={v['id']:{'image':v['request']['runtime']['image'],**v['bindings']} for v in declarations.values() if v['kind']=='runtime'}
        for extra in discover_security(p['id'],runtimes,environment=p['environment']):
            p['resource_requirements'].append({'kind':extra['kind'],'id':extra['id'],'request_sha256':extra['request_sha256'],'required_by':extra['contract']['request']['required_by']})
            policy_inputs=['policies/resource-authority.json','policies/runtime-images.json',extra['path']]
            if dependency_audit:=extra['bindings'].get('dependency_audit'):
                policy_inputs.append(dependency_audit['path'])
            policy_commit=subprocess.check_output(['git','-C',str(ROOT),'log','--first-parent','-1','--format=%H',
                'origin/main','--',*policy_inputs],text=True).strip()
            value=fetch_request(p,policy_commit,extra['path'])
            item=envelope(p,policy_commit,extra['path'],value)
            if item['request_sha256']!=extra['request_sha256']:
                raise ValueError('Security exception binding differs from published manager evidence')
            p['resource_envelopes'].append(item)
        p['allowed_connections']=sorted(v['id'] for v in declarations.values() if v['kind']=='connection')
        p['allowed_pools']=sorted({v['request']['resource']['pool'] for v in declarations.values() if v['kind']=='resource'} or p['allowed_pools'])
        lock=git_file(p,p['commit'],'airflow/requirements.lock')
        p['requirements_lock_sha256']=hashlib.sha256(lock).hexdigest()
        p['requirements_sha256']=hashlib.sha256(git_file(p,p['commit'],'airflow/requirements.txt')).hexdigest()
        # The complete aggregate records the code/runtime/resource association.
        p['deployment_sha256']=fingerprint('deployment',{
            'manifest':manifest,'resource_fingerprints':sorted(r['request_sha256'] for r in p['resource_requirements'])})
        projects.append(p)
    return write_artifacts(projects,sources,output,index_only=index_only)


def write_artifacts(projects,sources,output,*,index_only=False):
    """The effective index may retain a previous approved project while another upgrades."""
    result={'schema':1,'projects':projects}
    target=Path(output);target.mkdir(parents=True,exist_ok=True)
    if index_only:
        # Native administrative preview only: no mounts, operational profiles,
        # credentials, resource provisioners or active catalogs are changed.
        (target/'project-index.json').write_text(json.dumps(result,indent=2)+'\n')
        render(result,target/'airflow.cfg',production=environment()['id']=='prd')
        return result
    (target/'openlineage.yml').write_bytes((ROOT/'infrastructure/lineage/openlineage.yml').read_bytes())
    for p in projects:
        if p['enabled'] and 'dbt' in p['components']:
            os.environ['RESOURCE_SOURCE_REPOSITORY']=str(Path(sources[p['id']]).resolve())
            if 'deployment_resource_hashes' in p:
                public=deployment_envelopes(p)
                p['dbt_profile_ready']=any(item['kind']=='connection' and item['id']==p.get('dbt_connection_id')
                                           for item in public)
                if not p['dbt_profile_ready']:continue
                try:
                    write_dbt_profile(p,git_file(p,p['commit'],'airflow/dbt/dbt_project.yml'),authority(),target/'dbt-profiles')
                except DbtPostgresMetadataNotProvisioned:
                    p['dbt_profile_ready']=False
            else:
                write_dbt_profile(p,git_file(p,p['commit'],'airflow/dbt/dbt_project.yml'),authority(),target/'dbt-profiles')
    (target/'project-index.json').write_text(json.dumps(result,indent=2)+'\n')
    (target/'workloads.json').write_text(json.dumps(overlay(projects,authority()),indent=2)+'\n')
    render(result,target/'airflow.cfg',production=environment()['id']=='prd')
    layouts={'control':projects,'worker':[],**{name:group['projects'] for name,group in groups(projects,authority()).items()}}
    for name,selected in layouts.items():
        folder=target/'runtime-config'/name
        folder.mkdir(parents=True,exist_ok=True)
        (folder/'approved.json').write_text(json.dumps({'schema':1,'projects':selected},indent=2)+'\n')
        render({'projects':selected},folder/'airflow.cfg',production=environment()['id']=='prd')
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--source',action='append',default=[],help='project_id=/authorized/git/checkout')
    parser.add_argument('--output',default=str(state_root(root=ROOT)/'generated/release'))
    parser.add_argument('--manifest',action='append',default=[],help='Validate and render explicit native proposals offline; never apply them')
    parser.add_argument('--index-only',action='store_true',help='Render only the native index and bundle configuration, without operational resource layouts')
    args=parser.parse_args()
    mappings=dict(value.split('=',1) for value in args.source)
    generated=generate(mappings,args.output,manifests=[validate_manifest(_read_json(Path(p))) for p in args.manifest] if args.manifest else None,index_only=args.index_only)
    print(json.dumps({'projects':[{'project_id':p['id'],'commit_sha':p['commit'],'enabled':p['enabled'],
        'deployment_sha256':p.get('deployment_sha256')} for p in generated['projects']]},indent=2))
