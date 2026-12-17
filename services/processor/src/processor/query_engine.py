"""QueryEngine: run SQL on the lake's query engine, Trino in dev or Athena on AWS (docs/design.md C6.6).

This is one of the two places where the environment picks the code (docs/design.md C2): QUERY_ENGINE=trino|athena,
read once by make_engine(). Everything above it (processor.maintain) asks for "compact this table" or
"expire its old snapshots" and never knows which engine answered.

Trino needs no client library: its HTTP API is "POST the SQL, then follow nextUri until there is none".
Athena uses boto3 (already here): start the query, then poll until it finishes.

Never called from a page load: the dashboard reads static JSON only (docs/design.md C6.3).
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from mypy_boto3_athena import AthenaClient

    from processor.config import QueryEngineSettings

# Table and schema names are pasted into SQL, so only plain identifiers are accepted (no quoting games).
IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]*$")

# How each engine reports that another writer committed first (the processor appends every minute): Trino's
# error name, and Athena's reason text, which carries the same name or Iceberg's own exception. Kept narrow on
# purpose: a lasting failure (no permission to write metadata) must fail at once, not be retried.
CONFLICT_MARKERS = ("ICEBERG_COMMIT_ERROR", "CommitFailedException")

# Trino's client protocol: on these statuses, from the POST or any nextUri, send the same request again shortly.
BUSY_STATUSES = (502, 503, 504)
BUSY_RETRIES = 5


class QueryFailed(Exception):
    """The engine ran the query and refused it, or couldn't be reached."""

    @property
    def is_conflict(self) -> bool:
        """Another commit landed first: running it again is the fix."""
        return any(m in str(self) for m in CONFLICT_MARKERS)


class QueryEngine(Protocol):
    name: str

    def execute(self, sql: str) -> list[list[Any]]: ...

    def compact(self, namespace: str, table: str) -> None:
        """Rewrite the table's small files into fewer large ones (same rows, faster reads)."""

    def expire(self, namespace: str, table: str, retention_days: int) -> None:
        """Forget snapshots older than retention_days and delete files nothing refers to any more."""


def checked(namespace: str, table: str) -> str:
    for part in (namespace, table):
        if not IDENTIFIER.match(part):
            raise ValueError(f"not a plain table name: {namespace}.{table}")
    return f"{namespace}.{table}"


Opener = Callable[..., Any]


class TrinoEngine:
    name = "trino"

    def __init__(
        self,
        host: str,
        port: int,
        catalog: str,
        user: str = "second-opinion",
        opener: Opener | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.base = f"http://{host}:{port}"
        self.catalog, self.user = catalog, user
        self.open = opener or urllib.request.urlopen
        self.sleep = sleep

    def _get(self, req: urllib.request.Request | str) -> dict[str, Any]:
        for attempt in range(1, BUSY_RETRIES + 1):
            try:
                with self.open(req, timeout=120) as resp:
                    doc: dict[str, Any] = json.load(resp)
                    return doc
            except urllib.error.HTTPError as e:
                if e.code in BUSY_STATUSES and attempt < BUSY_RETRIES:
                    self.sleep(0.5 * attempt)  # the coordinator is busy or restarting: same request again
                    continue
                raise QueryFailed(f"Trino HTTP {e.code}: {e.read()[:500].decode(errors='replace')}") from e
            except OSError as e:  # refused or timed out
                raise QueryFailed(f"Trino at {self.base} unreachable: {e}") from e
        raise AssertionError("unreachable")

    def execute(self, sql: str) -> list[list[Any]]:
        req = urllib.request.Request(
            f"{self.base}/v1/statement",
            data=sql.encode(),
            headers={"X-Trino-User": self.user, "X-Trino-Catalog": self.catalog},
            method="POST",
        )
        doc = self._get(req)
        rows: list[list[Any]] = []
        while True:
            if "error" in doc:
                err = doc["error"]
                raise QueryFailed(f"{err.get('errorName', 'ERROR')}: {err.get('message', '')}")
            rows += doc.get("data", [])
            if not doc.get("nextUri"):
                return rows
            doc = self._get(doc["nextUri"])  # Trino holds this open until there is news

    def _table(self, namespace: str, table: str) -> str:
        return f"{self.catalog}.{checked(namespace, table)}"

    def compact(self, namespace: str, table: str) -> None:
        # Only files under the threshold (100MB by default) are rewritten, so a compacted day costs nothing again.
        self.execute(f"ALTER TABLE {self._table(namespace, table)} EXECUTE optimize")

    def expire(self, namespace: str, table: str, retention_days: int) -> None:
        t = self._table(namespace, table)
        self.execute(f"ALTER TABLE {t} EXECUTE expire_snapshots(retention_threshold => '{retention_days}d')")
        # Files left by failed writes (a crash between upload and commit) that no snapshot refers to.
        self.execute(f"ALTER TABLE {t} EXECUTE remove_orphan_files(retention_threshold => '{retention_days}d')")


class AthenaEngine:
    name = "athena"

    def __init__(
        self,
        client: AthenaClient,
        workgroup: str,
        results_s3: str | None,
        poll_seconds: float = 2.0,
        timeout_seconds: float = 1800,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.client, self.workgroup, self.results_s3 = client, workgroup, results_s3
        self.poll_seconds, self.timeout_seconds = poll_seconds, timeout_seconds
        self.sleep, self.clock = sleep, clock

    def execute(self, sql: str) -> list[list[Any]]:
        kwargs: dict[str, Any] = {"QueryString": sql, "WorkGroup": self.workgroup}
        if self.results_s3:
            kwargs["ResultConfiguration"] = {"OutputLocation": self.results_s3}
        try:
            qid = self.client.start_query_execution(**kwargs)["QueryExecutionId"]
            deadline = self.clock() + self.timeout_seconds
            while True:
                status = self.client.get_query_execution(QueryExecutionId=qid)["QueryExecution"]["Status"]
                state = status["State"]
                if state == "SUCCEEDED":
                    return []  # maintenance statements return no rows
                if state in ("FAILED", "CANCELLED"):
                    raise QueryFailed(f"{state}: {status.get('StateChangeReason', '')}")
                if self.clock() >= deadline:
                    self.client.stop_query_execution(QueryExecutionId=qid)  # don't leave it running (and billing)
                    raise QueryFailed(f"timed out after {self.timeout_seconds:.0f}s: {sql}")
                self.sleep(self.poll_seconds)
        except QueryFailed:
            raise
        except Exception as e:  # botocore: throttled, no permission, workgroup missing
            raise QueryFailed(f"Athena: {type(e).__name__}: {e}") from e

    def compact(self, namespace: str, table: str) -> None:
        self.execute(f"OPTIMIZE {checked(namespace, table)} REWRITE DATA USING BIN_PACK")

    def expire(self, namespace: str, table: str, retention_days: int) -> None:
        t = checked(namespace, table)
        # VACUUM's age limit is a table property (default 5 days): set it so both engines keep the same history.
        seconds = retention_days * 86400
        self.execute(f"ALTER TABLE {t} SET TBLPROPERTIES ('vacuum_max_snapshot_age_seconds'='{seconds}')")
        self.execute(f"VACUUM {t}")  # expires snapshots and removes orphan files


def make_engine(cfg: QueryEngineSettings) -> QueryEngine:
    """The one QUERY_ENGINE switch."""
    if cfg.query_engine == "trino":
        if not (cfg.trino_host and cfg.trino_port and cfg.trino_catalog):
            raise ValueError("QUERY_ENGINE=trino needs TRINO_HOST, TRINO_PORT, TRINO_CATALOG")
        return TrinoEngine(cfg.trino_host, cfg.trino_port, cfg.trino_catalog)
    import boto3

    if not cfg.athena_workgroup:
        raise ValueError("QUERY_ENGINE=athena needs ATHENA_WORKGROUP")
    client = boto3.session.Session(region_name=cfg.aws_region).client("athena")
    return AthenaEngine(client, cfg.athena_workgroup, cfg.athena_results_s3 or None)
