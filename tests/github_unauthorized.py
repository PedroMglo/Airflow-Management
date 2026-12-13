"""Real non-admin GitHub App identity, never a forged account or approval."""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from resource_requests import authority, gh, marker_item
from resource_workflow import comment_dispatch


def main():
    if os.environ.get('GITHUB_REF')!='refs/heads/main':
        raise RuntimeError('Acceptance only runs from reviewed main')
    repo=authority()['repository'];path=f'repos/{repo}/issues/7'
    issue=gh('GET',path);item=marker_item(issue)
    if item['project_id']!='casa-inteligente' or item['id']!='casa_inteligente_test_raw':
        raise RuntimeError('Only the existing synthetic request may be tested')
    before=gh('GET',f'repos/{repo}/pulls?state=open&per_page=100')
    comment=gh('POST',path+'/comments',{'body':'/approve '+item['request_sha256']})
    if comment['user']['type']!='Bot' or comment['user']['login'] in authority()['administrators']:
        raise RuntimeError('The test must use the real non-admin Actions App identity')
    result=comment_dispatch({'issue':issue,'comment':comment})
    after=gh('GET',f'repos/{repo}/pulls?state=open&per_page=100')
    report={'status':'PASS' if result['status']=='IGNORED' and [p['number'] for p in before]==[p['number'] for p in after] else 'FAIL',
        'identity':comment['user'],'comment_url':comment['html_url'],'handler_result':result,
        'new_authorization_prs':len(after)-len(before),
        'request_sha256':item['request_sha256'],
        'event_limit':'Comments emitted by GITHUB_TOKEN do not trigger another workflow automatically. This test passes the real GitHub-returned identity and comment through the same reviewed handler.',
        'credentials_used':'ephemeral native GITHUB_TOKEN; contents read and issues write only'}
    gh('POST',path+'/comments',{'body':'Teste de conformidade: o pedido de aprovação pelo bot não administrador foi ignorado; não criou PR nem concedeu recursos. Comentário de teste: '+comment['html_url']})
    output=Path(os.environ['RUNNER_TEMP'])/'unauthorized-approval.json'
    output.write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report,indent=2))
    if report['status']!='PASS':raise SystemExit(1)


if __name__=='__main__':main()
