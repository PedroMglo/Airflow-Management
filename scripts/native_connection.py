"""Trusted one-shot native Connection provisioner; input is validated request data."""
import json
import sys
from pathlib import Path

from provision_connections import atomic_json, resolve, test_connection

from validation.connections import validate_request


def verify_worker(contract):
    from airflow.configuration import conf
    from airflow.secrets.local_filesystem import LocalFilesystemBackend
    if conf.get('secrets','backend')!='airflow.secrets.local_filesystem.LocalFilesystemBackend':
        return {'status':'PENDING_WORKER_BACKEND'}
    kwargs=json.loads(conf.get('secrets','backend_kwargs'))
    if kwargs.get('connections_file_path')!='/run/airflow-connections/connections.json':
        return {'status':'PENDING_WORKER_BACKEND'}
    connection=LocalFilesystemBackend(**kwargs).get_connection(contract['connection']['conn_id'])
    if connection is None or not connection.password:return {'status':'PENDING_WORKER_BACKEND'}
    for field in ['conn_type','host','port','schema','login']:
        if getattr(connection,field)!=contract['connection'][field]:return {'status':'DRIFT'}
    if connection.extra_dejson!=(contract['connection']['extra'] or {}):return {'status':'DRIFT'}
    fields=contract['connection'].copy()
    conn_id=fields.pop('conn_id')
    fields['password']=connection.password
    ok=test_connection(conn_id,fields)
    return {'status':'VERIFIED' if ok else 'PENDING_CONNECTIVITY','connectivity':'PASS' if ok else 'FAIL'}


def main():
    data=json.load(sys.stdin)
    contract=data['contract'];conn_id=contract['connection']['conn_id']
    errors=validate_request(contract,conn_id+'.yml',contract['request']['project_id'])
    if errors:raise ValueError('Invalid native Connection request')
    if data['action']=='verify':
        print(json.dumps(verify_worker(contract)));return
    output=Path('/out/connections.json')
    values=json.loads(output.read_text())
    if data['action']=='revoke':
        values.pop(conn_id,None);atomic_json(output,values)
        print(json.dumps({'status':'REVOKED'}));return
    if data['action']!='grant':raise ValueError('Unknown administrative action')
    connection=resolve(contract,'/credentials.json')
    if connection is None:
        print(json.dumps({'status':'PENDING_CREDENTIALS'}));return
    if not test_connection(conn_id,connection):
        print(json.dumps({'status':'PENDING_CONNECTIVITY','connectivity':'FAIL'}));return
    values[conn_id]=connection;atomic_json(output,values)
    print(json.dumps({'status':'VERIFIED','connectivity':'PASS'}))


if __name__=='__main__':main()
