"""Bounded platform-only recovery capture. No restore over active data."""
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
from datetime import UTC, datetime
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
from airflow_api import client
from gitops_deploy import active_runs, verify_inventory
from resource_requests import authority
from workload import overlay

KEY=Path(os.environ.get("AIRFLOW_RECOVERY_KEY",Path.home()/'.local/state/postgres-ops/recovery.key'))


def capture_scope(receipt,config):
    """The existing v1 restore rehearsal only supports synthetic conformance."""
    if receipt.get('status')!='PASS' or not re.fullmatch('[a-f0-9]{40}',receipt['manager_commit']):
        raise ValueError('Successful release required')
    projects=[p for p in receipt['projects'] if p['enabled']]
    if not projects or any(p['environment']!='conformance' for p in projects):
        raise ValueError('Separate DBA review required outside synthetic conformance')
    model=overlay(projects,config)
    paths=['lineage-events']
    for mount in model['services']['worker']['volumes']:
        if mount['type']=='volume':
            paths.append(mount['target'].removeprefix('/opt/airflow/'))
    databases=['airflow_metadata','marquez_metadata']
    roles=databases.copy()
    commits={}
    for project in projects:
        pid=project['id']
        commit=project['commit']
        observed=[v for k,v in receipt['observed_versions'].items() if k.startswith(pid+'.')]
        if (pid in commits or not observed or set(observed)!={commit}
                or not re.fullmatch('[a-f0-9]{40}',commit)):
            raise ValueError('Missing or inconsistent bundle version')
        commits[pid]=commit
        # The checked-in administrative binding limits the backup, not consumer credentials.
        prefix=pid.replace('-','_')
        for role in config['credential_refs'].values():
            if role['project_id']!=pid or role['host']!='postgres':continue
            if (role['schema']!=prefix+'_conformance' or not role['login'].startswith(prefix+'_')
                    or not re.fullmatch('[a-z][a-z0-9_]{0,62}',role['login'])):
                raise ValueError('Review database backup scope')
            if role['schema'] not in databases:databases.append(role['schema'])
            if role['login'] not in roles:roles.append(role['login'])
    return {'databases':databases,'roles':roles,'bundle_commits':commits,'paths':paths}


def copy_private(folder,target):
    if folder.is_symlink() or not folder.is_dir() or any(
        p.is_symlink() or not (p.is_dir() or p.is_file()) for p in folder.rglob('*')
    ):
        raise ValueError('Refuse linked or special backup inputs')
    shutil.copytree(folder,target)


def encrypt(payload,encrypted,common):
    # Stream tar into GnuPG. Keep the bounded private capture for recovery review.
    with subprocess.Popen([*common,'--cipher-algo','AES256','--output',str(encrypted),'--symmetric'],
                          stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL) as proc:
        with proc.stdin,tarfile.open(fileobj=proc.stdin,mode='w|') as archive:
            archive.add(payload,arcname='platform',recursive=True)
        if proc.wait():raise RuntimeError('Native GnuPG encryption failed')


def digest(path):
    h=hashlib.sha256()
    with path.open('rb') as stream:
        for data in iter(lambda:stream.read(1024*1024),b''):h.update(data)
    return h.hexdigest()


def capture(args,path):
    path.touch(mode=0o600)
    with path.open('wb') as stream:
        result=subprocess.run(args,stdout=stream,stderr=subprocess.PIPE,check=False)
    if result.returncode:
        path.with_suffix(path.suffix+'.stderr').write_bytes(result.stderr)
        raise RuntimeError('Native backup command failed: '+args[0])


def main():
    os.umask(0o077)
    if not KEY.is_absolute() or not KEY.is_file() or KEY.is_symlink() or KEY.stat().st_uid!=os.getuid() or KEY.stat().st_mode & 0o077:
        raise RuntimeError('Existing private PostgreSQL Ops recovery key is required')
    stamp=datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')
    if len(sys.argv)>1:raise ValueError('Start a fresh capture; retain incomplete archives for review')
    out=ROOT/'.local/backups'/('platform-'+stamp)
    out.mkdir(mode=0o700,parents=True,exist_ok=False)
    payload=out/'capture';payload.mkdir(mode=0o700,exist_ok=False)
    manifest={'contract_version':1,'created_at':datetime.now(UTC).isoformat(),'owner':'Airflow-Management',
        'retention':'T1 recovery archive; retain until explicit recovery review; no automatic deletion',
        'scope':'Platform metadata, registered synthetic conformance databases, project state and images',
        'production_data_changed':False,'files':{}}
    with (ROOT/'.local/deploy.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        api=client()
        if active_runs(api):raise RuntimeError('Drain all runs before coordinating data and dlt state')
        receipt=json.loads((ROOT/'.local/deployments/current.json').read_text())
        config=authority()
        manifest.update(capture_scope(receipt,config))
        verify_inventory(api,receipt['observed_versions'],receipt['projects'],paused=True)
        if len(manifest['bundle_commits'])==1:
            manifest['bundle_commit']=next(iter(manifest['bundle_commits'].values()))
        container=config['network_destinations']['postgres']['container']
        for db in manifest['databases']:
            capture(['docker','exec','-u','postgres',container,'pg_dump','--format=custom',
                '--create','--serializable-deferrable','--dbname',db],payload/(db+'.dump'))
        quoted=','.join("'"+role+"'" for role in manifest['roles'])
        guard=f"SELECT count(*)={len(manifest['roles'])} AND bool_and(rolcanlogin AND NOT rolsuper AND NOT rolcreatedb AND NOT rolcreaterole AND NOT rolreplication AND NOT rolbypassrls AND rolvaliduntil IS NULL) FROM pg_roles WHERE rolname IN ("+quoted+");"
        policy=subprocess.check_output(['docker','exec','-u','postgres',container,'psql','-X','-qAt','-d','postgres','-c',guard],text=True).strip()
        settings="SELECT (SELECT count(*) FROM pg_db_role_setting s JOIN pg_roles r ON r.oid=s.setrole WHERE r.rolname IN ("+quoted+")) + (SELECT count(*) FROM pg_auth_members m JOIN pg_roles r ON r.oid=m.member WHERE r.rolname IN ("+quoted+"));"
        extras=subprocess.check_output(['docker','exec','-u','postgres',container,'psql','-X','-qAt','-d','postgres','-c',settings],text=True).strip()
        if policy!='t' or extras!='0':raise RuntimeError('Role policy/settings drift requires explicit native role capture review')
        manifest['bounded_role_policy_verified']=True
        # Native SQL formatting quotes identifiers/password verifiers. Output is
        # private and encrypted, never returned as tool output or committed.
        statement="SELECT format('CREATE ROLE %I WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION CONNECTION LIMIT %s PASSWORD %L;',rolname,rolconnlimit,rolpassword) FROM pg_authid WHERE rolname IN ("+quoted+") ORDER BY rolname;"
        capture(['docker','exec','-u','postgres',container,'psql','-X','-qAt','-v','ON_ERROR_STOP=1',
            '-d','postgres','-c',statement],payload/'roles.sql')
        copy_private(ROOT/'.local/secrets',payload/'secrets')
        copy_private(ROOT/'.local/generated/authorization',payload/'authorization')
        shutil.copy2(ROOT/'.local/deployments/current.json',payload/'deployment.json')
        # These private inputs belong only inside the encrypted recovery payload.
        private=['runtime.env','release.env','generated/airflow.cfg']
        has_overlay=subprocess.run(['git','-C',str(ROOT),'cat-file','-e',receipt['manager_commit']+':compose.airflow.yaml'],
                                   capture_output=True,check=False).returncode==0
        if has_overlay:
            private.append('generated/workloads.json')
            if json.loads((ROOT/'.local/generated/workloads.json').read_text())!=overlay(receipt['projects'],config):
                raise ValueError('Installed mounts differ from receipt')
        for item in private:
            source=ROOT/'.local'/item
            if source.is_symlink() or not source.is_file():raise RuntimeError('Missing private release configuration')
            shutil.copy2(source,payload/source.name)
        deployed=json.loads((payload/'deployment.json').read_text())['manager_commit']
        capture(['git','archive',deployed],payload/'manager-source.tar')
        for pid,commit in manifest['bundle_commits'].items():
            name='consumer-source.tar' if len(manifest['bundle_commits'])==1 else 'consumer-'+pid+'.tar'
            capture(['git','-C',str(ROOT/'.local/resource-inputs'/pid/'repository.git'),
                     'archive','--prefix=consumer/',commit,'airflow'],payload/name)
        capture(['docker','exec','airflow-management-worker-1','tar','-C','/opt/airflow','-cf','-',
            *manifest['paths']],payload/'runtime-volumes.tar')
        log_path=payload/'task-logs.tar';log_path.touch(mode=0o600)
        with log_path.open('wb') as stream:
            logs=subprocess.run(['docker','exec','airflow-management-worker-1','tar','-C','/opt/airflow','-cf','-','logs'],stdout=stream,stderr=subprocess.PIPE,check=False)
        warnings=logs.stderr.decode(errors='replace')
        if logs.returncode and not (logs.returncode==1 and 'file changed as we read it' in warnings):raise RuntimeError('Native task log capture failed')
        manifest['live_log_snapshot']='best effort; native tar detected concurrent log growth' if logs.returncode else 'captured successfully'
        containers=['airflow-management-worker-1','airflow-management-marquez-1','airflow-management-marquez-web-1',
            'airflow-management-redis-1',container]
        images={}
        for name in containers:
            image=subprocess.check_output(['docker','inspect',name,'--format','{{.Image}}'],text=True).strip()
            images[name]=image
        images['approved_runtime']=json.loads((payload/'deployment.json').read_text())['runtime_image']
        if images['airflow-management-worker-1']!=receipt['image']:
            raise ValueError('Worker differs from release receipt')
        manifest['postgres_container']=container
        manifest['images']=images
        capture(['docker','image','save',*sorted(set(images.values()))],payload/'images.tar')
        api=client()
        verify_inventory(api,receipt['observed_versions'],receipt['projects'],paused=True)
        if active_runs(api):raise RuntimeError('A run appeared during capture; do not certify consistency')
        for path in payload.rglob('*'):
            if path.is_file():manifest['files'][str(path.relative_to(payload))]={'bytes':path.stat().st_size,'sha256':digest(path)}
        (payload/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
        home=ROOT/'.local/backup-gnupg';home.mkdir(mode=0o700,exist_ok=True)
        common=['gpg','--no-options','--homedir',str(home),'--batch','--yes','--pinentry-mode','loopback',
            '--no-symkey-cache','--passphrase-file',str(KEY)]
        encrypted=out/('platform-'+stamp+'.tar.gpg')
        encrypt(payload,encrypted,common)
        result=subprocess.run([*common,'--output',os.devnull,'--decrypt',str(encrypted)],capture_output=True,check=False)
        if result.returncode:raise RuntimeError('Native GnuPG integrity check failed')
    receipt={'status':'LOCAL_CAPTURE_PASS','archive':str(encrypted),'archive_sha256':digest(encrypted),
        'manifest_sha256':digest(payload/'manifest.json'),
        'archive_bytes':encrypted.stat().st_size,'manifest':manifest,'independent_copy':False,
        'key_custody':'Existing PostgreSQL Ops key; independent custody must be confirmed by owner',
        'plaintext_retention':'Private capture retained for isolated restore review; not copied to the external drive'}
    (out/'receipt.json').write_text(json.dumps(receipt,indent=2)+'\n')
    print(json.dumps({k:v for k,v in receipt.items() if k!='manifest'},indent=2))


if __name__=='__main__':main()
