"""Check portable declarations and synthetic evidence without importing consumer code."""

import json
from datetime import datetime
from functools import cache
from pathlib import Path

from jsonschema import Draft202012Validator

from .governance import load

ROOT = Path(__file__).resolve().parents[1]
PROFILE = Path("observability.yml")
EVIDENCE = Path("tests/integration/observability/events.json")
LIMIT = 256 * 1024
RULE = "OBS-01"


class ObservationError(ValueError):
    """Fixed validation messages suitable for sanitized reports."""


@cache
def schema(name):
    value = json.loads((ROOT / "contracts/v1" / f"{name}.schema.json").read_text())
    Draft202012Validator.check_schema(value)
    return Draft202012Validator(value)


def require_schema(value, name):
    error = next(schema(name).iter_errors(value), None)
    if error is not None:
        # Instance values and paths may be private or controlled by a consumer.
        raise ObservationError(f"{name}: invalid {error.validator} rule")


def document(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > LIMIT:
        raise ObservationError("Observability documents require a bounded regular file")
    return path.read_text(encoding="utf-8")


def published_products(root):
    products = set()
    directory = root / "data-products"
    if not directory.is_dir():
        return products
    for path in sorted(directory.iterdir()):
        if path.suffix not in {".yaml", ".yml"}:
            continue
        product = load(document(path))
        if not isinstance(product, dict):
            raise ObservationError("Invalid Data Product declaration")
        if product.get("status") in {"active", "published"}:
            identity = product.get("id")
            if not isinstance(identity, str) or not identity or identity in products:
                raise ObservationError(
                    "Published Data Product identities must be unique"
                )
            products.add(identity)
    return products


def assignments(operations, products):
    publishers = {
        (use["product_id"], use["dataset_id"], use["asset_id"])
        for use in operations.values()
        if use["kind"] == "product_publication"
    }
    deliveries = {
        (use["product_id"], use["dataset_id"], use["asset_id"])
        for use in operations.values()
        if use["kind"] == "asset_delivery"
    }
    if publishers != deliveries or not products <= {
        product for product, _, _ in publishers
    }:
        raise ObservationError(
            "Each published product and outlet needs publication and delivery evidence"
        )
    if len({asset for _, _, asset in publishers}) != len(publishers):
        raise ObservationError(
            "An Asset identity must have only one product and dataset owner"
        )


def unique_fields(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ObservationError("Duplicate observation fields")
    return value


def nonfinite(_):
    raise ObservationError("An observation must use finite values")


def timestamp(value):
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        raise ObservationError(
            "Observation timestamps must be valid UTC instants"
        ) from None


def event_scope(row):
    return tuple(
        row["context"][key] for key in ("environment", "project_id", "dataset_id")
    )


def validate_observations(rows, operations, project_id):
    if not isinstance(rows, list) or not rows or len(rows) > 512:
        raise ObservationError("Expected 1 to 512 synthetic observations")
    prior = {}
    seen_operations = set()
    committed = set()
    published = set()
    delivered = set()
    proved_publication = set()
    for row in rows:
        require_schema(row, "consumer-observation")
        context, event = row["context"], row["event"]
        operation = operations.get(row["operation"])
        if (
            not operation
            or context["project_id"] != project_id
            or any(
                context[key] != operation[key]
                for key in ("dag_id", "task_id", "dataset_id")
            )
            or event["kind"] != operation["kind"]
        ):
            raise ObservationError(
                "Observation identity differs from its declared operation"
            )
        for field in ("product_id", "asset_id"):
            if field in event and event[field] != operation.get(field):
                raise ObservationError(
                    "Publication or delivery identity differs from its declaration"
                )
        record_id = row["event_id"]
        if record_id in prior:
            raise ObservationError("Duplicate synthetic observation identity")
        at = timestamp(row["observed_at"])
        if timestamp(context["started_at"]) > at:
            raise ObservationError("Observation precedes its operation")
        scope = event_scope(row)
        if event["kind"] == "dataset_load" and event["state"] == "committed":
            key = (*scope[:2], event["operation_id"])
            if (
                key in committed
                or not timestamp(context["started_at"])
                <= timestamp(event["committed_at"])
                <= at
            ):
                raise ObservationError("Duplicate or mistimed committed write")
            committed.add(key)
            check_partitions(event.get("partitions", []))
            if "supersedes_id" in event:
                previous = prior.get(event["supersedes_id"])
                if (
                    not previous
                    or event_scope(previous) != scope
                    or previous["event"]["kind"] != "dataset_load"
                    or previous["event"]["state"] != "committed"
                ):
                    raise ObservationError(
                        "A correction must refer to an earlier committed write in the same scope"
                    )
        elif event["kind"] == "product_publication" and event["state"] == "published":
            quality = prior.get(event["validation_id"])
            if (
                not quality
                or event_scope(quality) != scope
                or quality["event"]["kind"] != "quality_result"
                or quality["event"]["state"] != "pass"
                or any(
                    quality["event"].get(key) != event[key]
                    for key in ("input_sha256", "transformation_sha256")
                )
                or not timestamp(event["committed_at"])
                <= timestamp(event["published_at"])
                <= at
                or timestamp(quality["observed_at"]) > timestamp(event["published_at"])
            ):
                raise ObservationError(
                    "Publication requires a commit and prior PASS for the same data and code"
                )
            key = (
                *scope,
                *(
                    event[k]
                    for k in (
                        "product_id",
                        "product_version",
                        "input_sha256",
                        "transformation_sha256",
                    )
                ),
            )
            if key in published:
                raise ObservationError("The same product revision was published twice")
            published.add(key)
            proved_publication.add(row["operation"])
        elif event["kind"] == "asset_delivery":
            publication = prior.get(event["publication_id"])
            if (
                not publication
                or event_scope(publication) != scope
                or publication["event"]["kind"] != "product_publication"
                or publication["event"]["state"] != "published"
                or any(
                    publication["event"][key] != event[key]
                    for key in ("product_id", "asset_id")
                )
                or timestamp(publication["event"]["published_at"]) > at
            ):
                raise ObservationError(
                    "Asset delivery requires a relevant committed publication"
                )
            key = (event["publication_id"], event["asset_id"])
            if event["state"] == "emitted":
                if key in delivered:
                    raise ObservationError(
                        "An Asset was emitted twice for one publication"
                    )
                delivered.add(key)
                proved_publication.add(row["operation"])
            elif event["state"] == "already_emitted" and key not in delivered:
                raise ObservationError(
                    "Reconciled Asset delivery has no observed event"
                )
        prior[record_id] = row
        seen_operations.add(row["operation"])
    if seen_operations != operations.keys():
        raise ObservationError("A declared operation has no synthetic evidence")
    expected = {
        key
        for key, use in operations.items()
        if use["kind"] in {"product_publication", "asset_delivery"}
    }
    if proved_publication != expected:
        raise ObservationError(
            "Synthetic evidence requires successful publication and Asset delivery"
        )


def check_partitions(partitions):
    identities = {partition["id"] for partition in partitions}
    if len(identities) != len(partitions):
        raise ObservationError("Duplicate partitions in one operation")
    for partition in partitions:
        if "window_from" in partition and timestamp(
            partition["window_from"]
        ) >= timestamp(partition["window_to"]):
            raise ObservationError("A partition window must end after it starts")


def check(root, manifest, *, required=None):
    if required is not None and (type(required) is not int or required != 1):
        raise ObservationError("Unsupported administrative observability version")
    products = published_products(root)
    profile = root / PROFILE
    evidence = root / EVIDENCE
    if not profile.exists() and not profile.is_symlink():
        if (
            products
            or required
            or manifest.get("observability_version")
            or evidence.exists()
        ):
            raise ObservationError("Missing versioned observability declaration")
        return "N/A", "Legacy bundle without an adopted observability profile"
    value = load(document(profile))
    require_schema(value, "consumer-observability")
    operations = value["operations"]
    if any(
        not entry["dag_id"].startswith(manifest["project_id"] + ".")
        for entry in operations.values()
    ):
        raise ObservationError(
            "Observability operations must belong to this project's DAGs"
        )
    assignments(operations, products)
    if operations:
        rows = json.loads(
            document(evidence),
            object_pairs_hook=unique_fields,
            parse_constant=nonfinite,
        )
        validate_observations(rows, operations, manifest["project_id"])
        return "PASS", "Observability v1 declaration and synthetic evidence"
    if evidence.exists():
        raise ObservationError("Synthetic observations require declared operations")
    return "N/A", "Observability v1 declaration without applicable operations"


def declared_dags(root):
    path = root / PROFILE
    if not path.is_file():
        return set()
    value = load(document(path))
    require_schema(value, "consumer-observability")
    return {entry["dag_id"] for entry in value["operations"].values()}
