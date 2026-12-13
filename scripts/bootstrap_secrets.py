"""Generate private project secrets and request a certificate from the existing CA.

Does not create/alter databases, install services or access PIF. Repository access
is configured separately with a read-only GitHub deploy key.
"""
import argparse
import base64
import json
import secrets
import shutil
import subprocess
from pathlib import Path

from catalog import load

parser = argparse.ArgumentParser()
parser.add_argument('--ca-dir', required=True, type=Path)
args = parser.parse_args()
root = Path(__file__).resolve().parents[1]
state = root/'.local'
state.mkdir(mode=0o700, exist_ok=True)
s = state/'secrets'
s.mkdir(mode=0o700, exist_ok=True)
for name in ['database-password', 'admin-password', 'jwt-secret', 'api-secret', 'redis-password']:
    p = s/name
    if not p.exists():
        p.touch(mode=0o600)
        p.write_text(secrets.token_urlsafe(48))
if not (s/'fernet-key').exists():
    p = s/'fernet-key'
    p.touch(mode=0o600)
    p.write_text(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())
if not (s/'client.key').exists():
    subprocess.run(['openssl','req','-new','-newkey','rsa:3072','-nodes',
                    '-keyout',str(s/'client.key'),'-out',str(s/'client.csr'),
                    '-subj','/CN=airflow_metadata'],check=True)
    (s/'client.ext').write_text('basicConstraints=CA:FALSE\nkeyUsage=digitalSignature,keyEncipherment\nextendedKeyUsage=clientAuth\n')
    subprocess.run(['openssl','x509','-req','-in',str(s/'client.csr'),
                    '-CA',str(args.ca_dir/'ca.crt'),'-CAkey',str(args.ca_dir/'ca.key'),
                    '-set_serial','0x'+secrets.token_hex(16),'-out',str(s/'client.crt'),
                    '-days','365','-sha256','-extfile',str(s/'client.ext')],check=True)
shutil.copyfile(args.ca_dir/'ca.crt',s/'ca.crt')
sources={}
for project in load()['projects']:
    if not project['enabled']:continue
    key=project['id']+'-git'
    conn_id=project['git_conn_id']
    if conn_id in sources:raise ValueError('Duplicate Git Connection ID')
    if not (s/key).exists():
        subprocess.run(['ssh-keygen','-q','-t','ed25519','-N','','-C',
                        'Airflow-Management read-only '+project['id'],'-f',str(s/key)],check=True)
    sources[conn_id]={'conn_type':'git','host':project['repository'],
        'extra':{'key_file':'/run/airflow-secrets/'+key,'known_hosts_file':'/run/airflow-secrets/known_hosts',
                 'strict_host_key_checking':'yes'}}
p = (s/'database-password').read_text().strip()
params = 'sslmode=verify-full&sslrootcert=/run/airflow-secrets/ca.crt&sslcert=/run/airflow-secrets/client.crt&sslkey=/run/airflow-secrets/client.key'
(s/'database-uri').write_text(f'postgresql+psycopg://airflow_metadata:{p}@postgres:5432/airflow_metadata?{params}')
(s/'result-backend').write_text(f'db+postgresql+psycopg://airflow_metadata:{p}@postgres:5432/airflow_metadata?{params}')
rp = (s/'redis-password').read_text().strip()
(s/'broker-url').write_text(f'redis://:{rp}@redis:6379/0')
(s/'redis.conf').write_text(f'bind 0.0.0.0\nprotected-mode yes\nrequirepass {rp}\nappendonly yes\ndir /data\nmaxmemory 192mb\nmaxmemory-policy noeviction\n')
(s/'connections.json').write_text(json.dumps(sources))
for p in s.iterdir():
    p.chmod(0o600)
print('Private bootstrap complete. Register public deploy key; provision dedicated DB separately.')
