"""Read private files at runtime, never bake credentials into images."""
import os
from pathlib import Path

if (os.sys.argv[1:2] == ['dag-processor']
        and os.environ.get('AIRFLOW_MANAGEMENT_DAG_GIT_SSH_DEADLINE') == '1'):
    os.environ['PATH'] = '/opt/airflow/management/git-ssh-deadline:' + os.environ['PATH']

root = Path('/run/airflow-secrets')
for key, name in {
    'AIRFLOW__DATABASE__SQL_ALCHEMY_CONN': 'database-uri',
    'AIRFLOW__CELERY__RESULT_BACKEND': 'worker-result-backend',
    'AIRFLOW__CELERY__BROKER_URL': 'broker-url',
    'AIRFLOW__CORE__FERNET_KEY': 'fernet-key',
    'AIRFLOW__API_AUTH__JWT_SECRET': 'jwt-secret',
    'AIRFLOW__API__SECRET_KEY': 'api-secret',
}.items():
    if (root / name).exists():
        os.environ[key] = (root / name).read_text().strip()
if os.sys.argv[1:2] in [['dag-processor'],['scheduler']]:
    from platform_alerts import configure_smtp
    configure_smtp()
os.execv('/entrypoint', ['/entrypoint', *os.sys.argv[1:]])
