"""Reject incompatible runtime changes while any native DagRun is active."""
from airflow_api import client

if __name__=='__main__':
    api=client()
    # Native wildcard DAG ID. Check both states explicitly, bounded response size.
    for state in ['queued','running']:
        response=api('/api/v2/dags/~/dagRuns?state='+state+'&limit=1')
        if response['total_entries']:
            raise SystemExit('Deployment refused: active DagRuns; pause/drain first')
    print('No active DagRuns (official public REST API)')
