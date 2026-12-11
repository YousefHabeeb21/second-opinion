from typing import Any

import pytest
from pyiceberg.exceptions import NoSuchNamespaceError

from processor.maintain import ATTEMPTS, maintain, tables, with_retries
from processor.query_engine import QueryFailed


class FakeCatalog:
    def __init__(self, found: dict[str, list[str]]) -> None:
        self.found = found

    def list_tables(self, ns: str) -> list[tuple[str, str]]:
        if ns not in self.found:
            raise NoSuchNamespaceError(ns)
        return [(ns, t) for t in self.found[ns]]

    def load_table(self, name: str) -> Any:
        class Snap:
            summary = type("S", (), {"additional_properties": {"total-data-files": "3"}})()

        meta = type("Meta", (), {"snapshots": (1, 2)})()
        return type("T", (), {"current_snapshot": lambda self: Snap(), "metadata": meta})()


def test_every_table_in_every_schema_but_dbt_leftovers() -> None:
    cat = FakeCatalog(
        {
            "raw": ["train_positions", "cta_predictions"],
            "marts": ["stats_daily__dbt_tmp", "dim_stops", "dim_lines__dbt_backup"],
        }
    )
    names = tables(cat, ["raw", "ref", "marts"])  # type: ignore[arg-type]
    assert names == ["raw.cta_predictions", "raw.train_positions", "marts.dim_stops"]


def test_a_commit_conflict_is_retried_other_errors_are_not() -> None:
    calls: list[int] = []
    waits: list[float] = []

    def flaky() -> None:
        calls.append(1)
        if len(calls) < 3:
            raise QueryFailed("ICEBERG_COMMIT_ERROR: Failed to commit")

    assert with_retries(flaky, waits.append) == 3 and len(waits) == 2

    def broken() -> None:
        raise QueryFailed("TABLE_NOT_FOUND")

    with pytest.raises(QueryFailed):
        with_retries(broken, waits.append)

    def always() -> None:
        raise QueryFailed("ICEBERG_COMMIT_ERROR")

    calls.clear()
    with pytest.raises(QueryFailed):
        with_retries(lambda: calls.append(1) or always(), lambda _: None)  # type: ignore[func-returns-value]
    assert len(calls) == ATTEMPTS


class FakeEngine:
    name = "fake"

    def __init__(self, bad: str) -> None:
        self.bad, self.done = bad, []  # type: str, list[str]

    def execute(self, sql: str) -> list[list[Any]]:
        return []

    def compact(self, ns: str, table: str) -> None:
        if table == self.bad:
            raise QueryFailed("TABLE_NOT_FOUND")
        self.done.append(f"compact {ns}.{table}")

    def expire(self, ns: str, table: str, days: int) -> None:
        self.done.append(f"expire {ns}.{table} {days}")


def test_one_bad_table_does_not_stop_the_rest() -> None:
    eng = FakeEngine(bad="broken")
    cat = FakeCatalog({})
    failed = maintain(eng, cat, ["raw.broken", "raw.train_positions"], 7, lambda _: None)  # type: ignore[arg-type]
    assert failed == ["raw.broken"]
    assert eng.done == ["compact raw.train_positions", "expire raw.train_positions 7"]


def test_each_schema_once_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    env = {
        "APP_ENV": "dev",
        "AWS_REGION": "us-east-1",
        "CATALOG_TYPE": "rest",
        "CATALOG_URI": "http://cat",
        "QUERY_ENGINE": "trino",
        "TRINO_HOST": "trino",
        "TRINO_PORT": "8080",
        "TRINO_CATALOG": "iceberg",
        "ICEBERG_NAMESPACE": "raw",
        "REF_NAMESPACE": "ref",
        "STAGING_NAMESPACE": "marts",
        "MARTS_NAMESPACE": "marts",
        "MODEL_NAMESPACE": "model",
        "ICEBERG_SNAPSHOT_RETENTION_DAYS": "7",
    }
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    from processor.config import MaintainSettings

    assert MaintainSettings().namespaces() == ["raw", "ref", "marts", "model"]
    monkeypatch.setenv("ICEBERG_SNAPSHOT_RETENTION_DAYS", "3")  # under Trino's minimum
    with pytest.raises(ValueError):
        MaintainSettings()


def test_main_exits_1_when_a_table_failed_and_2_on_an_unknown_table(monkeypatch: pytest.MonkeyPatch) -> None:
    import processor.maintain as m

    monkeypatch.setattr(
        m,
        "MaintainSettings",
        lambda: type(
            "C",
            (),
            {"banner": lambda self: "", "namespaces": lambda self: ["raw"], "iceberg_snapshot_retention_days": 7},
        )(),
    )
    monkeypatch.setattr(m, "make_catalog", lambda cfg: FakeCatalog({"raw": ["broken", "train_positions"]}))
    monkeypatch.setattr(m, "make_engine", lambda cfg: FakeEngine(bad="broken"))
    monkeypatch.setattr("processor.maintain.time.sleep", lambda _: None)
    assert m.main([]) == 1
    assert m.main(["--only", "raw.train_positions"]) == 0
    assert m.main(["--only", "raw.nope"]) == 2
