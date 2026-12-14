ARG AIRFLOW_BASE=apache/airflow:3.4.1-python3.12@sha256:b988b8debfe3aa993395fb5d276547e50c0e4dd38f53ecac457cb38586b8e3e7
ARG PLATFORM_RUNTIME_IMAGE=runtime
FROM ${AIRFLOW_BASE} AS runtime
USER airflow
COPY runtime/airflow.lock /tmp/airflow.lock
RUN pip install --no-cache-dir --require-hashes -r /tmp/airflow.lock && pip check
RUN python -m venv /opt/airflow/runtimes/dbt
COPY runtime/dbt.lock /tmp/dbt.lock
RUN /opt/airflow/runtimes/dbt/bin/pip install --no-cache-dir --require-hashes -r /tmp/dbt.lock \
 && /opt/airflow/runtimes/dbt/bin/pip check
RUN python -m venv /opt/airflow/runtimes/dlt
COPY --from=project_dependencies requirements.lock /tmp/dlt.lock
RUN /opt/airflow/runtimes/dlt/bin/pip install --no-cache-dir --require-hashes -r /tmp/dlt.lock \
 && /opt/airflow/runtimes/dlt/bin/pip check
FROM ${PLATFORM_RUNTIME_IMAGE} AS platform
USER root
RUN if ! getent passwd 1000 >/dev/null; then \
      useradd --uid 1000 --gid 0 --home-dir /home/airflow --no-create-home --shell /bin/bash airflow_runtime; \
    fi
# Audited dependency bases may already contain root-owned provenance here.
RUN mkdir -p /opt/airflow/runtime-locks \
 && test -f /tmp/airflow.lock \
 && for tool in airflow dbt dlt; do \
      if test -f /tmp/$tool.lock; then \
        cp /tmp/$tool.lock /opt/airflow/runtime-locks/$tool.lock \
        && chown 1000:0 /opt/airflow/runtime-locks/$tool.lock || exit 1; \
      fi; \
    done \
 && chown 1000:0 /opt/airflow/runtime-locks
USER 1000:0
COPY --chown=1000:0 scripts /opt/airflow/management
COPY --chown=1000:0 projects /opt/airflow/projects
COPY --chown=1000:0 policies /opt/airflow/policies
COPY --chown=1000:0 infrastructure/airflow /opt/airflow/config
COPY --from=manager_configuration --chown=1000:0 project-index.json /opt/airflow/config/approved.json
COPY --chown=1000:0 validation /opt/airflow/validation
COPY --chown=1000:0 contracts /opt/airflow/contracts
COPY --chown=1000:0 templates/project /opt/airflow/templates/project
COPY --chown=1000:0 runtime /opt/airflow/runtime
ENV PYTHONPATH=/opt/airflow/config:/opt/airflow
