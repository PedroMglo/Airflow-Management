"""Trusted-main resource reconciliation for native GitHub Actions.

Reads source Git objects only. Never executes consumer code, installs its
packages, evaluates issue content or runs a second scheduler/service.
"""
import argparse
import fcntl
import io
import json
import os
import shlex
import subprocess
import tarfile
import tempfile
from pathlib import Path

from airflow_api import client
from deployments import get_project, load_manifests
from provision_connections import atomic_json
from reconcile_resources import CATALOG, current_states, reconcile
from resource_requests import ROOT, authority, gh


def command(*args):
    return subprocess.check_output(list(args),text=True,stderr=subprocess.PIPE).strip()


def admission_state(states,project_id):
    fields=['status','request_sha256','expires_at','verified_until','worker_hostname','worker_boot_id','network_namespace']
    return {key:{field:value.get(field) for field in fields} for key,value in states.get('resources',{}).items()
        if value['project_id']==project_id}


def refresh_bundle_ui(project_id):
    # Immutable bundle contents can be unchanged when administrative grants
    # change. Use the supported CLI to reapply policies to serialized DAGs.
    ids=command('docker','ps','--filter','label=com.docker.compose.project=airflow-management',
        '--filter','label=com.docker.compose.service=dag-processor','--format','{{.ID}}').splitlines()
    if len(ids)!=1:raise RuntimeError('Expected one DAG processor for native reserialization')
    subprocess.run(['docker','exec',ids[0],'airflow','dags','reserialize','-B',project_id],
        check=True,capture_output=True,timeout=120)


def reviewed_main():
    repo=authority()['repository']
    branch=gh('GET',f'repos/{repo}/branches/main')
    head=command('git','-C',str(ROOT),'rev-parse','HEAD')
    if not branch.get('protected') or branch['commit']['sha']!=head:
        raise ValueError('Privileged reconciliation requires current protected main')
    if command('git','-C',str(ROOT),'rev-parse','origin/main')!=head:
        raise ValueError('Administrative source is stale; retry without changing resources')
    runs=gh('GET',f'repos/{repo}/actions/workflows/validate.yml/runs?head_sha={head}&event=push&status=success')['workflow_runs']
    if not any(r['head_sha']==head and r['head_branch']=='main' and r['conclusion']=='success' for r in runs):
        raise ValueError('Successful native CI for this exact main revision is required')
    return head


def prepare_source(p):
    parent=ROOT/'.local/resource-inputs'/p['id'];parent.mkdir(parents=True,exist_ok=True)
    cache=parent/'repository.git'
    key=ROOT/'.local/secrets'/(p['id']+'-git');hosts=ROOT/'.local/secrets/known_hosts'
    if not key.is_file() or not hosts.is_file():raise ValueError('Read-only source identity is not provisioned')
    if not cache.exists():
        subprocess.run(['git','init','--bare',str(cache)],check=True,capture_output=True)
        subprocess.run(['git','-C',str(cache),'remote','add','origin',p['repository']],check=True)
    if command('git','-C',str(cache),'remote','get-url','origin')!=p['repository']:
        raise ValueError('Source cache remote differs from administrative registration')
    ssh=shlex.join(['ssh','-F','/dev/null','-i',str(key),'-o','IdentitiesOnly=yes',
        '-o','BatchMode=yes','-o','ForwardAgent=no','-o','StrictHostKeyChecking=yes','-o','UserKnownHostsFile='+str(hosts)])
    subprocess.run(['git','-c','core.sshCommand='+ssh,'-C',str(cache),'fetch','origin',
        '+refs/heads/'+p['branch']+':refs/remotes/origin/'+p['branch']],check=True,capture_output=True)
    subprocess.run(['git','-C',str(cache),'merge-base','--is-ancestor',p['commit'],'origin/'+p['branch']],check=True,capture_output=True)
    os.environ['RESOURCE_SOURCE_REPOSITORY']=str(cache)
    target=parent/p['commit']
    marker=target/'.immutable-source.json'
    if not marker.exists():
        if target.exists():raise ValueError('Incomplete source snapshot; inspect before retrying')
        metadata=subprocess.check_output(['git','-C',str(cache),'ls-tree','-r','-l','-z',p['commit'],'--','airflow/'])
        total=0
        for entry in metadata.split(b'\0'):
            if not entry:continue
            header=entry.split(b'\t',1)[0].split()
            if header[0] not in [b'100644',b'100755']:raise ValueError('Source snapshot contains a symlink or unsupported Git object')
            total+=int(header[3])
        if total>64*1024*1024:raise ValueError('Source snapshot exceeds the reviewed 64MiB bootstrap limit')
        payload=subprocess.check_output(['git','-C',str(cache),'archive',p['commit'],'airflow'])
        temporary=Path(tempfile.mkdtemp(prefix='.extract-',dir=parent))
        with tarfile.open(fileobj=io.BytesIO(payload)) as archive:
            archive.extractall(temporary,filter='data')
        atomic_json(temporary/'.immutable-source.json',{'repository':p['repository_slug'],'commit_sha':p['commit']})
        temporary.replace(target)
    expected={'repository':p['repository_slug'],'commit_sha':p['commit']}
    if json.loads(marker.read_text())!=expected:raise ValueError('Immutable source receipt mismatch')
    return target


def run(dry_run=False):
    revision=None if dry_run else reviewed_main()
    reports=[]
    for manifest in load_manifests():
        p=get_project(manifest['project_id'])
        api=None if dry_run else client()
        active=False if dry_run else any(api('/api/v2/dags/~/dagRuns?state='+s+'&limit=1')['total_entries'] for s in ['queued','running'])
        if not p['enabled']:
            if active:
                reports.append({'project_id':p['id'],'status':'DEFERRED_DRAIN','resources_deleted':False});continue
            if not dry_run:
                states=current_states();states.setdefault('projects',{})[p['id']]={'enabled':False,'manager_commit':revision}
                atomic_json(CATALOG,states)
            reports.append({'project_id':p['id'],'status':'DISABLED','resources_deleted':False});continue
        source=prepare_source(p)
        if dry_run:
            from validation.governance import discover
            records=discover(source,p['id'],manager=True)
            reports.append({'project_id':p['id'],'commit_sha':p['commit'],'status':'VALIDATED_DATA_ONLY',
                'requests':len(records),'consumer_code_executed':False});continue
        if reviewed_main()!=revision:raise ValueError('Main changed; retry with a fresh administrative snapshot')
        if active:
            from resource_provisioning import inspect_worker
            _,worker=inspect_worker(p['id'])
            index=json.loads(command('docker','exec',worker['Id'],'cat','/opt/airflow/config/approved.json'))
            effective=next(v for v in index['projects'] if v['id']==p['id'])
            if effective['commit']!=p['commit']:
                from validation.governance import discover
                desired={(v['kind'],v['id'],v['request_sha256']) for v in discover(source,p['id'],manager=True)}
                previous={(v['kind'],v['id'],v['request_sha256']) for v in effective['resource_requirements']}
                if desired!=previous:
                    if effective.get('resource_envelopes'):
                        old_source=prepare_source(effective)
                        reconcile(p['id'],effective['commit'],old_source,effective_project=effective)
                    reports.append({'project_id':p['id'],'status':'DEFERRED_DRAIN',
                        'effective_commit':effective['commit'],'desired_commit':p['commit']});continue
        before=admission_state(current_states(),p['id'])
        states=reconcile(p['id'],p['commit'],source)
        states.setdefault('projects',{})[p['id']]={'enabled':True,'manager_commit':revision}
        atomic_json(CATALOG,states)
        if before!=admission_state(states,p['id']):refresh_bundle_ui(p['id'])
        reports.append({'project_id':p['id'],'resources':{key:value['status'] for key,value in states['resources'].items() if value['project_id']==p['id']}})
    if not dry_run:
        gh('POST',f"repos/{authority()['repository']}/actions/workflows/issue-organization.yml/dispatches",{'ref':'main'})
    return {'manager_commit':revision,'dry_run':dry_run,'projects':reports}


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--dry-run',action='store_true');args=parser.parse_args()
    lock=ROOT/'.local/deploy.lock';lock.parent.mkdir(parents=True,exist_ok=True)
    with lock.open('a') as handle:
        fcntl.flock(handle,fcntl.LOCK_EX)
        print(json.dumps(run(args.dry_run),indent=2))
