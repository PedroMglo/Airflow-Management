"""Reconcile open request bodies only; never authorize or provision resources.

Run once per project using its authorized read-only Git checkout. Inventory
includes other projects so the operator can account for every open request.
"""
import argparse
import json
import subprocess

from resource_requests import (
    DISPLAY_VERSION,
    LEGACY_MARKER,
    MARKER,
    authority,
    body,
    canonical,
    decode_issue,
    gh,
    marker_item,
    pages,
)


def reconcile(project_id,*,write=False):
    repo=authority()['repository']
    inventory=[];planned=[]
    for issue in pages(f'repos/{repo}/issues?state=open'):
        raw=issue.get('body') or ''
        if 'pull_request' in issue or not any(raw.startswith(m) for m in [MARKER,LEGACY_MARKER]):continue
        parsed=marker_item(issue)
        record={'issue':issue['number'],'project_id':parsed['project_id'],
                'request_sha256':parsed['request_sha256'],'display_version':parsed.get('display_version')}
        inventory.append(record)
        if parsed['project_id']!=project_id:continue
        original=decode_issue(issue)
        replacement=body(original|{'display_version':DISPLAY_VERSION})
        decoded=decode_issue(issue|{'body':replacement})
        if canonical(decoded)!=canonical(original|{'display_version':DISPLAY_VERSION}):
            raise ValueError('Presentation migration changed authorized content')
        if raw==replacement:
            record['status']='UNCHANGED';continue
        scan=subprocess.run(['gitleaks','stdin','--redact','--no-banner'],input=canonical(decoded),
                            text=True,capture_output=True,check=False)
        if scan.returncode:raise ValueError('Secret scan failed; request must not be republished')
        record['status']='PLANNED'
        planned.append((issue,replacement,decoded,record))
    # Validate the entire project before the first write. Re-read before each
    # PATCH and after it; a rerun resumes safely after a partial network failure.
    for issue,replacement,expected,record in planned:
        if not write:continue
        endpoint=f"repos/{repo}/issues/{issue['number']}"
        current=gh('GET',endpoint)
        if current['state']!='open' or current['body']!=issue['body']:
            raise ValueError('Request changed during migration; inventory again')
        gh('PATCH',endpoint,{'body':replacement})
        actual=gh('GET',endpoint)
        if actual['body']!=replacement or canonical(decode_issue(actual))!=canonical(expected):
            raise ValueError('Migrated issue failed API read-back validation')
        record['status']='UPDATED'
    return {'project_id':project_id,'write':write,'inventory':inventory}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project-id',required=True)
    parser.add_argument('--write',action='store_true')
    args=parser.parse_args()
    print(json.dumps(reconcile(args.project_id,write=args.write),indent=2))
