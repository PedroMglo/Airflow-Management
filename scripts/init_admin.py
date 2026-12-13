"""Idempotent FAB admin bootstrap; password stays in a mounted private file."""
from pathlib import Path

from airflow.providers.fab.www.app import create_app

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
