"""Iceberg maintenance (iceberg_maintenance DAG, docs/design.md C6.6): keep every lake table quick to read and small.

The processor appends to each raw table about once a minute, so a day leaves ~1,400 small files and as many
snapshots (versions). Each morning, for every table in the raw, ref, staging, marts and model schemas:
    1. compact: rewrite the small files into a few large ones (the same rows; dbt and Athena read faster,
       and on AWS each file read costs a request)
    2. expire:  forget snapshots older than ICEBERG_SNAPSHOT_RETENTION_DAYS and delete the files only they used

Both go through QueryEngine (Trino in dev, Athena on AWS). The processor keeps committing meanwhile: when one
of its commits lands first, the engine refuses ours with a commit conflict, and we simply run it again (the
processor does the same on its side and keeps its rows until a commit succeeds, so nothing is lost either way).
One table failing doesn't stop the rest; the run then exits 1, so Airflow retries it.

Usage:  python -m processor.maintain [--only raw.train_positions] [--dry-run]
"""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial

from pydantic import ValidationError
from pyiceberg.catalog import Catalog
from pyiceberg.exceptions import NoSuchNamespaceError

from processor.catalog import make_catalog
from processor.config import MaintainSettings
from processor.query_engine import QueryEngine, QueryFailed, make_engine

ATTEMPTS = 4
BACKOFF_SECONDS = 15  # the processor commits every ~60 s, so a short wait usually finds a gap


@dataclass
class Shape:
    files: int
    snapshots: int

    def __str__(self) -> str:
        return f"{self.files} files, {self.snapshots} snapshots"


def shape(catalog: Catalog, name: str) -> Shape:
    t = catalog.load_table(name)
    snap = t.current_snapshot()
    files = int(snap.summary.additional_properties.get("total-data-files", 0)) if snap and snap.summary else 0
    return Shape(files, len(t.metadata.snapshots))


def tables(catalog: Catalog, namespaces: list[str]) -> list[str]:
    """Every Iceberg table in these schemas. Views aren't tables, and dbt's own working tables (__dbt_tmp,
    __dbt_backup: they exist only during a build) are skipped."""
    out = []
    for ns in namespaces:
        try:
            found = catalog.list_tables(ns)
        except NoSuchNamespaceError:
            continue  # e.g. a fresh lake where dbt hasn't made this schema yet
        out += [f"{ns}.{name}" for _, name in sorted(found) if "__dbt_" not in name]
    return out


def with_retries(step: Callable[[], None], sleep: Callable[[float], None] = time.sleep) -> int:
    """Run one maintenance statement, again after a commit conflict. Returns the attempts it took."""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            step()
            return attempt
        except QueryFailed as e:
            if not e.is_conflict or attempt == ATTEMPTS:
                raise
            sleep(BACKOFF_SECONDS * attempt)
    raise AssertionError("unreachable")


def maintain(
    engine: QueryEngine,
    catalog: Catalog,
    names: list[str],
    retention_days: int,
    sleep: Callable[[float], None] = time.sleep,
) -> list[str]:
    """Compact and expire each table. Returns the ones that failed."""
    failed = []
    for name in names:
        ns, table = name.split(".", 1)
        started = time.monotonic()
        try:
            before = shape(catalog, name)
            tries = with_retries(partial(engine.compact, ns, table), sleep)
            tries += with_retries(partial(engine.expire, ns, table, retention_days), sleep) - 1
            after = shape(catalog, name)
        except Exception as e:  # one bad table must not stop the rest
            print(f"[maintain] {name}: FAILED {type(e).__name__}: {e}", file=sys.stderr, flush=True)
            failed.append(name)
            continue
        retried = f", {tries - 1} retried after a commit conflict" if tries > 1 else ""
        took = time.monotonic() - started
        print(f"[maintain] {name}: {before} -> {after} ({took:.0f}s{retried})", flush=True)
    return failed


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Compact the lake's Iceberg tables and expire old snapshots")
    ap.add_argument("--only", action="append", default=[], help="schema.table to maintain (repeatable); default all")
    ap.add_argument("--dry-run", action="store_true", help="list the tables and their size, change nothing")
    args = ap.parse_args(argv)
    try:
        cfg = MaintainSettings()  # read from the environment
    except ValidationError as e:
        print(f"[maintain] invalid config:\n{e}", file=sys.stderr)
        return 2
    print(cfg.banner(), flush=True)

    catalog = make_catalog(cfg)
    names = tables(catalog, cfg.namespaces())
    if args.only:
        unknown = set(args.only) - set(names)
        if unknown:
            print(f"[maintain] no such table: {', '.join(sorted(unknown))}", file=sys.stderr)
            return 2
        names = [n for n in names if n in args.only]
    if args.dry_run:
        for n in names:
            print(f"[maintain] would maintain {n}: {shape(catalog, n)}")
        return 0

    failed = maintain(make_engine(cfg), catalog, names, cfg.iceberg_snapshot_retention_days)
    print(f"[maintain] {len(names) - len(failed)}/{len(names)} tables done" + (f"; failed: {failed}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
