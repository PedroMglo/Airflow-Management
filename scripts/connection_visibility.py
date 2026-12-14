"""Derived native UI records. Credentials remain exclusively in Secrets Backends."""
import json
from urllib.error import HTTPError
from urllib.parse import quote

from airflow_api import client

MARKER='[Airflow-Management: Secrets Backend]'


def payload(item,state):
    contract=item.get('bindings',{}).get('connection',item['request']['connection'])
    if contract['password'] is not None:raise ValueError('Never mirror a credential into the metastore')
    description=(contract.get('description') or '')+'\n\n'+MARKER+'\n'
    description+='Projeto: '+item['project_id']+' | Estado: '+state['status']+'\n'
    description+='Credenciais exclusivamente no Secrets Backend. Registo visual gerado; alterações pela UI serão reconciliadas.\n'
    description+='Pedido: '+item['request_sha256']
    if state.get('issue'):description+='\nhttps://github.com/PedroMglo/Airflow-Management/issues/'+str(state['issue'])
    return {'connection_id':contract['conn_id'],
        **{key:contract.get(key) for key in ['conn_type','host','port','schema','login']},
        'description':description,'password':None,
        'extra':json.dumps(contract.get('extra') or {},sort_keys=True)}


def reconcile_visibility(item,state,api=None):
    approval=state.get('approval') or {}
    if not approval:return {'status':'NOT_AUTHORIZED'}
    api=api or client();wanted=payload(item,state)
    path='/api/v2/connections/'+quote(wanted['connection_id'],safe='')
    try:current=api(path)
    except HTTPError as exc:
        if exc.code!=404:raise
        current=None
    if current is None:
        if approval.get('decision')!='approve':return {'status':'NOT_CREATED'}
        api('/api/v2/connections',wanted,'POST')
        return {'status':'CREATED','credentials_in_metastore':False}
    if MARKER not in (current.get('description') or ''):
        raise RuntimeError('Existing unmanaged UI Connection requires explicit review; no overwrite')
    same=all(current.get(key)==value for key,value in wanted.items() if key!='extra')
    same=same and json.loads(current.get('extra') or '{}')==json.loads(wanted['extra'])
    if not same:api(path,wanted,'PATCH')
    return {'status':'UNCHANGED' if same else 'UPDATED','credentials_in_metastore':False}
