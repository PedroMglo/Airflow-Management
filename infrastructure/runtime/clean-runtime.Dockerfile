# Packaging-only candidate. Reuse the audited venvs and their entrypoints;
# no project code, credentials, dependency upgrades or network installation.
ARG APPROVED_BASE
FROM ${APPROVED_BASE}
USER root
COPY infrastructure/runtime/alias_existing_runtimes.py /tmp/alias_existing_runtimes.py
RUN python /tmp/alias_existing_runtimes.py
COPY infrastructure/runtime/dlt-simplejson.lock /tmp/dlt.lock
COPY --from=patched_dlt dlt-1.33.0+platform.simplejson.1-py3-none-any.whl /tmp/wheels/
COPY --from=patched_dlt provenance.json /opt/airflow/runtime-locks/dlt-packaging.json
# These operations affect only this new image, never the existing runtime/image.
RUN /opt/airflow/runtimes/dlt/bin/pip uninstall -y orjson \
 && /opt/airflow/runtimes/dlt/bin/pip install --no-index --no-cache-dir --no-deps --require-hashes --find-links /tmp/wheels -r /tmp/dlt.lock \
 && /opt/airflow/runtimes/dlt/bin/pip check \
 && /opt/airflow/runtimes/dbt/bin/pip check
ENV DLT_USE_JSON=simplejson
USER 1000:0
RUN python -m pip check \
 && /opt/airflow/runtimes/dlt/bin/python -c "import dlt,importlib.util; from dlt.common import json; assert importlib.util.find_spec('orjson') is None; assert json.loads(json.dumps({'probe':True})) == {'probe':True}; print('OFFICIAL_SIMPLEJSON_BACKEND_PASS')"
