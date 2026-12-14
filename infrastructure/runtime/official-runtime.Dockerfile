# Control plane and dbt-only workers use upstream distributions, without dlt.
# Existing dependency images and environments remain available for rollback.
ARG AIRFLOW_BASE=apache/airflow:3.4.1-python3.12@sha256:b988b8debfe3aa993395fb5d276547e50c0e4dd38f53ecac457cb38586b8e3e7
FROM ${AIRFLOW_BASE} AS core
USER airflow
COPY runtime/airflow.lock /tmp/airflow.lock
RUN pip install --no-cache-dir --require-hashes -r /tmp/airflow.lock && pip check
USER root
# Optional cloud SDKs/build tools are outside this platform's selected stack.
RUN PYTHONPATH=/home/airflow/.local/lib/python3.12/site-packages python -m pip uninstall -y apache-airflow-providers-google google-cloud-aiplatform ray uv
RUN apt-get remove -y --no-auto-remove docker-ce-cli
USER airflow
RUN python -m pip check \
 && python -c "import importlib.util; from airflow.sdk import Asset, DAG, task; from airflow.providers.git.bundles.git import GitDagBundle; from airflow.providers.postgres.hooks.postgres import PostgresHook; from airflow.providers.smtp.notifications.smtp import SmtpNotifier; assert all(importlib.util.find_spec(name) is None for name in ['dlt', 'dbt', 'orjson']); print('OFFICIAL_CORE_ONLY_PASS')"

FROM core AS dbt
RUN python -m venv /opt/airflow/runtimes/dbt
COPY runtime/dbt.lock /tmp/dbt.lock
RUN /opt/airflow/runtimes/dbt/bin/pip install --no-cache-dir --require-hashes -r /tmp/dbt.lock \
 && /opt/airflow/runtimes/dbt/bin/pip check
RUN /opt/airflow/runtimes/dbt/bin/dbt --version
