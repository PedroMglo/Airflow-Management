"""Explicit first-install DDL, refusing any existing Airflow identity/database."""
from pathlib import Path
import subprocess

command = ['docker','exec','-u','postgres','pmglo-postgresql','psql','-v','ON_ERROR_STOP=1','-d','postgres']
check = subprocess.run(command+['-Atc',"SELECT rolname FROM pg_roles WHERE rolname='airflow_metadata'; SELECT datname FROM pg_database WHERE datname='airflow_metadata';"],capture_output=True,text=True,check=True)
if check.stdout.strip():
    raise SystemExit('Existing Airflow principal/database: review instead of altering it')
p = (Path(__file__).resolve().parents[1]/'.local/secrets/database-password').read_text().strip()
assert p and all(c.isalnum() or c in '-_' for c in p)
sql = ("SET log_statement='none';\n"
       "CREATE ROLE airflow_metadata LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION CONNECTION LIMIT 40 PASSWORD '"+p+"';\n"
       "CREATE DATABASE airflow_metadata OWNER airflow_metadata ENCODING 'UTF8';\n"
       "REVOKE ALL ON DATABASE airflow_metadata FROM PUBLIC;\n")
command.insert(2,'-i')
subprocess.run(command,input=sql,text=True,check=True)
