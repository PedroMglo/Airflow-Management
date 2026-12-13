"""Render native private connection/config files from platform-owned secrets."""
import json
from pathlib import Path

import yaml

ROOT=Path(__file__).resolve().parents[2]
SECRET=ROOT/'.local/secrets'
PRIVATE=ROOT/'.local/generated'
PRIVATE.mkdir(parents=True,exist_ok=True)
runtime={'environment':'conformance','runtime_id':'casa-inteligente-py312-v1',
         'dlt_python':'/opt/airflow/runtimes/casa-inteligente-dlt/bin/python',
         'dbt_binary':'/opt/airflow/runtimes/casa-inteligente/bin/dbt',
         'dbt_profiles':'/opt/airflow/dbt-profiles',
         'artifact_root':'/opt/airflow/artifacts/casa-inteligente',
         'state_dir':'/opt/airflow/project-state/casa-inteligente/conformance'}
(SECRET/'variables.json').write_text(json.dumps({'casa_inteligente_runtime':json.dumps(runtime)}))
marquez={'server':{'applicationConnectors':[{'type':'http','port':5000,'bindHost':'marquez-lineage'}],
                   'adminConnectors':[{'type':'http','port':5001,'bindHost':'127.0.0.1'}]},
         'db':{'driverClass':'org.postgresql.Driver',
               'url':'jdbc:postgresql://postgres:5432/marquez_metadata?sslmode=verify-full&sslrootcert=/run/marquez-secrets/ca.crt&sslcert=/run/marquez-secrets/client.crt&sslkey=/run/marquez-secrets/client.pk8',
               'user':'marquez_metadata','password':(SECRET/'marquez_metadata.password').read_text().strip(),
               'maxSize':5,'minSize':1},
         'migrateOnStartup':True,'flyway':{'cleanDisabled':True},
         'search':{'enabled':False},'graphql':{'enabled':True},'logging':{'level':'INFO'}}
(SECRET/'marquez.yml').write_text(yaml.safe_dump(marquez,sort_keys=False))
for name in ['variables.json','marquez.yml']:
    (SECRET/name).chmod(0o600)
print('Native private configurations rendered; no credential values printed')
