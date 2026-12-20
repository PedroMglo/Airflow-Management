"""Read private files at runtime, never bake credentials into images."""
import os
from pathlib import Path

from network_bootstrap import wait_for_network_policy

wait_for_network_policy()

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
