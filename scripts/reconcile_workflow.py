"""Trusted-main resource reconciliation for native GitHub Actions.

Reads source Git objects only. Never executes consumer code, installs its
packages, evaluates issue content or runs a second scheduler/service.
"""
import argparse
import fcntl
import hashlib
import io
import json
import os
import shlex
import subprocess
import tarfile
import tempfile
from pathlib import Path

from airflow_api import active_runs, client
from approval_registry import StaleAdministrativeSnapshot, require_approval_snapshot
from deployments import load_manifests, project_binding
from platform_environment import compose_project, state_root
from provision_connections import atomic_json
from reconcile_resources import CATALOG, current_states, reconcile
from resource_requests import ROOT, authority, gh
from source_access import app_key_path, cache_directory, fetch_app_source


def command(*args):
    return subprocess.check_output(list(args),text=True,stderr=subprocess.PIPE).strip()


def admission_state(states,project_id):
    fields=['status','environment','request_sha256','expires_at','verified_until','worker_hostname','worker_boot_id','network_namespace']
    return {key:{field:value.get(field) for field in fields} for key,value in states.get('resources',{}).items()
        if value['project_id']==project_id}


def refresh_bundle_ui(project_id):
    # Immutable bundle contents can be unchanged when administrative grants
    # change. Use the supported CLI to reapply policies to serialized DAGs.
    ids=command('docker','ps','--filter','label=com.docker.compose.project='+compose_project(),
        '--filter','label=com.docker.compose.service=dag-processor','--format','{{.ID}}').splitlines()
    if len(ids)!=1:raise RuntimeError('Expected one DAG processor for native reserialization')
    subprocess.run(['docker','exec',ids[0],'airflow','dags','reserialize','-B',project_id],
        check=True,capture_output=True,timeout=120)


class PendingAdministrativeCI(ValueError):
    """The selected main revision is still awaiting its native CI."""


def reviewed_main():
    repo=authority()['repository']
    branch=gh('GET',f'repos/{repo}/branches/main')
    head=command('git','-C',str(ROOT),'rev-parse','HEAD')
    if not branch.get('protected'):raise ValueError('Protected main required')
    require_approval_snapshot(head,branch['commit']['sha'])
    runs=gh('GET',f'repos/{repo}/actions/workflows/validate.yml/runs?head_sha={head}&event=push')['workflow_runs']
    selected=[r for r in runs if r['head_sha']==head and r['head_branch']=='main']
    if not selected or (selected[0].get('status') not in (None,'completed') and selected[0].get('conclusion')!='success'):
        raise PendingAdministrativeCI('Successful native CI for this exact main revision is pending')
    if selected[0]['conclusion']!='success':
        raise ValueError('Successful native CI for this exact main revision is required')
    return head


def bundle_tree(cache, commit):
    metadata = subprocess.check_output(['git','-C',str(cache),'ls-tree','-r','-l','-z',commit,'--','airflow'])
    tree = {}
    total = 0
    for entry in metadata.split(b'\0'):
        if not entry:
            continue
        header, name = entry.split(b'\t',1)
        mode, _, oid, size = header.split()
        if mode not in (b'100644', b'100755') or not name.startswith(b'airflow/'):
            raise ValueError('Bundle contains a symlink, submodule or unsupported Git object')
        total += int(size)
        tree[name.decode()] = oid.decode()
    if not tree or total > 64*1024*1024:
        raise ValueError('Empty bundle or source exceeds the reviewed 64MiB limit')
    return tree


def scan_bundle(folder):
    """The manager owns scanner configuration and ignores consumer exclusions."""
    result = subprocess.run(
        ["gitleaks", "dir", "--no-banner", "--redact", "--ignore-gitleaks-allow",
         "--config", str(ROOT / ".gitleaks.toml"), str(Path(folder).resolve() / "airflow")],
        cwd=ROOT, capture_output=True, check=False, timeout=90,
    )
    return result.returncode == 0


def verify_snapshot(folder, tree):
    """Match archive output and cached content to the approved Git blobs."""
    root = folder/'airflow'
    if folder.is_symlink() or root.is_symlink():
        raise ValueError('Invalid source directory')
    seen = set()
    for path in root.rglob('*'):
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise ValueError('Invalid source object')
        if path.is_dir():
            continue
        name = path.relative_to(folder).as_posix()
        if name not in tree or path.stat().st_size > 64*1024*1024:
            raise ValueError('Unexpected source file')
        data = path.read_bytes()
        # GitHub repositories use SHA-1 object identifiers, including the Git header.
        oid = hashlib.sha1(f'blob {len(data)}\0'.encode()+data, usedforsecurity=False).hexdigest()
        if oid != tree[name]:
            raise ValueError('Source file differs from Git object')
        seen.add(name)
    if seen != set(tree):
        raise ValueError('Missing source file in archive or cache')


class SourcePreparationError(ValueError):
    """Fixed operational reason suitable for rollout logs and issue evidence."""


def prepare_source(p):
    state=state_root(root=ROOT)
    parent=cache_directory(p,state);parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    cache=parent/'repository.git'
    if 'source_app' in p:
        if not app_key_path(state, p).is_file():
            raise SourcePreparationError('SOURCE_IDENTITY_NOT_PROVISIONED')
    else:
        key=state/'secrets'/(p['id']+'-git');hosts=state/'secrets/known_hosts'
        if not key.is_file() or not hosts.is_file():
            raise SourcePreparationError('SOURCE_IDENTITY_NOT_PROVISIONED')
    try:
        if not cache.exists():
            subprocess.run(['git','init','--bare',str(cache)],check=True,capture_output=True)
            subprocess.run(['git','-C',str(cache),'remote','add','origin',p['repository']],check=True,capture_output=True)
        remote=command('git','-C',str(cache),'remote','get-url','origin')
    except (OSError,subprocess.SubprocessError):
        raise SourcePreparationError('SOURCE_CACHE_UNAVAILABLE') from None
    if remote!=p['repository']:
        raise SourcePreparationError('SOURCE_REPOSITORY_MISMATCH')
    try:
        if 'source_app' in p:
            fetch_app_source(p,state,cache)
        else:
            ssh=shlex.join(['ssh','-F','/dev/null','-i',str(key),'-o','IdentitiesOnly=yes',
                '-o','BatchMode=yes','-o','ForwardAgent=no','-o','StrictHostKeyChecking=yes','-o','UserKnownHostsFile='+str(hosts)])
            subprocess.run(['git','-c','core.sshCommand='+ssh,'-C',str(cache),'fetch','origin',
                '+refs/heads/'+p['branch']+':refs/remotes/origin/'+p['branch']],check=True,capture_output=True)
    except (OSError,ValueError,KeyError,subprocess.SubprocessError):
        raise SourcePreparationError('SOURCE_FETCH_FAILED') from None
    try:
        subprocess.run(['git','-C',str(cache),'merge-base','--is-ancestor',p['commit'],'origin/'+p['branch']],check=True,capture_output=True)
    except (OSError,subprocess.SubprocessError):
        raise SourcePreparationError('SOURCE_REVISION_UNAVAILABLE') from None
    os.environ['RESOURCE_SOURCE_REPOSITORY']=str(cache)
    target=parent/p['commit']
    marker=target/'.immutable-source.json'
    expected={'repository':p['repository_slug'],'commit_sha':p['commit']}
    try:
        tree=bundle_tree(cache,p['commit'])
        if target.is_symlink() or marker.is_symlink():
            raise ValueError('Invalid snapshot receipt')
        if marker.is_file():
            verify_snapshot(target,tree)
            if json.loads(marker.read_text())!=expected:
                raise ValueError('Immutable source receipt mismatch')
        else:
            if target.exists():
                raise ValueError('Incomplete source snapshot')
            payload=subprocess.check_output(['git','-C',str(cache),'archive',p['commit'],'airflow'])
            with tempfile.TemporaryDirectory(prefix='.extract-',dir=parent) as temporary:
                snapshot=Path(temporary)/'snapshot'
                snapshot.mkdir()
                with tarfile.open(fileobj=io.BytesIO(payload),mode='r:') as archive:
                    archive.extractall(snapshot,filter='data')
                verify_snapshot(snapshot,tree)
                atomic_json(snapshot/'.immutable-source.json',expected)
                snapshot.replace(target)
    except (OSError,ValueError,subprocess.SubprocessError,tarfile.TarError):
        raise SourcePreparationError('SOURCE_SNAPSHOT_INVALID') from None
    return target


def reconcile_project(manifest,revision,receipt,published,dry_run):
    """One consumer transaction under the existing environment lock."""
    from deployment_requests import verify_promotion
    from resource_provisioning import (
        WorkerNotProvisioned,
        inspect_worker,
        read_worker_index,
    )
    deployment_issue=verify_promotion(manifest)
    p=project_binding(manifest);changed=False
    if not p['enabled']:
        if not dry_run and active_runs(client()):
            return {'project_id':p['id'],'status':'DEFERRED_DRAIN','resources_deleted':False},False
        if not dry_run:
            states=current_states()
            changed=states.get('projects',{}).get(p['id'],{}).get('enabled') is not False
            states.setdefault('projects',{})[p['id']]={'enabled':False,'manager_commit':revision}
            atomic_json(CATALOG,states)
        return {'project_id':p['id'],'status':'DISABLED','resources_deleted':False},changed
    if dry_run:
        source=prepare_source(p)
        from validation.governance import discover
        records=discover(source,p['id'],manager=True,environment=p['environment'])
        return {'project_id':p['id'],'commit_sha':p['commit'],'status':'VALIDATED_DATA_ONLY',
                'requests':len(records),'consumer_code_executed':False},False
    if reviewed_main()!=revision:raise StaleAdministrativeSnapshot('Main changed; retry with a fresh administrative snapshot')
    try:_,worker=inspect_worker(p['id'])
    except WorkerNotProvisioned:
        return {'project_id':p['id'],'status':'AWAITING_ROLLOUT','effective_commit':None,'desired_commit':p['commit']},False
    index=read_worker_index(worker['Id'])
    effective=next((v for v in index['projects'] if v['id']==p['id'] and v['enabled']),None)
    if effective and effective.get('environment','conformance')!=p['environment']:
        raise ValueError('Worker belongs to another environment')
    if effective!=published.get(p['id']):effective=None
    if not effective or effective['commit']!=p['commit'] or receipt.get('status')!='PASS':
        if effective and effective.get('resource_envelopes'):
            reconcile(p['id'],effective['commit'],prepare_source(effective),effective_project=effective)
        return {'project_id':p['id'],'status':'AWAITING_ROLLOUT',
                'effective_commit':effective['commit'] if effective else None,'desired_commit':p['commit']},False
    source=prepare_source(p);before=admission_state(current_states(),p['id'])
    layout={'effective_project':effective,'require_network':True} if 'deployment_resource_hashes' in effective else {}
    states=reconcile(p['id'],p['commit'],source,deployment_issue=deployment_issue,**layout)
    states.setdefault('projects',{})[p['id']]={'enabled':True,'manager_commit':revision}
    atomic_json(CATALOG,states)
    changed=before!=admission_state(states,p['id'])
    if changed:refresh_bundle_ui(p['id'])
    return {'project_id':p['id'],'resources':{key:value['status'] for key,value in states['resources'].items() if value['project_id']==p['id']}},changed


def run(dry_run=False,consumer=None):
    revision=None if dry_run else reviewed_main()
    reports=[];changed=False
    receipt = {}
    if not dry_run:
        current = state_root(root=ROOT) / 'deployments/current.json'
        try:
            receipt = json.loads(current.read_text())
        except FileNotFoundError:
            pass
    receipt_status = receipt.get('status')
    published = {}
    if receipt_status in ('PASS', 'APPLYING', 'ROLLED_BACK_PAUSED'):
        published = {p['id']: p for p in receipt.get('projects', []) if p['enabled']}
    for manifest in load_manifests():
        if consumer and manifest['project_id']!=consumer:continue
        try:
            result,mutated=reconcile_project(manifest,revision,receipt,published,dry_run)
            changed |= mutated;reports.append(result)
        except (StaleAdministrativeSnapshot,PendingAdministrativeCI) as exc:
            exc.completed_projects=reports
            raise
        except (OSError,ValueError,RuntimeError,KeyError,subprocess.SubprocessError):
            # Local enforcement/leases continue independently. No failed read is
            # converted into rejection, withdrawal or success for this consumer.
            reports.append({'project_id':manifest['project_id'],'status':'NOT_VERIFIED'})
    if changed:
        gh('POST',f"repos/{authority()['repository']}/actions/workflows/issue-organization.yml/dispatches",{'ref':'main'})
    return {'manager_commit':revision,'dry_run':dry_run,'projects':reports,
            'status':'NOT_VERIFIED' if any(r.get('status')=='NOT_VERIFIED' for r in reports) else 'PASS'}


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--dry-run',action='store_true');parser.add_argument('--consumer');args=parser.parse_args()
    lock=state_root(root=ROOT)/'deploy.lock';lock.parent.mkdir(parents=True,exist_ok=True)
    with lock.open('a') as handle:
        fcntl.flock(handle,fcntl.LOCK_EX)
        try:result=run(args.dry_run,args.consumer)
        except (StaleAdministrativeSnapshot,PendingAdministrativeCI) as exc:
            completed=getattr(exc,'completed_projects',[])
            result={'status':'DEFERRED_CI' if isinstance(exc,PendingAdministrativeCI) else 'DEFERRED_REVISION',
                    'services_changed':None if completed else False,'completed_projects':completed}
    from administrative_recovery import recover_revision
    if not args.dry_run:result=recover_revision(result,'reconcile-resources.yml')
    print(json.dumps(result,indent=2))
    raise SystemExit(1 if result.get('status')=='NOT_VERIFIED' else 0)
