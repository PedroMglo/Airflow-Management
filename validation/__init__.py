"""Platform compliance checks; not an execution framework or sandbox."""

__version__ = "1.1.0"

# Only material suitable for unprivileged consumer repositories.
SHARED_SKILLS = (
    "airflow-pipelines",
    "change-verification",
    "dbt-modeling",
    "dlt-ingestion",
    "lineage",
)
