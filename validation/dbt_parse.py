"""Native offline dbt parsing with a disposable, credential-free profile.

This is a validation profile, not an operational connection or authorization.
The actual dbt runtime and connectivity remain separate approved resources.
"""
import re
import subprocess
import tempfile
from pathlib import Path

import yaml

from validation.governance import load


def validation_profile(project_dir,environment):
    path=Path(project_dir)/'dbt_project.yml'
    if path.is_symlink() or not path.is_file():
        raise ValueError('Expected regular dbt_project.yml')
    value=load(path.read_text(encoding='utf-8'))
    profile=value.get('profile') if isinstance(value,dict) else None
    if not isinstance(profile,str) or not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}',profile):
        raise ValueError('dbt project must declare a literal profile name for offline validation')
    if environment not in {'development','conformance','production'}:
        raise ValueError('Unknown dbt validation environment')
    # Preserve the logical target name for target-dependent project configuration.
    # No production profile, credentials, certificates or network are mounted.
    return {profile:{'target':environment,'outputs':{environment:{
        'type':'postgres','host':'127.0.0.1','port':5432,
        'user':'validation','password':'validation-only-not-a-credential',
        'dbname':'validation','schema':'staging','threads':1}}}}


def parse(snapshot,project,image):
    project_dir=Path(snapshot).resolve()/'airflow/dbt'
    profile=validation_profile(project_dir,project['environment'])
    # systemd PrivateTmp is intentionally retained on the administrative runner.
    # Docker's daemon must see the same host input, outside that private namespace.
    from scripts.platform_environment import runtime_uid, state_root
    inputs=state_root(root=Path(__file__).resolve().parents[1])/'validation-inputs'
    inputs.mkdir(mode=0o700,parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='dbt-parse-',dir=inputs.resolve()) as temporary:
        path=Path(temporary)/'profiles.yml'
        path.write_text(yaml.safe_dump(profile,sort_keys=True),encoding='utf-8')
        subprocess.run(['docker','run','--rm','--network','none','--user',f'{runtime_uid()}:0',
            '--cap-drop','ALL','--security-opt','no-new-privileges','--read-only',
            '--tmpfs','/tmp:rw,size=128m','--memory','512m','--cpus','1','--pids-limit','128',
            '--volume',str(project_dir)+':/project:ro,z',
            '--volume',str(path)+':/profiles/profiles.yml:ro,z',
            '--entrypoint',project['runtime']+'/bin/dbt',image,'parse','--project-dir','/project',
            '--profiles-dir','/profiles','--target-path','/tmp/target','--log-path','/tmp/logs'],
            check=True,timeout=120)
