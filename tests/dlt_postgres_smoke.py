"""Synthetic PostgreSQL test: incremental merge, failed extraction and remote recovery.

Run only against the fresh isolated test container, never a business database.
"""
import argparse
import os
import tempfile
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument('--dsn-file', type=Path, required=True)
args = parser.parse_args()
os.environ['DESTINATION__POSTGRES__CREDENTIALS'] = args.dsn_file.read_text().strip()
os.environ['RUNTIME__DLTHUB_TELEMETRY'] = 'false'
os.environ['DLT_USE_JSON'] = 'simplejson'

import dlt
import psycopg2
from dlt.pipeline.exceptions import PipelineStepFailed


def sample(rows, fail=False):
    @dlt.resource(name='records', primary_key='id', write_disposition='merge')
    def records(cursor=dlt.sources.incremental('seq', initial_value=0)):  # noqa: B008 - official dlt configuration injection
        yield from rows
        if fail:
            raise RuntimeError('Synthetic interrupted extraction')
    return records()


def count():
    with psycopg2.connect(os.environ['DESTINATION__POSTGRES__CREDENTIALS']) as conn, conn.cursor() as cur:
        cur.execute('SELECT count(*), max(seq) FROM infra_raw.records')
        return cur.fetchone()


with tempfile.TemporaryDirectory(prefix='dlt-isolated-') as state:
    p = dlt.pipeline(pipeline_name='infra_incremental_validation', destination='postgres',
                     dataset_name='infra_raw', pipelines_dir=state)
    rows = [{'id': i, 'seq': i} for i in range(1, 4)]
    p.run(sample(rows[:2]))
    assert count() == (2, 2)
    p.run(sample(rows[:2]))
    assert count() == (2, 2), 'Retry duplicated rows'
    p.run(sample(rows))
    assert count() == (3, 3)
    try:
        p.run(sample([{'id': 4, 'seq': 4}], fail=True))
    except PipelineStepFailed:
        pass
    else:
        raise AssertionError('Expected extraction failure')
    assert count() == (3, 3), 'Failed extraction reached destination'
    p.run(sample([{'id': 4, 'seq': 4}]))
    assert count() == (4, 4)
    # A fresh local directory must recover checkpoints using dlt's official state sync.
    with tempfile.TemporaryDirectory(prefix='dlt-recovered-') as recovered:
        q = dlt.pipeline(pipeline_name=p.pipeline_name, destination='postgres',
                         dataset_name='infra_raw', pipelines_dir=recovered)
        q.run(sample([{'id': i, 'seq': i} for i in range(1, 6)]))
        assert count() == (5, 5), 'Destination checkpoint recovery duplicated rows'
print('PASS: PostgreSQL incremental merge, retry idempotency, failure recovery and destination state restore')
