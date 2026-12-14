"""Native Actions metrics for equal, completed UTC observation windows."""

from datetime import UTC, datetime, timedelta
from statistics import median
from urllib.parse import quote

from resource_requests import authority, gh


def windows(before, after, minutes, now=None):
    if not 5 <= minutes <= 60:
        raise ValueError("Comparison window must be 5 to 60 minutes")
    try:
        starts = [datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
                  for s in (before, after)]
    except ValueError:
        raise ValueError("Use UTC YYYY-MM-DDTHH:MM:SSZ") from None
    periods = [(start, start + timedelta(minutes=minutes)) for start in starts]
    if periods[0][1] > periods[1][0] or periods[1][1] > (now or datetime.now(UTC)):
        raise ValueError("Use ordered, non-overlapping, completed windows")
    return periods


def utc(value):
    return value.isoformat().replace("+00:00", "Z")


def inventory(repo, start, end, api=gh):
    # GitHub's created range includes both boundaries; normalize to [start,end).
    interval = quote(utc(start) + ".." + utc(end), safe="")
    total = None
    items = {}
    for page in range(1, 11):
        data = api("GET", f"repos/{repo}/actions/runs?created={interval}&per_page=100&page={page}")
        count = data["total_count"]
        if not isinstance(count, int) or count < 0 or count >= 1000:
            raise ValueError("Actions inventory exceeds safe window; shorten duration")
        if total is None:
            total = count
        elif total != count:
            raise RuntimeError("Actions inventory changed during pagination")
        rows = data["workflow_runs"]
        if not isinstance(rows, list) or len(rows) > 100:
            raise ValueError("Invalid Actions page")
        for run in rows:
            if run["id"] in items:
                raise RuntimeError("Duplicate Actions run across pages")
            items[run["id"]] = run
        if len(items) >= total:
            if len(items) != total:
                raise RuntimeError("Actions inventory count mismatch")
            break
        if len(rows) < 100:
            raise RuntimeError("Incomplete Actions inventory")
    if len(items) != total:
        raise RuntimeError("Incomplete Actions inventory")
    selected = []
    for run in items.values():
        created = datetime.fromisoformat(run["created_at"])
        if not start <= created <= end:
            raise RuntimeError("Actions returned a run outside requested range")
        if created < end:
            selected.append(run)
    return selected


EVENTS = {"push", "pull_request", "pull_request_target", "workflow_run",
          "workflow_dispatch", "repository_dispatch", "issue_comment",
          "issues", "schedule", "dynamic"}
CONCLUSIONS = {"success", "failure", "cancelled", "skipped", "startup_failure",
               "action_required", "timed_out", "neutral", "stale"}


def summarize(runs):
    groups = {}
    for run in runs:
        key = int(run["workflow_id"])
        row = groups.setdefault(key, {"runs": 0, "events": {}, "conclusions": {}, "queue": [], "wall": []})
        row["runs"] += 1
        event = run.get("event")
        event = event if event in EVENTS else "other"
        row["events"][event] = row["events"].get(event, 0) + 1
        conclusion = run.get("conclusion")
        if run.get("status") != "completed":
            conclusion = "pending"
        elif conclusion not in CONCLUSIONS:
            conclusion = "other"
        row["conclusions"][conclusion] = row["conclusions"].get(conclusion, 0) + 1
        if run.get("status") == "completed" and run.get("run_started_at") and run.get("updated_at"):
            created, started, updated = (datetime.fromisoformat(run[k])
                                         for k in ("created_at", "run_started_at", "updated_at"))
            if created <= started <= updated:
                row["queue"].append((started - created).total_seconds())
                row["wall"].append((updated - started).total_seconds())
    for row in groups.values():
        row["timed"] = len(row["wall"])
        row["queue_median_seconds"] = median(row.pop("queue")) if row["timed"] else None
        row["wall_median_seconds"] = median(row.pop("wall")) if row["timed"] else None
    return groups


def compare(summary, before, after, minutes, *, api=gh, now=None):
    repo = authority()["repository"]
    periods = windows(before, after, minutes, now)
    data = [summarize(inventory(repo, start, end, api)) for start, end in periods]
    lines = ["## Actions · comparação de janelas UTC de igual duração", "",
             f"A: {utc(periods[0][0])} — {utc(periods[0][1])}; B: {utc(periods[1][0])} — {utc(periods[1][1])}",
             "", "| Workflow ID | Runs A / B | Sucesso A / B | Skipped A / B | Cancelled A / B | Failure + startup A / B | Pendentes A / B | Outros A / B | Amostra temporal A / B | Fila mediana s A / B | Duração mediana s A / B |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for key in sorted(set(data[0]) | set(data[1])):
        left, right = (v.get(key, {}) for v in data)
        def pair(fn, rows=(left, right)):
            return " / ".join(str(fn(v)) for v in rows)
        def count(row, name):
            return row.get("conclusions", {}).get(name, 0)
        def timing(row, name):
            value = row.get(name)
            return "—" if value is None else str(value)
        values = [str(key), pair(lambda v: v.get("runs", 0)),
                  pair(lambda v: count(v, "success")), pair(lambda v: count(v, "skipped")),
                  pair(lambda v: count(v, "cancelled")),
                  pair(lambda v: count(v, "failure") + count(v, "startup_failure")),
                  pair(lambda v: count(v, "pending")),
                  pair(lambda v: sum(count(v, k) for k in ("other", "action_required", "timed_out", "neutral", "stale"))),
                  pair(lambda v: v.get("timed", 0)), pair(lambda v: timing(v, "queue_median_seconds")),
                  pair(lambda v: timing(v, "wall_median_seconds"))]
        lines.append("| " + " | ".join(values) + " |")
    lines.extend(["", "| Evento | Runs A | Runs B |", "|---|---:|---:|"])
    event_names = sorted({e for window in data for row in window.values() for e in row["events"]})
    for event in event_names:
        values = [sum(row["events"].get(event, 0) for row in window.values()) for window in data]
        lines.append(f"| {event} | {values[0]} | {values[1]} |")
    lines.extend(["", "Inventário completo nas janelas pedidas. Estados observados na consulta, não no fim histórico da janela.",
                  "As janelas podem ter cargas e tipos de eventos diferentes; não atribuir causalidade nem extrapolar custos.",
                  "Duração é run_started_at → updated_at, não minutos faturados, CPU ou RAM."])
    with summary.open("a") as out:
        out.write("\n".join(lines) + "\n")
    return data
