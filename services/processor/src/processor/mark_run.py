"""Record how a nightly job went, as its own row in DynamoDB pipeline_status (docs/design.md C6.6, C7).

The processor reads the row into live/health.json (last_nightly_build), so the dashboard can say "the model
and scores were last rebuilt at ...". Airflow's nightly_build DAG calls this as its last step, once for
success and once (instead) for failure.

Usage:  python -m processor.mark_run nightly_build --state ok --service-date 2026-12-11 --model-version ...
"""

from __future__ import annotations

import argparse
import re
import sys
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import boto3
from pydantic import ValidationError

from processor.config import MarkRunSettings

if TYPE_CHECKING:
    from mypy_boto3_dynamodb import DynamoDBClient

# The jobs that may write a row; never a running service's own component (ingest, processor).
JOBS = ("nightly_build", "gtfs_static_refresh")


def row(job: str, state: str, service_date: str, model_version: str | None, now: datetime) -> dict[str, dict[str, str]]:
    item = {
        "component": job,
        "state": state,
        "service_date": service_date,
        "finished_at": now.astimezone(UTC).isoformat().replace("+00:00", "Z"),
    }
    if model_version:
        item["model_version"] = model_version
    return {k: {"S": v} for k, v in item.items()}


def client(region: str) -> DynamoDBClient:
    # The region is passed explicitly, like the other programs: boto3 itself only reads AWS_DEFAULT_REGION.
    return boto3.session.Session(region_name=region).client("dynamodb")


def mark(client: DynamoDBClient, table: str, item: dict[str, dict[str, str]]) -> bool:
    """Write the row unless it already holds a later service day (a backfill of an old day must not make
    health.json say the last nightly build was that old day). True if written."""
    try:
        client.put_item(
            TableName=table,
            Item=item,
            ConditionExpression="attribute_not_exists(component) OR service_date <= :sd",
            ExpressionAttributeValues={":sd": item["service_date"]},
        )
    except client.exceptions.ConditionalCheckFailedException:
        return False
    return True


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Record a nightly job's outcome in pipeline_status")
    ap.add_argument("job", choices=JOBS)
    ap.add_argument("--state", choices=("ok", "failed"), required=True)
    ap.add_argument("--service-date", required=True)
    ap.add_argument("--model-version")
    a = ap.parse_args(argv)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", a.service_date):
        print(f"[mark-run] --service-date must look like 2026-12-11, got {a.service_date!r}", file=sys.stderr)
        return 2
    try:
        cfg = MarkRunSettings()  # read from the environment
    except ValidationError as e:
        print(f"[mark-run] bad config: {e}", file=sys.stderr)
        return 2
    print(cfg.banner(), flush=True)
    item = row(a.job, a.state, a.service_date, a.model_version, datetime.now(UTC))
    if mark(client(cfg.aws_region), cfg.status_table_name, item):
        print(f"[mark-run] {a.job}: {a.state} for {a.service_date}", flush=True)
    else:
        print(f"[mark-run] {a.job}: kept the row for a later day ({a.service_date} is a backfill)", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
