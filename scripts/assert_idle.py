"""Prevent deployment from interrupting queued or running DagRuns."""
from airflow.models.dagrun import DagRun
from airflow.utils.session import create_session
from airflow.utils.state import DagRunState
from sqlalchemy import select, func

with create_session() as session:
    count = session.scalar(select(func.count()).select_from(DagRun).where(
        DagRun.state.in_([DagRunState.QUEUED, DagRunState.RUNNING])))
    if count:
        raise SystemExit(f'Deployment refused: {count} active DagRuns; pause/drain first')
print('No active DagRuns')
