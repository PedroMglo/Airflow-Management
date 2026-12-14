# Remove unused optional SDKs/tools in a new image. Existing images are retained.
# Parent contains the byte-verified official dlt library with simplejson packaging.
ARG APPROVED_BASE
FROM ${APPROVED_BASE}
USER root
RUN PYTHONPATH=/home/airflow/.local/lib/python3.12/site-packages python -m pip uninstall -y apache-airflow-providers-google google-cloud-aiplatform ray uv
RUN apt-get remove -y --no-auto-remove docker-ce-cli
USER 1000:0
RUN python -m pip check \
 && /opt/airflow/runtimes/dbt/bin/pip check \
 && /opt/airflow/runtimes/dlt/bin/pip check
