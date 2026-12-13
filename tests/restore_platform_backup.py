"""Decrypt and restore only to a new network-none fixture; preserve evidence."""
import hashlib
import json
import os
import subprocess
import sys
import tarfile
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]


def sha(path):
    h=hashlib.sha256()
    with path.open('rb') as stream:
        for data in iter(lambda:stream.read(1024*1024),b''):h.update(data)
    return h.hexdigest()


def verify_payload(source,files):
    if source.is_symlink() or not files:
        raise RuntimeError('Invalid payload root or inventory')
    names=set()
    for path in source.rglob('*'):
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise RuntimeError('Linked or special payload file')
        if path.is_file() and path!=source/'manifest.json':
            names.add(str(path.relative_to(source)))
    if names!=set(files):
        raise RuntimeError('Restored inventory mismatch')
    for name,value in files.items():
        path=source/name
        if not path.resolve().is_relative_to(source.resolve()) or sha(path)!=value['sha256']:
            raise RuntimeError('Restored file hash mismatch')


def verify_resume_archive(previous,archive):
    if previous.get('archive_sha256')!=sha(archive):
        raise ValueError('Resume archive differs from the authenticated capture')


def authenticated_manifest(archive,folder,key,home,*,resume=False):
    """Read the encrypted manifest again on resume, without trusting local hashes."""
    if not key.is_absolute() or key.is_symlink() or not key.is_file() or key.stat().st_uid!=os.getuid() or key.stat().st_mode & 0o077:
        raise ValueError('Private recovery key required')
    home.mkdir(mode=0o700,parents=True,exist_ok=True)
    command=['gpg','--no-options','--homedir',str(home),'--batch','--pinentry-mode','loopback',
             '--no-symkey-cache','--passphrase-file',str(key),'--decrypt',str(archive)]
    manifest=None
    seen=set()
    with subprocess.Popen(command,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL) as proc:
        with proc.stdout,tarfile.open(fileobj=proc.stdout,mode='r|') as bundle:
            for member in bundle:
                name=Path(member.name)
                if (not name.is_relative_to('platform') or '..' in name.parts or name in seen
                        or not (member.isdir() or member.isfile())):
                    raise ValueError('Unexpected recovery archive entry')
                seen.add(name)
                if member.name=='platform/manifest.json':
                    if not member.isfile() or member.size>16*1024**2:
                        raise ValueError('Invalid recovery manifest')
                    manifest=bundle.extractfile(member).read()
                elif not resume:
                    bundle.extract(member,folder,filter='data')
            while proc.stdout.read(1024*1024):
                pass
        if proc.wait() or not manifest:
            raise RuntimeError('Archive integrity/decryption failed')
    source=folder/'platform'
    local=source/'manifest.json'
    if resume:
        if source.is_symlink() or local.is_symlink() or local.read_bytes()!=manifest:
            raise ValueError('Local manifest differs from authenticated archive')
    else:
        with local.open('xb') as stream:stream.write(manifest)
    result=json.loads(manifest)
    verify_payload(source,result['files'])
    return result


def main():
    os.umask(0o077)
    archive=Path(sys.argv[1]).absolute()
    if not archive.is_file() or archive.is_symlink():raise ValueError('An explicit encrypted archive is required')
    resume=Path(sys.argv[3]).resolve() if len(sys.argv)>3 and sys.argv[2]=='--resume' else None
    if resume:
        if resume.parent!=(ROOT/'.local/recovery-tests').resolve():raise ValueError('Resume only a private project recovery capture')
        previous=json.loads((resume/'report.json').read_text())
        verify_resume_archive(previous,archive)
        if not any(c['name']=='all encrypted payload hashes' and c['status']=='PASS' for c in previous['checks']):raise ValueError('Authenticated payload is required')
        folder=resume
    else:
        folder=ROOT/'.local/recovery-tests'/datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')
        folder.mkdir(mode=0o700,parents=True,exist_ok=False)
    key=Path(os.environ.get("AIRFLOW_RECOVERY_KEY",Path.home()/'.local/state/postgres-ops/recovery.key'))
    manifest=authenticated_manifest(archive,folder,key,ROOT/'.local/backup-gnupg',resume=bool(resume))
    source=folder/'platform'
    if resume:
        (folder/'report.json').rename(folder/('report-before-'+datetime.now(UTC).strftime('%Y%m%dT%H%M%S%f')+'.json'))
    checks=[{'name':'all encrypted payload hashes','status':'PASS','files':len(manifest['files'])}]
    fixture='airflow-full-recovery-'+datetime.now(UTC).strftime('%Y%m%dT%H%M%S')
    image=manifest['images'][manifest.get('postgres_container','pmglo-postgresql')]
    report={'status':'RUNNING','archive_sha256':sha(archive),'fixture':fixture,'checks':checks,
        'network':'none','published_ports':False,'restored_to_active_databases':False,
        'started_at':datetime.now(UTC).isoformat()}
    output=folder/'report.json'
    def save():output.write_text(json.dumps(report,indent=2)+'\n')
    def sql(database,statement,role='postgres',password=None,expect=True):
        args=['docker','exec','-i',fixture]
        if password is None:
            args+=['psql','-X','-v','ON_ERROR_STOP=1','-At','-U',role,'-d',database,'-c',statement]
            data=None
        else:
            args+=['sh','-c','IFS= read -r PGPASSWORD; export PGPASSWORD; exec psql -X -v ON_ERROR_STOP=1 -At -h 127.0.0.1 -U "$1" -d "$2" -c "$3"','sh',role,database,statement]
            data=password+'\n'
        result=subprocess.run(args,input=data,text=True,capture_output=True,check=False)
        if (result.returncode==0)!=expect:raise RuntimeError('Restored database permission or query did not match expectation')
        if not expect and 'permission denied' not in result.stderr.lower():raise RuntimeError('Negative check failed for a reason other than permissions')
        return result.stdout.strip()
    save()
    subprocess.run(['docker','run','--pull=never','-d','--name',fixture,'--label','airflow-management.fixture=full-recovery',
        '--network','none','--read-only','--cap-drop','ALL','--security-opt','no-new-privileges',
        '--user','999:999','--memory','1g','--cpus','1','--pids-limit','128',
        '--tmpfs','/var/lib/postgresql:rw,size=768m,uid=999,gid=999',
        '--tmpfs','/var/run/postgresql:rw,size=16m,uid=999,gid=999',
        '--tmpfs','/tmp:rw,size=64m,uid=999,gid=999',
        '--env','POSTGRES_PASSWORD=disposable-fixture-only',
        '--env','POSTGRES_HOST_AUTH_METHOD=scram-sha-256',image],check=True,capture_output=True)
    try:
        for _ in range(120):
            if subprocess.run(['docker','exec',fixture,'pg_isready','-h','127.0.0.1','-U','postgres'],capture_output=True,check=False).returncode==0:break
            time.sleep(.5)
        else:raise RuntimeError('Isolated PostgreSQL did not become ready')
        roles=(source/'roles.sql').read_bytes()
        result=subprocess.run(['docker','exec','-i',fixture,'psql','-X','-v','ON_ERROR_STOP=1','-U','postgres','-d','postgres'],input=roles,capture_output=True,check=False)
        if result.returncode:
            (folder/'roles-restore.stderr').write_bytes(result.stderr)
            raise RuntimeError('Role restoration failed')
        checks.append({'name':'four original roles and password verifiers restored','status':'PASS'})
        for database in manifest['databases']:
            with (source/(database+'.dump')).open('rb') as stream:
                result=subprocess.run(['docker','exec','-i',fixture,'pg_restore','--exit-on-error','--create','-U','postgres','-d','postgres'],stdin=stream,capture_output=True,check=False)
            if result.returncode:raise RuntimeError('Native database restoration failed: '+database)
            checks.append({'name':'native owners/ACL/data restore '+database,'status':'PASS'})
            save()
        credentials=json.loads((source/'secrets/connection-credentials.json').read_text())
        raw=credentials['casa_inteligente_conformance_raw']['password']
        dbt=credentials['casa_inteligente_conformance_dbt']['password']
        counts=sql('casa_inteligente_conformance','select count(*)||\',\'||count(distinct reading_id) from raw.energy_readings;',role='casa_inteligente_test_raw',password=raw)
        if counts!='11,11':raise RuntimeError('Synthetic data keys were not preserved')
        mart=sql('casa_inteligente_conformance','select sum(reading_count)||\',\'||sum(energy_kwh) from marts.energy_daily;',role='casa_inteligente_test_dbt',password=dbt)
        if mart!='11,6.800':raise RuntimeError('Synthetic mart reconciliation failed')
        checks.append({'name':'real SCRAM logins with recovered raw/dbt credentials','status':'PASS','raw_rows':11,'distinct_keys':11,'mart_energy_kwh':'6.800'})
        sql('casa_inteligente_conformance','CREATE TABLE staging.forbidden_recovery_probe(id integer);',role='casa_inteligente_test_raw',password=raw,expect=False)
        if sql('casa_inteligente_conformance',"SELECT has_table_privilege(current_user,'raw.energy_readings','INSERT');",role='casa_inteligente_test_dbt',password=dbt)!='f':raise RuntimeError('Recovered dbt role unexpectedly grants raw INSERT')
        sql('casa_inteligente_conformance',"INSERT INTO raw.energy_readings SELECT (jsonb_populate_record(NULL::raw.energy_readings,to_jsonb(t)||jsonb_build_object('reading_id',99999,'_dlt_id','recovery-denied-probe'))).* FROM raw.energy_readings t LIMIT 1;",role='casa_inteligente_test_dbt',password=dbt,expect=False)
        sql('airflow_metadata','SELECT 1;',role='casa_inteligente_test_raw',password=raw,expect=False)
        checks.append({'name':'restored negative schema/raw/cross-database grants','status':'PASS'})
        for database,statement in [('airflow_metadata','select count(*) from dag_run;'),('marquez_metadata','select count(*) from jobs;')]:
            checks.append({'name':'restored metadata '+database,'status':'PASS','count':int(sql(database,statement))})
        volume=folder/('volumes-'+fixture);volume.mkdir(mode=0o700)
        with tarfile.open(source/'runtime-volumes.tar') as bundle:bundle.extractall(volume,filter='data')
        for name in ['client','casa_inteligente_test_raw','casa_inteligente_test_dbt','marquez_metadata']:
            cert=source/'secrets'/(name+'.crt')
            if not cert.exists():raise RuntimeError('A platform client certificate is missing')
            result=subprocess.run(['openssl','verify','-CAfile',str(source/'secrets/ca.crt'),str(cert)],capture_output=True,check=False)
            if result.returncode:raise RuntimeError('Recovered certificate does not validate')
        checks.append({'name':'four recovered client certificates validate against recovered CA','status':'PASS'})
        for expected in manifest['images'].values():
            observed=subprocess.check_output(['docker','image','inspect',expected,'--format','{{.Id}}'],text=True).strip()
            if observed!=expected:raise RuntimeError('Required immutable recovery image is unavailable')
        # Native docker save archive is included and integrity-checked above.
        checks.append({'name':'immutable image archive and available image identities','status':'PASS','images':len(set(manifest['images'].values()))})
        code="""import dlt,json
p=dlt.pipeline(pipeline_name='casa_inteligente_synthetic_energy',destination='postgres',dataset_name='raw')
s=p.state
values=[]
def walk(v):
 if isinstance(v,dict):
  for k,x in v.items():
   if k=='last_value':values.append(x)
   walk(x)
 elif isinstance(v,list):
  for x in v:walk(x)
walk(s)
print(json.dumps({'version':s.get('_state_version'),'last_values':values}))
"""
        result=subprocess.run(['docker','run','--rm','--network','none','--read-only','--user','1000:0',
            '--cap-drop','ALL','--security-opt','no-new-privileges','--memory','384m','--cpus','1',
            '--tmpfs','/tmp:rw,size=32m,uid=1000,gid=0','--env','DLT_USE_JSON=simplejson',
            '--env','DLT_DATA_DIR=/recovered/conformance',
            '--volume',str(volume/'project-state/casa-inteligente')+':/recovered:rw,z',
            '--entrypoint','/opt/airflow/runtimes/casa-inteligente-dlt/bin/python',
            manifest['images']['airflow-management-worker-1'],'-c',code],text=True,capture_output=True,check=False)
        if result.returncode:raise RuntimeError('Official dlt could not read restored state')
        checkpoint=json.loads(result.stdout.splitlines()[-1])
        if checkpoint['last_values']!=[131]:raise RuntimeError('Recovered incremental cursor differs')
        checks.append({'name':'official dlt reads recovered pipeline checkpoint','status':'PASS',**checkpoint})
        report['status']='PASS'
    finally:
        if report['status']!='PASS':
            report['status']='FAIL';report['error_type']=getattr(sys.exc_info()[0],'__name__','Unknown')
        subprocess.run(['docker','stop',fixture],check=True,capture_output=True)
        report['fixture_stopped']=True;report['completed_at']=datetime.now(UTC).isoformat();save()
    print(json.dumps(report,indent=2))


if __name__=='__main__':main()
