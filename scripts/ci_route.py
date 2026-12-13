"""Select a CI lane by changed paths; authorization PRs do not rebuild runtimes."""
import argparse
import json
import os
import subprocess
from pathlib import Path


def route(paths):
    approvals=bool(paths) and all(path.startswith('policies/approvals/') and path.endswith('.json') for path in paths)
    return {'approvals_only':approvals,'paths':paths}


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--base');parser.add_argument('--head',default='HEAD')
    args=parser.parse_args()
    # A branch-update push may change only approval data while its PR still
    # contains executable changes. Route the complete branch diff, so a fast
    # push check cannot replace the required full PR validation.
    if os.environ.get('GITHUB_EVENT_NAME')=='push' and os.environ.get('GITHUB_REF')!='refs/heads/main':
        args.base=subprocess.check_output(['git','merge-base',args.head,'origin/main'],text=True).strip()
    paths=subprocess.check_output(['git','diff','--no-renames','--name-only',args.base,args.head],text=True).splitlines() if args.base and set(args.base)!={'0'} else []
    result=route(paths)
    if os.environ.get('GITHUB_OUTPUT'):
        with Path(os.environ['GITHUB_OUTPUT']).open('a') as stream:stream.write('approvals_only='+str(result['approvals_only']).lower()+'\n')
    print(json.dumps(result))
