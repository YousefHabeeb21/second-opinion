import io
import json
import urllib.error
from email.message import Message
from typing import Any

import pytest

from processor.config import QueryEngineSettings
from processor.query_engine import AthenaEngine, QueryFailed, TrinoEngine, checked, make_engine

BASE = {"APP_ENV": "dev", "AWS_REGION": "us-east-1", "CATALOG_TYPE": "rest", "CATALOG_URI": "http://cat"}


class FakeTrino:
    """Answers like Trino's HTTP API: the POST returns the first page, each nextUri the next."""

    def __init__(self, pages: list[dict[str, Any]]) -> None:
        self.pages, self.calls = pages, []  # type: list[dict[str, Any]], list[Any]

    def __call__(self, req: Any, timeout: float) -> io.BytesIO:
        self.calls.append(req)
        return io.BytesIO(json.dumps(self.pages.pop(0)).encode())


def test_trino_follows_next_uri_and_collects_rows() -> None:
    fake = FakeTrino([{"nextUri": "http://t/1"}, {"data": [[1]], "nextUri": "http://t/2"}, {"data": [[2]]}])
    rows = TrinoEngine("trino", 8080, "iceberg", opener=fake).execute("select 1")
    assert rows == [[1], [2]]
    first = fake.calls[0]
    assert first.full_url == "http://trino:8080/v1/statement" and first.data == b"select 1"
    assert first.get_header("X-trino-catalog") == "iceberg" and first.get_header("X-trino-user") == "second-opinion"
    assert fake.calls[1:] == ["http://t/1", "http://t/2"]


def test_trino_errors_say_whether_to_retry() -> None:
    conflict = {"error": {"errorName": "ICEBERG_COMMIT_ERROR", "message": "Failed to commit table"}}
    with pytest.raises(QueryFailed) as e:
        TrinoEngine("trino", 8080, "iceberg", opener=FakeTrino([conflict])).execute("x")
    assert e.value.is_conflict
    other = {"error": {"errorName": "TABLE_NOT_FOUND", "message": "no such table"}}
    with pytest.raises(QueryFailed) as e:
        TrinoEngine("trino", 8080, "iceberg", opener=FakeTrino([other])).execute("x")
    assert not e.value.is_conflict


def test_trino_maintenance_statements() -> None:
    sql: list[str] = []

    class Recording(TrinoEngine):
        def execute(self, sql_text: str) -> list[list[Any]]:
            sql.append(sql_text)
            return []

    eng = Recording("trino", 8080, "iceberg")
    eng.compact("raw", "train_positions")
    eng.expire("raw", "train_positions", 7)
    assert sql == [
        "ALTER TABLE iceberg.raw.train_positions EXECUTE optimize",
        "ALTER TABLE iceberg.raw.train_positions EXECUTE expire_snapshots(retention_threshold => '7d')",
        "ALTER TABLE iceberg.raw.train_positions EXECUTE remove_orphan_files(retention_threshold => '7d')",
    ]


def test_names_pasted_into_sql_must_be_plain() -> None:
    assert checked("raw", "train_positions") == "raw.train_positions"
    with pytest.raises(ValueError):
        checked("raw", "x; drop table y")


class FakeAthena:
    def __init__(self, states: list[str], reason: str = "") -> None:
        self.states, self.reason, self.started, self.stopped = states, reason, [], []  # type: ignore[var-annotated]

    def start_query_execution(self, **kw: Any) -> dict[str, Any]:
        self.started.append(kw)
        return {"QueryExecutionId": "q1"}

    def get_query_execution(self, QueryExecutionId: str) -> dict[str, Any]:
        return {"QueryExecution": {"Status": {"State": self.states.pop(0), "StateChangeReason": self.reason}}}

    def stop_query_execution(self, QueryExecutionId: str) -> None:
        self.stopped.append(QueryExecutionId)


def athena(fake: FakeAthena, **kw: Any) -> AthenaEngine:
    now = [0.0]  # a clock that moves only when the engine waits

    def wait(seconds: float) -> None:
        now[0] += seconds

    return AthenaEngine(fake, "second-opinion", "s3://results/", sleep=wait, clock=lambda: now[0], **kw)  # type: ignore[arg-type]


def test_athena_waits_for_the_query() -> None:
    fake = FakeAthena(["QUEUED", "RUNNING", "SUCCEEDED"])
    athena(fake).compact("raw", "train_positions")
    assert fake.started == [
        {
            "QueryString": "OPTIMIZE raw.train_positions REWRITE DATA USING BIN_PACK",
            "WorkGroup": "second-opinion",
            "ResultConfiguration": {"OutputLocation": "s3://results/"},
        }
    ]


def test_athena_failures_and_timeouts() -> None:
    with pytest.raises(QueryFailed) as e:
        athena(FakeAthena(["FAILED"], "ICEBERG_COMMIT_ERROR: conflict")).execute("x")
    assert e.value.is_conflict
    slow = FakeAthena(["RUNNING"] * 5)
    with pytest.raises(QueryFailed, match="timed out"):
        athena(slow, poll_seconds=1, timeout_seconds=2).execute("x")
    assert slow.stopped == ["q1"]


def test_athena_expiry_keeps_the_same_history_as_trino() -> None:
    fake = FakeAthena(["SUCCEEDED", "SUCCEEDED"])
    athena(fake).expire("raw", "train_positions", 7)
    assert [q["QueryString"] for q in fake.started] == [
        "ALTER TABLE raw.train_positions SET TBLPROPERTIES ('vacuum_max_snapshot_age_seconds'='604800')",
        "VACUUM raw.train_positions",
    ]


def test_the_one_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    for k, v in BASE.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("QUERY_ENGINE", "trino")
    with pytest.raises(ValueError, match="TRINO_HOST, TRINO_PORT, TRINO_CATALOG"):
        QueryEngineSettings()
    monkeypatch.setenv("TRINO_HOST", "trino")
    monkeypatch.setenv("TRINO_PORT", "8080")
    monkeypatch.setenv("TRINO_CATALOG", "iceberg")
    assert isinstance(make_engine(QueryEngineSettings()), TrinoEngine)
    monkeypatch.setenv("QUERY_ENGINE", "athena")
    with pytest.raises(ValueError, match="ATHENA_WORKGROUP"):
        QueryEngineSettings()
    monkeypatch.setenv("ATHENA_WORKGROUP", "second-opinion")
    assert isinstance(make_engine(QueryEngineSettings()), AthenaEngine)


def http_error(code: int, body: bytes = b"") -> urllib.error.HTTPError:
    return urllib.error.HTTPError("http://trino:8080/v1/statement", code, "x", Message(), io.BytesIO(body))


class Flaky(FakeTrino):
    """Fails with the given errors first, then answers like FakeTrino."""

    def __init__(self, errors: list[Exception], pages: list[dict[str, Any]]) -> None:
        super().__init__(pages)
        self.errors = errors

    def __call__(self, req: Any, timeout: float) -> io.BytesIO:
        if self.errors:
            self.calls.append(req)
            raise self.errors.pop(0)
        return super().__call__(req, timeout)


def test_a_busy_trino_gets_the_same_request_again() -> None:
    fake = Flaky([http_error(503), http_error(502)], [{"data": [[1]]}])
    assert TrinoEngine("trino", 8080, "iceberg", opener=fake, sleep=lambda _: None).execute("x") == [[1]]
    assert len(fake.calls) == 3 and len({id(c) for c in fake.calls}) == 1  # the very same request


def test_other_http_errors_show_what_trino_said() -> None:
    fake = Flaky([http_error(400, b"Line 1:1: mismatched input")], [])
    with pytest.raises(QueryFailed, match="HTTP 400: Line 1:1: mismatched input"):
        TrinoEngine("trino", 8080, "iceberg", opener=fake).execute("x")
    with pytest.raises(QueryFailed, match="unreachable"):
        TrinoEngine("trino", 8080, "iceberg", opener=Flaky([ConnectionRefusedError()], [])).execute("x")


def test_an_error_after_some_rows_fails_the_whole_query() -> None:
    pages: list[dict[str, Any]] = [
        {"data": [[1]], "nextUri": "http://t/1"},
        {"error": {"errorName": "GENERIC_INTERNAL_ERROR"}},
    ]
    with pytest.raises(QueryFailed, match="GENERIC_INTERNAL_ERROR"):
        TrinoEngine("trino", 8080, "iceberg", opener=FakeTrino(pages)).execute("x")


def test_only_real_commit_conflicts_count() -> None:
    assert QueryFailed("ICEBERG_COMMIT_ERROR: Failed to commit table").is_conflict
    assert QueryFailed("FAILED: CommitFailedException: base metadata location changed").is_conflict
    assert not QueryFailed("FAILED: Failed to commit: Access Denied (S3)").is_conflict
    assert not QueryFailed("conflicting column types").is_conflict
