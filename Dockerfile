ARG AIRFLOW_BASE=apache/airflow:3.4.1-python3.12@sha256:b988b8debfe3aa993395fb5d276547e50c0e4dd38f53ecac457cb38586b8e3e7
ARG PLATFORM_RUNTIME_IMAGE=runtime
FROM ${AIRFLOW_BASE} AS runtime
USER airflow
COPY runtime/airflow.lock /tmp/airflow.lock
RUN pip install --no-cache-dir --require-hashes -r /tmp/airflow.lock && pip check
RUN python -m venv /opt/airflow/runtimes/casa-inteligente
COPY runtime/dbt.lock /tmp/dbt.lock
RUN /opt/airflow/runtimes/casa-inteligente/bin/pip install --no-cache-dir --require-hashes -r /tmp/dbt.lock \
 && /opt/airflow/runtimes/casa-inteligente/bin/pip check
RUN python -m venv /opt/airflow/runtimes/casa-inteligente-dlt
COPY --from=project_dependencies requirements.lock /tmp/dlt.lock
RUN /opt/airflow/runtimes/casa-inteligente-dlt/bin/pip install --no-cache-dir --require-hashes -r /tmp/dlt.lock \
 && /opt/airflow/runtimes/casa-inteligente-dlt/bin/pip check
FROM ${PLATFORM_RUNTIME_IMAGE} AS platform
USER root
RUN if ! getent passwd 1000 >/dev/null; then \
      useradd --uid 1000 --gid 0 --home-dir /home/airflow --no-create-home --shell /bin/bash airflow_runtime; \
    fi
USER 1000:0
RUN mkdir -p /opt/airflow/runtime-locks \
 && cp /tmp/airflow.lock /tmp/dbt.lock /tmp/dlt.lock /opt/airflow/runtime-locks/
COPY --chown=1000:0 scripts /opt/airflow/management
COPY --chown=1000:0 projects /opt/airflow/projects
COPY --chown=1000:0 policies /opt/airflow/policies
COPY --chown=1000:0 infrastructure/airflow /opt/airflow/config
COPY --from=manager_configuration --chown=1000:0 project-index.json /opt/airflow/config/approved.json
COPY --chown=1000:0 runtime/constraints-3.12.txt /opt/airflow/runtime/constraints-3.12.txt
COPY --chown=1000:0 validation /opt/airflow/validation
COPY --chown=1000:0 contracts /opt/airflow/contracts
COPY --chown=1000:0 templates/project /opt/airflow/templates/project
ENV PYTHONPATH=/opt/airflow/config:/opt/airflow
