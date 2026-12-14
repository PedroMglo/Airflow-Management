"""Fast validation lane: administrative authorization only, no DAG/runtime execution."""
import argparse
import json
import subprocess
import sys
from pathlib import Path

from jsonschema import Draft202012Validator

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'scripts')]
from approval_registry import record_path
from resource_requests import decode_issue, gh, project


def validate_record(value,filename,item=None):
    schema=json.loads((ROOT/'contracts/v1/approval.schema.json').read_text())
    errors=['Schema rule '+str(error.validator) for error in Draft202012Validator(schema).iter_errors(value)]
    if errors:return errors
    expected={'project_id':value['project_id'],'kind':value['kind'],'id':value['id'],'request_sha256':value['request_sha256'],'environment':value['environment']}
    if record_path(expected)!=filename:errors.append('Authorization path does not match project/type/id/hash')
    p=project(value['project_id'],target_environment=value['environment'])
    if p['environment']!=value['environment']:errors.append('Authorization environment differs from permanent deployment manifest')
    if item is not None:
        for field in ['project_id','kind','id','request_sha256','environment']:
            if item.get(field,'conformance' if field=='environment' else None)!=value[field]:errors.append('Immutable request mismatch: '+field)
        if value['source']!={'repository':item['repository'],'branch':item['branch'],'commit_sha':item['commit'],'path':item['path']}:
            errors.append('Immutable source provenance does not match issue')
    return errors


def check(base,head):
    command=['git','-C',str(ROOT)]
    paths=subprocess.check_output([*command,'diff','--name-only',base,head],text=True).splitlines()
    if not paths or any(not name.startswith('policies/approvals/') or not name.endswith('.json') for name in paths):
        raise ValueError('Fast authorization PRs must change only authorization JSON records')
    reports=[]
    for path in paths:
        metadata=subprocess.check_output([*command,'ls-tree','-l',head,'--',path],text=True).split('\t',1)[0].split()
        if len(metadata)!=4 or metadata[0]!='100644' or int(metadata[3])>32768:
            raise ValueError('Authorization deletion, symlink, executable or oversized record is not allowed')
        value=json.loads(subprocess.check_output([*command,'show',head+':'+path],text=True))
        errors=validate_record(value,path)
        if errors:raise ValueError('; '.join(errors))
        issue=gh('GET',f"repos/PedroMglo/Airflow-Management/issues/{value['issue_number']}")
        item=decode_issue(issue)  # Reads only immutable source objects, never consumer Python.
        errors=validate_record(value,path,item)
        if errors:raise ValueError('; '.join(errors))
        reports.append({'path':path,'status':'PASS','request_sha256':value['request_sha256']})
    return reports


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--base',required=True)
    parser.add_argument('--head',required=True)
    args=parser.parse_args()
    print(json.dumps(check(args.base,args.head),indent=2))
