"""Expose generic names for already audited venvs without relocating entrypoints."""
from pathlib import Path

root=Path('/opt/airflow/runtimes')
for command in ('dbt','dlt'):
    candidates={p.resolve() for p in root.iterdir() if (p/'bin'/command).is_file()}
    if len(candidates)!=1:raise RuntimeError('Expected exactly one audited '+command+' runtime')
    runtime=candidates.pop()
    if not runtime.is_relative_to(root):raise RuntimeError('Runtime outside image-owned root')
    alias=root/command
    if alias.exists():
        if alias.resolve()!=runtime:raise RuntimeError('Conflicting runtime alias')
    else:alias.symlink_to(runtime.name,target_is_directory=True)
