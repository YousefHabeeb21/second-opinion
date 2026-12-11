from datetime import UTC, datetime
from typing import Any

import pytest

from processor import mark_run

NOW = datetime(2026, 12, 11, 10, 40, tzinfo=UTC)


def test_row_is_its_own_component() -> None:
    item = mark_run.row("nightly_build", "ok", "2026-12-11", "2026-12-11-abc1234", NOW)
    assert item == {
        "component": {"S": "nightly_build"},
        "state": {"S": "ok"},
        "service_date": {"S": "2026-12-11"},
        "finished_at": {"S": "2026-12-11T10:40:00Z"},
        "model_version": {"S": "2026-12-11-abc1234"},
    }


def test_a_failure_has_no_model_version() -> None:
    assert "model_version" not in mark_run.row("nightly_build", "failed", "2026-12-11", None, NOW)


def test_only_nightly_jobs_can_be_marked() -> None:
    # Never a running service's own row: that would overwrite ingest's heartbeat or the processor's checkpoint.
    with pytest.raises(SystemExit):
        mark_run.main(["processor", "--state", "ok", "--service-date", "2026-12-11"])


def test_bad_date_exits_2(monkeypatch: pytest.MonkeyPatch) -> None:
    assert mark_run.main(["nightly_build", "--state", "ok", "--service-date", "12/11/2026"]) == 2


def test_main_writes_the_row(monkeypatch: pytest.MonkeyPatch) -> None:
    for k, v in {"APP_ENV": "dev", "AWS_REGION": "us-east-2", "STATUS_TABLE_NAME": "pipeline_status"}.items():
        monkeypatch.setenv(k, v)
    written: list[Any] = []
    regions: list[str] = []

    def fake_client(region: str) -> object:
        regions.append(region)
        return object()

    monkeypatch.setattr(mark_run, "client", fake_client)

    def fake_mark(_c: object, table: str, item: dict[str, Any]) -> bool:
        written.append((table, item))
        return True

    monkeypatch.setattr(mark_run, "mark", fake_mark)
    assert mark_run.main(["nightly_build", "--state", "ok", "--service-date", "2026-12-11"]) == 0
    assert written[0][0] == "pipeline_status" and written[0][1]["component"] == {"S": "nightly_build"}
    assert regions == ["us-east-2"]  # the configured region, not boto3's own lookup


class FakeDynamo:
    """put_item with the one condition mark() uses: keep a row holding a later service day."""

    class exceptions:
        class ConditionalCheckFailedException(Exception):
            pass

    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}

    def put_item(self, *, TableName: str, Item: dict[str, Any], **kw: Any) -> None:
        key = Item["component"]["S"]
        old = self.rows.get(key)
        if old and old["service_date"]["S"] > kw["ExpressionAttributeValues"][":sd"]["S"]:
            raise self.exceptions.ConditionalCheckFailedException()
        self.rows[key] = Item


def test_a_backfill_never_replaces_a_later_night() -> None:
    db = FakeDynamo()
    assert mark_run.mark(db, "t", mark_run.row("nightly_build", "ok", "2026-12-11", "v11", NOW))  # type: ignore[arg-type]
    assert not mark_run.mark(db, "t", mark_run.row("nightly_build", "ok", "2026-12-05", "v05", NOW))  # type: ignore[arg-type]
    assert db.rows["nightly_build"]["service_date"] == {"S": "2026-12-11"}
    # The same night again (a re-run) does replace it.
    assert mark_run.mark(db, "t", mark_run.row("nightly_build", "failed", "2026-12-11", None, NOW))  # type: ignore[arg-type]
