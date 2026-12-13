"""Small authenticated client for the official Airflow public REST API."""
import json
from pathlib import Path
from urllib.request import Request, urlopen

ROOT=Path(__file__).resolve().parents[1]

from platform_environment import environment, state_root


def client(base_url=None,*,target_environment=None):
    selected=environment(target_environment)
    base_url=base_url or selected['api_url']
    password=(state_root(selected['id'])/'secrets/admin-password').read_text().strip()
    request=Request(base_url+'/auth/token',data=json.dumps({'username':'admin','password':password}).encode(),
                    headers={'Content-Type':'application/json'})
    with urlopen(request,timeout=10) as response:
        token=json.load(response)['access_token']
    def api(path,value=None,method='GET'):
        request=Request(base_url+path,data=json.dumps(value).encode() if value is not None else None,
                        method=method,headers={'Content-Type':'application/json','Authorization':'Bearer '+token})
        with urlopen(request,timeout=20) as response:
            raw=response.read()
        return json.loads(raw) if raw else None
    return api
