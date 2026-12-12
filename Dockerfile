ARG AIRFLOW_BASE=apache/airflow:3.4.1-python3.12@sha256:b988b8debfe3aa993395fb5d276547e50c0e4dd38f53ecac457cb38586b8e3e7
FROM ${AIRFLOW_BASE}
USER airflow
COPY runtime/airflow.lock /tmp/airflow.lock
RUN pip install --no-cache-dir --require-hashes -r /tmp/airflow.lock && pip check
RUN python -m venv /opt/airflow/runtimes/casa-inteligente
COPY runtime/dbt.lock /tmp/dbt.lock
RUN /opt/airflow/runtimes/casa-inteligente/bin/pip install --no-cache-dir --require-hashes -r /tmp/dbt.lock \
 && /opt/airflow/runtimes/casa-inteligente/bin/pip check
RUN python -m venv /opt/airflow/runtimes/casa-inteligente-dlt
COPY runtime/dlt.lock /tmp/dlt.lock
RUN /opt/airflow/runtimes/casa-inteligente-dlt/bin/pip install --no-cache-dir --require-hashes -r /tmp/dlt.lock \
 && /opt/airflow/runtimes/casa-inteligente-dlt/bin/pip check
COPY --chown=airflow:root scripts /opt/airflow/management
COPY --chown=airflow:root catalog /opt/airflow/catalog
