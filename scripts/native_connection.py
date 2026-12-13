"""Trusted one-shot native Connection provisioner; input is validated request data."""
import json
import sys
from pathlib import Path

from provision_connections import atomic_json, resolve, test_connection

from validation.connections import validate_request


def main():
    data=json.load(sys.stdin)
    contract=data['contract'];conn_id=contract['connection']['conn_id']
    errors=validate_request(contract,conn_id+'.yml',contract['request']['project_id'])
    if errors:raise ValueError('Invalid native Connection request')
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
