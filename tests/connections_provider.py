"""Native provider negative tests with synthetic values; no metadata DB writes."""
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path[:0]=['/opt/airflow','/opt/airflow/management']
from provision_connections import resolve, test_connection

request={'contract_version':1,'connection':{'conn_id':'casa_inteligente_test_raw','conn_type':'postgres',
    'description':'Synthetic test only','host':'postgres','port':5432,'schema':'casa_inteligente_conformance',
    'login':'casa_inteligente_test_raw','password':None,'extra':{'sslmode':'verify-full','connect_timeout':1}},
    'credentials':{'secret_ref':'casa_inteligente_conformance_raw'},'request':{'project_id':'casa-inteligente'}}
with tempfile.TemporaryDirectory() as temp:
    missing=Path(temp)/'missing.json'
    assert resolve(request,missing) is None
    missing.write_text('{}')
    assert resolve(request,missing) is None
    # Public SDK Connection + PostgresHook. No server listens on localhost:1.
    failed=test_connection('casa_inteligente_test_raw',{'conn_type':'postgres','description':'Synthetic failure',
        'host':'127.0.0.1','port':1,'schema':'fixture','login':'fixture','password':'synthetic',
        'extra':{'sslmode':'verify-full','connect_timeout':1}})
    assert failed is False
checks=['missing credential file remains pending','unknown credential reference remains pending',
    'official provider connection failure is false']
if os.environ.get('DISPOSABLE_POSTGRES_FIXTURE')=='true':
    # This process must share only the network namespace of the disposable DB,
    # never production networks or credentials. TLS disabled is fixture-only.
    assert test_connection('fixture_native',{'conn_type':'postgres','description':'Disposable fixture',
        'host':'postgres','port':5432,'schema':'casa_inteligente_conformance','login':'fixture_raw',
        'password':'fixture','extra':{'sslmode':'disable','connect_timeout':1}}) is True
    checks.append('official provider SELECT 1 succeeds with the low-privilege fixture identity')
print(json.dumps({'status':'PASS','checks':checks}))
