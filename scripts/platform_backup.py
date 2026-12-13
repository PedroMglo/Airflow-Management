"""Bounded platform-only recovery capture. No restore over active data."""
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
from datetime import UTC, datetime
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
from airflow_api import client
from gitops_deploy import active_runs

ROLES=['airflow_metadata','marquez_metadata','casa_inteligente_test_raw','casa_inteligente_test_dbt']
DATABASES=['airflow_metadata','marquez_metadata','casa_inteligente_conformance']
KEY=Path.home()/'.local/state/postgres-ops/recovery.key'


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
    if not KEY.is_file() or KEY.is_symlink() or KEY.stat().st_uid!=os.getuid() or KEY.stat().st_mode & 0o077:
        raise RuntimeError('Existing private PostgreSQL Ops recovery key is required')
    stamp=datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')
    resume=Path(sys.argv[1]).resolve() if len(sys.argv)>1 else None
    if resume and (not resume.is_relative_to((ROOT/'.local/backups').resolve()) or not (resume/'capture/deployment.json').is_file()):raise ValueError('Resume only an explicitly identified private incomplete capture')
    out=resume or ROOT/'.local/backups'/('platform-'+stamp)
    out.mkdir(mode=0o700,parents=True,exist_ok=bool(resume))
    payload=out/'capture';payload.mkdir(mode=0o700,exist_ok=bool(resume))
    manifest={'contract_version':1,'created_at':datetime.now(UTC).isoformat(),'owner':'Airflow-Management',
        'retention':'T1 recovery archive; retain until explicit recovery review; no automatic deletion',
        'scope':'Only platform metadata and synthetic conformance database, four owned roles, project secrets/state/artifacts/logs and immutable images',
        'databases':DATABASES,'roles':ROLES,'production_data_changed':False,'files':{}}
    with (ROOT/'.local/deploy.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        api=client()
        if active_runs(api):raise RuntimeError('Drain all runs before coordinating data and dlt state')
        dag=api('/api/v2/dags/casa-inteligente.energy.conformance')
        if not dag['is_paused']:raise RuntimeError('Preserve an explicitly paused reference before capture')
        manifest['bundle_commit']=dag['bundle_version']
        if resume:
            previous=json.loads((payload/'deployment.json').read_text())
            current=json.loads((ROOT/'.local/deployments/current.json').read_text())
            if previous['fingerprint']!=current['fingerprint']:raise ValueError('Cannot resume across different effective deployments')
            manifest['resumed_capture']=True
        for db in DATABASES:
            if resume and (payload/(db+'.dump')).is_file():continue
            capture(['docker','exec','-u','postgres','pmglo-postgresql','pg_dump','--format=custom',
                '--create','--serializable-deferrable','--dbname',db],payload/(db+'.dump'))
        quoted=','.join("'"+role+"'" for role in ROLES)
        guard="SELECT count(*)=4 AND bool_and(rolcanlogin AND NOT rolsuper AND NOT rolcreatedb AND NOT rolcreaterole AND NOT rolreplication AND NOT rolbypassrls AND rolvaliduntil IS NULL) FROM pg_roles WHERE rolname IN ("+quoted+");"
        policy=subprocess.check_output(['docker','exec','-u','postgres','pmglo-postgresql','psql','-X','-qAt','-d','postgres','-c',guard],text=True).strip()
        settings="SELECT (SELECT count(*) FROM pg_db_role_setting s JOIN pg_roles r ON r.oid=s.setrole WHERE r.rolname IN ("+quoted+")) + (SELECT count(*) FROM pg_auth_members m JOIN pg_roles r ON r.oid=m.member WHERE r.rolname IN ("+quoted+"));"
        extras=subprocess.check_output(['docker','exec','-u','postgres','pmglo-postgresql','psql','-X','-qAt','-d','postgres','-c',settings],text=True).strip()
        if policy!='t' or extras!='0':raise RuntimeError('Role policy/settings drift requires explicit native role capture review')
        manifest['bounded_role_policy_verified']=True
        # Native SQL formatting quotes identifiers/password verifiers. Output is
        # private and encrypted, never returned as tool output or committed.
        statement="SELECT format('CREATE ROLE %I WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION CONNECTION LIMIT %s PASSWORD %L;',rolname,rolconnlimit,rolpassword) FROM pg_authid WHERE rolname IN ("+quoted+") ORDER BY rolname;"
        if not resume:capture(['docker','exec','-u','postgres','pmglo-postgresql','psql','-X','-qAt','-v','ON_ERROR_STOP=1',
            '-d','postgres','-c',statement],payload/'roles.sql')
        if not resume:shutil.copytree(ROOT/'.local/secrets',payload/'secrets')
        if not resume:shutil.copytree(ROOT/'.local/generated/authorization',payload/'authorization')
        shutil.copy2(ROOT/'.local/deployments/current.json',payload/'deployment.json')
        if not resume:capture(['git','archive','HEAD'],payload/'manager-source.tar')
        if not resume:capture(['git','-C',str(ROOT/'.local/resource-inputs/casa-inteligente/repository.git'),'archive','--prefix=consumer/',manifest['bundle_commit'],'airflow'],payload/'consumer-source.tar')
        if resume and (payload/'runtime-volumes.tar.gz').exists():
            (payload/'runtime-volumes.tar.gz').rename(payload/('runtime-volumes-incomplete-'+stamp+'.tar.gz'))
        capture(['docker','exec','airflow-management-worker-1','tar','-C','/opt/airflow','-cf','-',
            'project-state/casa-inteligente','artifacts/casa-inteligente','lineage-events'],payload/'runtime-volumes.tar')
        log_path=payload/'task-logs.tar';log_path.touch(mode=0o600)
        with log_path.open('wb') as stream:
            logs=subprocess.run(['docker','exec','airflow-management-worker-1','tar','-C','/opt/airflow','-cf','-','logs'],stdout=stream,stderr=subprocess.PIPE,check=False)
        warnings=logs.stderr.decode(errors='replace')
        if logs.returncode and not (logs.returncode==1 and 'file changed as we read it' in warnings):raise RuntimeError('Native task log capture failed')
        manifest['live_log_snapshot']='best effort; native tar detected concurrent log growth' if logs.returncode else 'captured successfully'
        containers=['airflow-management-worker-1','airflow-management-marquez-1','airflow-management-marquez-web-1',
            'airflow-management-redis-1','pmglo-postgresql']
        images={}
        for name in containers:
            image=subprocess.check_output(['docker','inspect',name,'--format','{{.Image}}'],text=True).strip()
            images[name]=image
        images['approved_runtime']=json.loads((payload/'deployment.json').read_text())['runtime_image']
        manifest['images']=images
        capture(['docker','image','save',*sorted(set(images.values()))],payload/'images.tar')
        if active_runs(client()):raise RuntimeError('A run appeared during capture; do not certify consistency')
        for path in payload.rglob('*'):
            if path.is_file():manifest['files'][str(path.relative_to(payload))]={'bytes':path.stat().st_size,'sha256':digest(path)}
        (payload/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
        plain=out/'platform.tar'
        with tarfile.open(plain,'w') as archive:archive.add(payload,arcname='platform',recursive=True)
        home=ROOT/'.local/backup-gnupg';home.mkdir(mode=0o700,exist_ok=True)
        common=['gpg','--no-options','--homedir',str(home),'--batch','--yes','--pinentry-mode','loopback',
            '--no-symkey-cache','--passphrase-file',str(KEY)]
        encrypted=out/('platform-'+stamp+'.tar.gpg')
        result=subprocess.run([*common,'--cipher-algo','AES256','--output',str(encrypted),'--symmetric',str(plain)],capture_output=True,check=False)
        if result.returncode:raise RuntimeError('Native GnuPG encryption failed')
        result=subprocess.run([*common,'--output',os.devnull,'--decrypt',str(encrypted)],capture_output=True,check=False)
        if result.returncode:raise RuntimeError('Native GnuPG integrity check failed')
    receipt={'status':'LOCAL_CAPTURE_PASS','archive':str(encrypted),'archive_sha256':digest(encrypted),
        'archive_bytes':encrypted.stat().st_size,'manifest':manifest,'independent_copy':False,
        'key_custody':'Existing PostgreSQL Ops key; independent custody must be confirmed by owner',
        'plaintext_retention':'Private capture retained for isolated restore review; not copied to the external drive'}
    (out/'receipt.json').write_text(json.dumps(receipt,indent=2)+'\n')
    print(json.dumps({k:v for k,v in receipt.items() if k!='manifest'},indent=2))


if __name__=='__main__':main()
