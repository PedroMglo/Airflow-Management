"""Idempotent private environment bootstrap; never replace existing identities.

Uses the existing PostgreSQL CA, native Redis and official filesystem backend.
Database creation/HBA are a separate administrative step. No consumer defaults.
"""
import argparse
import base64
import json
import re
import secrets
import subprocess
from pathlib import Path
from urllib.parse import quote

from deployments import load_manifests, project_binding
from platform_environment import environment, state_root
from provision_connections import atomic_json


def write_once(path,value):
    if path.is_symlink():raise ValueError('Refuse linked secret destination')
    if path.exists():
        if path.read_text()!=value:raise ValueError('Existing configuration differs; explicit migration required: '+path.name)
        return
    with path.open('x') as out:
        path.chmod(0o600)
        out.write(value)


def token(folder,name):
    path=folder/name
    if path.is_symlink():raise ValueError('Refuse linked secret')
    if not path.exists():write_once(path,secrets.token_urlsafe(48))
    if path.stat().st_mode&0o077:raise ValueError('Secret permissions must be 0600: '+name)
    return path.read_text().strip()


def certificate(folder,ca,role):
    key=folder/'client.key';cert=folder/'client.crt'
    if key.exists()!=cert.exists():raise ValueError('Incomplete certificate identity requires recovery')
    if not cert.exists():
        def run(*args):subprocess.run(args,check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        run('openssl','req','-new','-newkey','rsa:3072','-nodes','-keyout',str(key),'-out',str(folder/'client.csr'),'-subj','/CN='+role)
        ext=folder/'client.ext'
        write_once(ext,'basicConstraints=CA:FALSE\nkeyUsage=digitalSignature,keyEncipherment\nextendedKeyUsage=clientAuth\n')
        run('openssl','x509','-req','-in',str(folder/'client.csr'),'-CA',str(ca/'ca.crt'),'-CAkey',str(ca/'ca.key'),'-set_serial','0x'+secrets.token_hex(16),'-out',str(cert),'-days','365','-sha256','-extfile',str(ext))
        for path in (key,cert,folder/'client.csr'):path.chmod(0o600)
    outcome=subprocess.check_output(['openssl','x509','-in',str(cert),'-noout','-subject','-nameopt','RFC2253'],text=True).strip()
    if outcome!='subject=CN='+role:raise ValueError('Certificate belongs to another role')
    subprocess.run(['openssl','verify','-CAfile',str(ca/'ca.crt'),str(cert)],check=True,stdout=subprocess.DEVNULL)
    write_once(folder/'ca.crt',(ca/'ca.crt').read_text())


def bootstrap(ca,known_hosts,*,target_environment=None,state_directory=None):
    config=environment(target_environment)
    state=Path(state_directory) if state_directory is not None else state_root(target_environment)
    state.mkdir(mode=0o700,parents=True,exist_ok=True)
    if state.stat().st_mode&0o022:raise ValueError('Administrative state must not be writable by others')
    folder=state/'secrets'
    folder.mkdir(mode=0o700,parents=True,exist_ok=True)
    database=config['metadata_database'];role=config['metadata_role']
    if not all(re.fullmatch(r'[a-z][a-z0-9_]{0,62}',v) for v in (database,role)):
        raise ValueError('Invalid central metadata identity')
    # Detect a wrong environment before creating certificates or changing any file.
    uri=folder/'database-uri'
    if uri.exists():
        from urllib.parse import urlsplit
        existing=urlsplit(uri.read_text())
        if existing.username!=role or existing.path!='/'+database:
            raise ValueError('Existing environment identity differs; migration required')
    for name in ('database-password','admin-password','jwt-secret','api-secret','redis-password'):
        token(folder,name)
    if not (folder/'fernet-key').exists():
        write_once(folder/'fernet-key',base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())
    certificate(folder,Path(ca),role)
    write_once(folder/'known_hosts',Path(known_hosts).read_text())
    password=quote(token(folder,'database-password'),safe='')
    params='sslmode=verify-full&sslrootcert=/run/airflow-secrets/ca.crt&sslcert=/run/airflow-secrets/client.crt&sslkey=/run/airflow-secrets/client.key'
    write_once(uri,f'postgresql+psycopg://{role}:{password}@postgres:5432/{database}?{params}')
    redis=token(folder,'redis-password')
    write_once(folder/'broker-url',f'redis://:{redis}@redis:6379/0')
    # Native Celery Redis backend never exposes the metadata role to workers.
    write_once(folder/'worker-result-backend',f'redis://:{redis}@redis:6379/1')
    write_once(folder/'redis.conf',f'bind 0.0.0.0\nprotected-mode yes\nrequirepass {redis}\nappendonly yes\ndir /data\nmaxmemory 192mb\nmaxmemory-policy noeviction\n')
    native=folder/'native-connections'
    native.mkdir(mode=0o700,exist_ok=True)
    api_backend=folder/'api-connections';api_backend.mkdir(mode=0o700,exist_ok=True)
    connections={}
    for manifest in load_manifests(target_environment=config['id']):
        p=project_binding(manifest)
        key=folder/(p['id']+'-git')
        if not key.exists():
            subprocess.run(['ssh-keygen','-q','-t','ed25519','-N','','-C','Airflow-Management read-only '+p['id']+' '+config['id'],'-f',str(key)],check=True)
        connections[p['git_conn_id']]={'conn_type':'git','host':p['repository'],'extra':{
            'key_file':'/run/airflow-secrets/'+key.name,'known_hosts_file':'/run/airflow-secrets/known_hosts','strict_host_key_checking':'yes'}}
    for path in (folder/'connections.json',native/'connections.json',api_backend/'connections.json'):
        if not path.exists():atomic_json(path,connections)
        else:
            current=json.loads(path.read_text())
            if any(k not in current or current[k]!=v for k,v in connections.items()):
                raise ValueError('Existing source backend requires explicit reconciliation')
    for path in (folder/'variables.json',native/'variables.json',api_backend/'variables.json'):
        if not path.exists():atomic_json(path,{})
    runtime=folder.parent/'runtime.env'
    write_once(runtime,'AIRFLOW_CONFIG=/opt/airflow/airflow.cfg\nPYTHONPATH=/opt/airflow/config:/opt/airflow\nAIRFLOW_MANAGEMENT_ENVIRONMENT='+config['id']+'\n')
    return {'environment':config['id'],'metadata_database':database,'metadata_role':role,'backend':'redis','secrets_logged':False}


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--ca-dir',required=True,type=Path)
    parser.add_argument('--known-hosts',required=True,type=Path)
    parser.add_argument('--environment',choices=['dev','prd'],required=True)
    parser.add_argument('--state-directory',type=Path,help='Private administrative output, never a consumer input')
    args=parser.parse_args()
    print(json.dumps(bootstrap(args.ca_dir,args.known_hosts,target_environment=args.environment,state_directory=args.state_directory)))
