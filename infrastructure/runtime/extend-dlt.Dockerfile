ARG REVIEWED_BASE
FROM ${REVIEWED_BASE}

USER root
COPY --from=project_dependencies requirements.lock /tmp/dlt.lock
RUN --mount=type=bind,from=reviewed_wheels,target=/tmp/wheels \
    /opt/airflow/runtimes/dlt/bin/python -m pip install \
      --no-index --no-cache-dir --only-binary=:all: --require-hashes \
      --find-links=/tmp/wheels -r /tmp/dlt.lock \
    && /opt/airflow/runtimes/dlt/bin/python -m pip --no-cache-dir check \
    && install -D -m 0644 /tmp/dlt.lock /opt/airflow/runtime-locks/dlt.lock

USER 1000:0
