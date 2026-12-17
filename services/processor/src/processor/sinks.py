"""Buffers rows in memory and writes them out on flush (docs/design.md C6.2).

Iceberg: one commit per table per flush (~60 s), so files are fewer and larger than one per batch.
Quarantine: bad records as one JSON-lines file per flush under s3://<lake>/quarantine/dt=YYYY-MM-DD/.
Live snapshot: live/trains.json, live/boards.json, live/health.json in the serving bucket (public prefix).
"""

from __future__ import annotations

import base64
import json
import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

import pyarrow as pa
from pyiceberg.table import Table

from processor.core import Quarantined

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client


class IcebergSink:
    def __init__(self, tables: dict[str, Table]) -> None:
        self.tables = tables
        self.buffers: dict[str, list[dict[str, Any]]] = {name: [] for name in tables}

    def add(self, table: str, rows: list[dict[str, Any]]) -> None:
        self.buffers[table].extend(rows)

    def pending(self) -> int:
        return sum(len(b) for b in self.buffers.values())

    def commit(self) -> dict[str, int]:
        """Append each table's buffered rows as one Iceberg commit. Returns rows written per table."""
        written = {}
        for name, rows in self.buffers.items():
            if not rows:
                continue
            table = self.tables[name]
            data = pa.Table.from_pylist(rows, schema=table.schema().as_arrow())
            table.append(data)
            written[name] = len(rows)
            self.buffers[name] = []
        return written


class QuarantineSink:
    def __init__(self, s3: S3Client, bucket: str) -> None:
        self.s3, self.bucket = s3, bucket
        self.buffer: list[dict[str, Any]] = []

    def add(self, items: list[Quarantined], now: datetime) -> None:
        for q in items:
            try:
                raw: Any = q.raw.decode()
            except UnicodeDecodeError:
                raw = {"base64": base64.b64encode(q.raw).decode()}
            self.buffer.append({"received_at": now.isoformat(), "reason": q.reason, "raw": raw})

    def flush(self, now: datetime) -> int:
        if not self.buffer:
            return 0
        key = f"quarantine/dt={now:%Y-%m-%d}/{now:%H%M%S}-{uuid.uuid4().hex[:8]}.jsonl"
        body = "\n".join(json.dumps(r) for r in self.buffer) + "\n"
        self.s3.put_object(Bucket=self.bucket, Key=key, Body=body.encode(), ContentType="application/x-ndjson")
        n = len(self.buffer)
        self.buffer = []
        return n


# The only public prefix this processor writes (Terraform's public_prefixes: live/ and stats/).
LIVE_PREFIX = "live/"
# Browsers and any CDN may reuse a file for this long; the files change every LIVE_SNAPSHOT_SECONDS.
LIVE_CACHE_CONTROL = "public, max-age=5"


class LiveSnapshotSink:
    """Writes the dashboard's live files: three small PutObjects per snapshot (docs/design.md C6.2)."""

    def __init__(self, s3: S3Client, bucket: str) -> None:
        self.s3, self.bucket = s3, bucket

    def write(self, docs: dict[str, dict[str, Any]]) -> None:
        for name, doc in docs.items():
            self.s3.put_object(
                Bucket=self.bucket,
                Key=f"{LIVE_PREFIX}{name}.json",
                Body=json.dumps(doc, separators=(",", ":")).encode(),
                ContentType="application/json",
                CacheControl=LIVE_CACHE_CONTROL,
            )
