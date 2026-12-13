"""Idempotent FAB admin bootstrap; password stays in a mounted private file."""
import json
import subprocess
from pathlib import Path

from airflow.providers.fab.www.app import create_app
from resource_gate import gate_pool

app = create_app(enable_plugins=False)
with app.app_context():
    sm = app.appbuilder.sm
    if not sm.find_user(username='admin'):
        user = sm.add_user(username='admin', first_name='Airflow', last_name='Admin',
                           email='admin@localhost', role=sm.find_role('Admin'),
                           password=Path('/run/airflow-secrets/admin-password').read_text().strip())
        if not user:
            raise RuntimeError('FAB user creation failed')
print('FAB administrator ready')


# Only the zero-slot gate is structural. Resource pools require independent grants.
projects=json.loads(Path('/opt/airflow/config/approved.json').read_text())['projects']
for project in projects:
    if project['enabled']:
        subprocess.run(['airflow','pools','set',gate_pool(project['id']),'0','Pending resource approvals'],check=True)
