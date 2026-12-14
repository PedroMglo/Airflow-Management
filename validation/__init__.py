"""Platform compliance checks; not an execution framework or sandbox."""

__version__ = "1.1.1"
SHARED_SKILLS = ()

# Optional consumer-only assets. Never part of the deployment compliance minimum.
CONSUMER_SHARED_SKILLS = ("airflow-pipelines", "change-verification", "lineage", "dlt-ingestion", "dbt-modeling")
CONSUMER_HARNESS_FILES = (
    ".codex/airflow-manager-harness.json",
    ".codex/hooks.json.example",
    ".codex/agents/compliance-reviewer.toml",
    ".codex/agents/pipeline-engineer.toml",
    ".codex/agents/ingestion-engineer.toml",
    ".codex/agents/transformation-engineer.toml",
    ".agents/skills/consumer-compliance/SKILL.md",
    ".agents/skills/deployment-readiness/SKILL.md",
    ".agents/skills/resource-requests/SKILL.md",
)
