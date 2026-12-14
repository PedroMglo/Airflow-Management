"""Native health/SMTP + GitHub Issues incident deduplication, invoked by Actions."""
import argparse
import html
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import yaml
from platform_environment import compose_project, environment, state_root
from resource_requests import ROOT, authority, gh

LABEL='platform:incident'
PENDING='alert:pending'


def native_send(title,body):
    path=state_root(root=ROOT)/'deployments/current.json'
    if path.exists():image=json.loads(path.read_text())['image']
    else:
        # Empty bootstrap has native containers before its first consumer receipt.
        image=subprocess.check_output(['docker','inspect',compose_project()+'-api-1','--format','{{.Image}}'],text=True).strip()
    channel=yaml.safe_load((ROOT/'policies/alerts.yml').read_text())['profiles']['high']['channel']
    code="""import json,sys
from platform_alerts import configure_smtp
if not configure_smtp():raise RuntimeError('SMTP credential pending')
from airflow.providers.smtp.notifications.smtp import SmtpNotifier
request=json.load(sys.stdin)
SmtpNotifier(smtp_conn_id='platform_smtp',to=request['to'],subject=request['subject'],html_content=request['body']).notify({})
"""
    result=subprocess.run(['docker','run','--rm','--network','bridge','--user','1000:0',
        '--cap-drop','ALL','--security-opt','no-new-privileges','--read-only','--memory','384m','--cpus','1',
        '--pids-limit','64','--tmpfs','/tmp:rw,size=64m,uid=1000,gid=0',
        '--env','AIRFLOW_HOME=/tmp/airflow',
        '--volume',str(state_root(root=ROOT)/'secrets/platform-smtp.json')+':/run/airflow-secrets/platform-smtp.json:ro,z',
        '--entrypoint','python','-i',image,'-c',code],
        input=json.dumps({'to':channel['to'],'subject':title,'body':body}),text=True,
        capture_output=True,check=False,timeout=90)
    if result.returncode:raise RuntimeError('Native SMTP notification failed; incident remains pending')


def faults():
    path=state_root(root=ROOT)/'deployments/current.json'
    receipt=json.loads(path.read_text()) if path.exists() else None
    workers=list((receipt or {}).get('worker_images') or {'worker':None})
    names=['api','scheduler','dag-processor',*workers,'triggerer','marquez','marquez-web','redis']
    owners=authority().get('platform_service_projects',{})
    containers=[owners.get(name,compose_project())+'-'+name+'-1' for name in names]+['pmglo-postgresql']
    result=[]
    for container in containers:
        command=subprocess.run(['docker','inspect',container,'--format','{{json .State}}'],
            text=True,capture_output=True,check=False)
        if command.returncode:result.append(container+': unavailable');continue
        state=json.loads(command.stdout)
        if not state.get('Running') or state.get('Health',{}).get('Status')!='healthy':
            result.append(container+': '+state.get('Health',{}).get('Status',state.get('Status','unknown')))
    path=state_root(root=ROOT)/'deployments/current.json'
    if not path.exists():
        from deployments import load_manifests
        if any(m['enabled'] for m in load_manifests()):result.append('Deployment receipt: MISSING')
        return result
    receipt=json.loads(path.read_text())
    states=json.loads((state_root(root=ROOT)/'generated/authorization/resources.json').read_text())['resources']
    for project in receipt['projects']:
        for request in project.get('resource_requirements',[]):
            key=project['id']+':'+request['kind']+':'+request['id']
            value=states.get(key,{})
            if value.get('status')!='VERIFIED' or value.get('request_sha256')!=request['request_sha256']:
                result.append(key+': '+value.get('status','MISSING'))
            elif value.get('expires_at') and datetime.fromisoformat(value['expires_at'])<=datetime.now(UTC):
                result.append(key+': EXPIRED')
    return result


def reconcile_incident(key,errors):
    repo=authority()['repository'];base=f'repos/{repo}'
    marker='<!-- airflow-platform-alert:'+key+' -->'
    issues=gh('GET',base+'/issues?state=open&per_page=100')
    issue=next((v for v in issues if not v.get('pull_request') and (v.get('body') or '').startswith(marker)),None)
    changed=False
    if not errors:
        if issue:
            gh('POST',base+f"/issues/{issue['number']}/comments",{'body':'Recuperação confirmada pelos controlos nativos. A incidência foi encerrada automaticamente.'})
            gh('PATCH',base+f"/issues/{issue['number']}",{'state':'closed','state_reason':'completed'})
            changed=True
        return {'status':'HEALTHY','incident_closed':bool(issue),'changed':changed}
    if issue is None:
        labels={v['name'] for v in gh('GET',base+'/labels?per_page=100')}
        for label in [LABEL,PENDING]:
            if label not in labels:gh('POST',base+'/labels',{'name':label,'color':'d73a4a'})
        issue=gh('POST',base+'/issues',{'title':'Plataforma: '+key+' indisponível',
            'body':marker+'\n\nDetetado por health checks/reconciliação nativos.\n\n'+
                '\n'.join('- '+error for error in errors)+'\n\nSem payloads ou credenciais. A monitorização não repete tasks de dados.',
            'labels':[LABEL,PENDING]})
        changed=True
    pending=any(v['name']==PENDING for v in issue['labels'])
    if pending:
        native_send('[Airflow-Management] Incidência: '+key,
            '<p>'+html.escape('; '.join(errors))+'</p><p><a href="'+issue['html_url']+'">Incidência operacional</a></p>')
        labels=[v['name'] for v in issue['labels'] if v['name']!=PENDING]
        gh('PATCH',base+f"/issues/{issue['number']}",{'labels':labels})
        gh('POST',base+f"/issues/{issue['number']}/comments",{'body':'Alerta enviado pelo SmtpNotifier oficial. Repetições da mesma incidência não reenviam emails; a recuperação encerra esta issue.'})
        changed=True
    return {'status':'UNHEALTHY','issue':issue['number'],'email_sent':pending,'changed':changed}


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--event',choices=['health','deployment_failure','deployment_success'],default='health')
    parser.add_argument('--result-path',type=Path);args=parser.parse_args()
    suffix='' if environment()['id']=='dev' else ':prd'
    if args.event=='health':result=reconcile_incident('health'+suffix,faults())
    elif args.event=='deployment_failure':result=reconcile_incident('deployment'+suffix,['O workflow de deployment falhou; consultar os logs oficiais do GitHub Actions.'])
    else:
        if not args.result_path or not args.result_path.is_file():raise RuntimeError('Native deployment result is required')
        state=json.loads(args.result_path.read_text())['status']
        result=reconcile_incident('deployment'+suffix,[]) if state in ['PASS','UNCHANGED'] else {'status':state,'changed':False}
    if result.get('changed'):
        gh('POST',f"repos/{authority()['repository']}/actions/workflows/issue-organization.yml/dispatches",{'ref':'main'})
    print(json.dumps(result,indent=2))


if __name__=='__main__':main()
