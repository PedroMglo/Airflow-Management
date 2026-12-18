"""Recover a stale read via an existing native workflow on reviewed main.

No checkout changes during a transaction, no approval, no retry of ambiguous
mutations. Periodic Actions remains the fallback if CI/quota/dispatch is pending.
"""
import os

from resource_requests import authority, gh

WORKFLOWS={'deploy.yml','reconcile-resources.yml','resource-requests.yml','request-deployment.yml'}


def recover_revision(result,workflow,*,api=gh):
    if result.get('status')!='DEFERRED_REVISION':return result
    if workflow not in WORKFLOWS:raise ValueError('Unknown administrative recovery workflow')
    repo=authority()['repository'];prefix=f'repos/{repo}'
    current=api('GET',prefix+'/branches/main')
    if not current.get('protected'):return result|{'recovery':'WAIT_PROTECTED_MAIN'}
    head=current['commit']['sha']
    runs=api('GET',prefix+f'/actions/workflows/validate.yml/runs?head_sha={head}&event=push')['workflow_runs']
    trusted=[r for r in runs if r['head_sha']==head and r.get('head_branch')=='main'
             and r.get('event')=='push' and r.get('path')=='.github/workflows/validate.yml']
    if not trusted or trusted[0].get('conclusion')!='success':return result|{'recovery':'WAIT_NATIVE_CI'}
    active=api('GET',prefix+f'/actions/workflows/{workflow}/runs?head_sha={head}')['workflow_runs']
    run_id=os.getenv('GITHUB_RUN_ID')
    if any(str(r['id'])!=run_id and r['head_sha']==head
           and r.get('status') in ('queued','in_progress','waiting','pending','requested') for r in active):
        return result|{'recovery':'ALREADY_SCHEDULED','recovery_revision':head}
    # A dispatch with no inputs must not repeat a pinned rollback/reactivation.
    # The fresh discovery lane re-resolves current scope and immutable inputs.
    if workflow=='request-deployment.yml' and (os.getenv('COMMIT_SHA') or os.getenv('REACTIVATE_PROJECT')=='true'):
        return result|{'recovery':'PERIODIC_DISCOVERY','recovery_revision':head}
    api('POST',prefix+f'/actions/workflows/{workflow}/dispatches',{'ref':'main'})
    return result|{'recovery':'FRESH_MAIN_DISPATCHED','recovery_revision':head}
