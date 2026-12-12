"""Read private files at runtime, never bake credentials into images."""
import os
from pathlib import Path

root = Path('/run/airflow-secrets')
for key, name in {
    'AIRFLOW__DATABASE__SQL_ALCHEMY_CONN': 'database-uri',
    'AIRFLOW__CELERY__RESULT_BACKEND': 'result-backend',
    'AIRFLOW__CELERY__BROKER_URL': 'broker-url',
    'AIRFLOW__CORE__FERNET_KEY': 'fernet-key',
    'AIRFLOW__API_AUTH__JWT_SECRET': 'jwt-secret',
    'AIRFLOW__API__SECRET_KEY': 'api-secret',
    'DBT_ENV_SECRET_PASSWORD': 'database-password',
}.items():
    os.environ[key] = (root / name).read_text().strip()
os.execv('/entrypoint', ['/entrypoint', *os.sys.argv[1:]])
