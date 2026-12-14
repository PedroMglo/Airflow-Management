"""Provision new platform-owned identities; never alter passwords/roles of others.

The narrow HBA include restricts only these new roles to their authorized DBs.
Server reload is non-disruptive; original HBA is backed up inside PGDATA.
"""
import argparse
import json
import secrets
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SECRET = ROOT/'.local/secrets'
CONTAINER = 'pmglo-postgresql'
ROLES = ['casa_inteligente_test_raw','casa_inteligente_test_dbt','marquez_metadata']


def sql(statement, database='postgres'):
    command=['docker','exec','-i','-u','postgres',CONTAINER,'psql','-v','ON_ERROR_STOP=1','-At','-d',database]
    result=subprocess.run(command,input=statement,text=True,capture_output=True,check=False)
    if result.returncode:
        message=result.stderr
        for name in ROLES:
            path=SECRET/(name+'.password')
            if path.exists():message=message.replace(path.read_text().strip(),'[REDACTED]')
        raise RuntimeError(message)
    return result.stdout.strip()


def main(ca):
    SECRET.mkdir(mode=0o700,parents=True,exist_ok=True)
    for role in ROLES:
        password_file=SECRET/(role+'.password')
        exists=sql("SELECT 1 FROM pg_roles WHERE rolname='"+role+"'")
        if exists and not password_file.exists():
            raise RuntimeError('Existing identity without this project secret: '+role)
        if not password_file.exists():
            password_file.touch(mode=0o600)
            password_file.write_text(secrets.token_urlsafe(40))
        if not exists:
            password=password_file.read_text().strip()
            sql("SET log_statement='none'; CREATE ROLE "+role+" LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION CONNECTION LIMIT 12 PASSWORD '"+password+"';")
        key=SECRET/(role+'.key')
        cert=SECRET/(role+'.crt')
        if not key.exists():
            subprocess.run(['openssl','req','-new','-newkey','rsa:3072','-nodes','-keyout',str(key),'-out',str(SECRET/(role+'.csr')),'-subj','/CN='+role],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        if not cert.exists():
            ext=SECRET/(role+'.ext');ext.write_text('basicConstraints=CA:FALSE\nkeyUsage=digitalSignature,keyEncipherment\nextendedKeyUsage=clientAuth\n')
            subprocess.run(['openssl','x509','-req','-in',str(SECRET/(role+'.csr')),'-CA',str(ca/'ca.crt'),'-CAkey',str(ca/'ca.key'),'-set_serial','0x'+secrets.token_hex(16),'-out',str(cert),'-days','365','-sha256','-extfile',str(ext)],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        if role=='marquez_metadata':
            subprocess.run(['openssl','pkcs8','-topk8','-inform','PEM','-outform','DER','-in',str(key),'-out',str(SECRET/(role+'.pk8')),'-nocrypt'],check=True)
        for path in SECRET.glob(role+'.*'):path.chmod(0o600)
    for database,owner in [('casa_inteligente_conformance','postgres'),('marquez_metadata','marquez_metadata')]:
        if not sql("SELECT 1 FROM pg_database WHERE datname='"+database+"'"):
            sql('CREATE DATABASE '+database+' OWNER '+owner+'; REVOKE ALL ON DATABASE '+database+' FROM PUBLIC;')
    sql('''GRANT CONNECT ON DATABASE casa_inteligente_conformance TO casa_inteligente_test_raw,casa_inteligente_test_dbt;
GRANT TEMPORARY ON DATABASE casa_inteligente_conformance TO casa_inteligente_test_dbt;
CREATE SCHEMA IF NOT EXISTS raw AUTHORIZATION casa_inteligente_test_raw;
CREATE SCHEMA IF NOT EXISTS raw_staging AUTHORIZATION casa_inteligente_test_raw;
CREATE SCHEMA IF NOT EXISTS staging AUTHORIZATION casa_inteligente_test_dbt;
CREATE SCHEMA IF NOT EXISTS intermediate AUTHORIZATION casa_inteligente_test_dbt;
CREATE SCHEMA IF NOT EXISTS marts AUTHORIZATION casa_inteligente_test_dbt;
GRANT USAGE ON SCHEMA raw TO casa_inteligente_test_dbt;
GRANT SELECT ON ALL TABLES IN SCHEMA raw TO casa_inteligente_test_dbt;
ALTER DEFAULT PRIVILEGES FOR ROLE casa_inteligente_test_raw IN SCHEMA raw GRANT SELECT ON TABLES TO casa_inteligente_test_dbt;
''','casa_inteligente_conformance')
    shutil.copyfile(ca/'ca.crt',SECRET/'ca.crt')
    fragment=(ROOT/'infrastructure/postgres/pg_hba.platform.conf').read_text()
    hba=sql('SHOW hba_file;')
    folder=str(Path(hba).parent)
    include=folder+'/data-platform_hba.conf'
    # All paths are returned by PostgreSQL and verified to remain in its PGDATA.
    if not hba.startswith('/var/lib/postgresql/') or "'" in hba:raise ValueError('Unexpected HBA path')
    subprocess.run(['docker','exec','-i','-u','postgres',CONTAINER,'sh','-ec','umask 077; cat > "$1"','sh',include],input=fragment,text=True,check=True)
    marker="include_if_exists '"+include+"'"
    command='''if ! head -n 1 "$1" | cmp -s - "$2"; then
  test -f "$1.before-data-platform-v1" || cp -p "$1" "$1.before-data-platform-v1"
  cat "$2" "$1" > "$1.platform-candidate"
  chmod 600 "$1.platform-candidate"
  mv "$1.platform-candidate" "$1"
fi'''
    marker_file=include+'.include'
    subprocess.run(['docker','exec','-i','-u','postgres',CONTAINER,'sh','-ec','umask 077; cat > "$1"','sh',marker_file],input=marker+'\n',text=True,check=True)
    subprocess.run(['docker','exec','-u','postgres',CONTAINER,'sh','-ec',command,'sh',hba,marker_file],check=True)
    errors=sql("SELECT coalesce(error,'') FROM pg_hba_file_rules WHERE error IS NOT NULL;")
    if errors:raise RuntimeError('HBA parse failed: '+errors)
    sql('SELECT pg_reload_conf();')
    print(json.dumps({'roles':ROLES,'databases':['casa_inteligente_conformance','marquez_metadata'],'hba':'narrow include active; existing rules preserved','server_restart':False}))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--ca-dir',type=Path,required=True)
    main(parser.parse_args().ca_dir)
