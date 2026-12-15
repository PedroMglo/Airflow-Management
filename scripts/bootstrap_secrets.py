"""Idempotent private environment bootstrap; never replace existing identities.

Uses the existing PostgreSQL CA, native Redis and official filesystem backend.
Database creation/HBA are a separate administrative step. No consumer defaults.
"""
import argparse
import base64
import json
import re
import secrets
import stat
import subprocess
from pathlib import Path
from urllib.parse import quote, urlsplit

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


def imported_postgres_identity(directory, config):
    folder = Path(directory)
    if folder.is_symlink() or not folder.is_dir() or folder.stat().st_mode & 0o077:
        raise ValueError('PostgreSQL identity directory must be private')
    files = ('identity.json', 'database-password', 'ca.crt', 'client.crt', 'client.key')
    contents = {}
    for name in files:
        path = folder / name
        metadata = path.lstat()
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_mode & 0o077 or metadata.st_size > 65536:
            raise ValueError('PostgreSQL identity requires bounded private regular files')
        contents[name] = path.read_text()
    identity = {'environment': config['id'], 'database': config['metadata_database'],
                'role': config['metadata_role']}
    if json.loads(contents.pop('identity.json')) != identity or not contents['database-password'].strip():
        raise ValueError('Delivered PostgreSQL identity differs from the environment')

    def openssl(*args):
        return subprocess.check_output(['openssl', *args], stderr=subprocess.DEVNULL)

    cert, key, ca = (str(folder / name) for name in ('client.crt', 'client.key', 'ca.crt'))
    try:
        openssl('verify', '-purpose', 'sslclient', '-CAfile', ca, cert)
        subject = openssl('x509', '-in', cert, '-noout', '-subject', '-nameopt', 'RFC2253')
        public = openssl('x509', '-in', cert, '-noout', '-pubkey')
        private_public = openssl('pkey', '-in', key, '-passin', 'pass:', '-pubout')
    except subprocess.CalledProcessError:
        raise ValueError('Delivered PostgreSQL TLS identity could not be verified') from None
    if subject.decode().strip() != 'subject=CN=' + identity['role'] or public != private_public:
        raise ValueError('Delivered PostgreSQL certificate or key differs from the registered role')
    return contents


def bootstrap(ca,known_hosts,*,target_environment=None,state_directory=None,postgres_identity_dir=None):
    config=environment(target_environment)
    if (ca is None) == (postgres_identity_dir is None):
        raise ValueError('Select exactly one PostgreSQL identity source')
    imported = imported_postgres_identity(postgres_identity_dir, config) if postgres_identity_dir else None
    state=Path(state_directory) if state_directory is not None else state_root(target_environment)
    state.mkdir(mode=0o700,parents=True,exist_ok=True)
    if state.stat().st_mode&0o022:raise ValueError('Administrative state must not be writable by others')
    folder=state/'secrets'
    folder.mkdir(mode=0o700,parents=True,exist_ok=True)
    if imported and (folder.is_symlink() or folder.stat().st_mode & 0o077):
        raise ValueError('Airflow secret directory must be private')
    database=config['metadata_database'];role=config['metadata_role']
    if not all(re.fullmatch(r'[a-z][a-z0-9_]{0,62}',v) for v in (database,role)):
        raise ValueError('Invalid central metadata identity')
    # Detect a wrong environment before creating certificates or changing any file.
    uri=folder/'database-uri'
    if uri.is_symlink():
        raise ValueError('Refuse linked secret destination')
    if uri.exists():
        existing=urlsplit(uri.read_text())
        if existing.username!=role or existing.path!='/'+database:
            raise ValueError('Existing environment identity differs; migration required')
    if imported:
        # Check the whole handoff before writing any file. Rotation is an explicit operation.
        if uri.exists() and uri.read_text() != postgres_uri(role, database, imported['database-password']):
            raise ValueError('Existing PostgreSQL URI differs; explicit migration required')
        for name, value in imported.items():
            path = folder / name
            if path.is_symlink() or (path.exists() and (
                not path.is_file() or path.stat().st_mode & 0o077 or path.read_text() != value
            )):
                raise ValueError('Existing PostgreSQL identity differs; explicit migration required')
        for name, value in imported.items():
            write_once(folder / name, value)
    else:
        token(folder,'database-password')
        certificate(folder,Path(ca),role)
    for name in ('admin-password','jwt-secret','api-secret','redis-password'):
        token(folder,name)
    if not (folder/'fernet-key').exists():
        write_once(folder/'fernet-key',base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())
    write_once(folder/'known_hosts',Path(known_hosts).read_text())
    write_once(uri,postgres_uri(role,database,token(folder,'database-password')))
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


def postgres_uri(role, database, password):
    password = quote(password.strip(), safe='')
    params = ('sslmode=verify-full&sslrootcert=/run/airflow-secrets/ca.crt'
              '&sslcert=/run/airflow-secrets/client.crt&sslkey=/run/airflow-secrets/client.key')
    return f'postgresql+psycopg://{role}:{password}@postgres:5432/{database}?{params}'


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    identity = parser.add_mutually_exclusive_group(required=True)
    identity.add_argument('--ca-dir',type=Path)
    identity.add_argument('--postgres-identity-dir',type=Path)
    parser.add_argument('--known-hosts',required=True,type=Path)
    parser.add_argument('--environment',choices=['dev','prd'],required=True)
    parser.add_argument('--state-directory',type=Path,help='Private administrative output, never a consumer input')
    args=parser.parse_args()
    print(json.dumps(bootstrap(args.ca_dir,args.known_hosts,target_environment=args.environment,
          state_directory=args.state_directory,postgres_identity_dir=args.postgres_identity_dir)))
