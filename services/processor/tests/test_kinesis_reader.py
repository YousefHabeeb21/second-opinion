from datetime import UTC, datetime
from typing import Any

import pytest
from botocore.exceptions import ClientError

from processor.kinesis_reader import KinesisReader, StreamMissing


def err(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}}, "op")


class FakeKinesis:
    def __init__(self) -> None:
        self.iterator_requests: list[dict[str, Any]] = []
        self.missing = False
        self.bad_checkpoint = False
        self.created = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
        self.records: list[dict[str, Any]] = [{"SequenceNumber": "5", "Data": b"{}"}]
        self.expire_next = False

    def describe_stream_summary(self, **_: Any) -> dict[str, Any]:
        if self.missing:
            raise err("ResourceNotFoundException")
        return {"StreamDescriptionSummary": {"StreamCreationTimestamp": self.created}}

    def list_shards(self, **_: Any) -> dict[str, Any]:
        if self.missing:
            raise err("ResourceNotFoundException")
        return {"Shards": [{"ShardId": "shardId-0"}]}

    def get_shard_iterator(self, **kw: Any) -> dict[str, Any]:
        self.iterator_requests.append(kw)
        if kw["ShardIteratorType"] == "AFTER_SEQUENCE_NUMBER" and self.bad_checkpoint:
            raise err("InvalidArgumentException")
        return {"ShardIterator": "it-" + kw["ShardIteratorType"]}

    def get_records(self, **_: Any) -> dict[str, Any]:
        if self.expire_next:
            self.expire_next = False
            raise err("ExpiredIteratorException")
        return {
            "Records": self.records,
            "NextShardIterator": "it-next",
            "MillisBehindLatest": 42,
        }


def test_resumes_after_checkpoint() -> None:
    fk = FakeKinesis()
    r = KinesisReader(fk, "cta-events", {"shardId-0": "4"}, fk.created.isoformat())  # type: ignore[arg-type]
    out = r.read()
    assert fk.iterator_requests[0]["ShardIteratorType"] == "AFTER_SEQUENCE_NUMBER"
    assert fk.iterator_requests[0]["StartingSequenceNumber"] == "4"
    assert out[0][0] == "shardId-0" and r.lag_ms == 42


def test_unusable_checkpoint_falls_back_to_oldest() -> None:
    fk = FakeKinesis()
    fk.bad_checkpoint = True
    KinesisReader(fk, "cta-events", {"shardId-0": "999"}, fk.created.isoformat()).read()  # type: ignore[arg-type]
    assert [q["ShardIteratorType"] for q in fk.iterator_requests] == ["AFTER_SEQUENCE_NUMBER", "TRIM_HORIZON"]


def test_missing_stream_is_reported() -> None:
    fk = FakeKinesis()
    fk.missing = True
    with pytest.raises(StreamMissing):
        KinesisReader(fk, "cta-events", {}, None).read()  # type: ignore[arg-type]


def test_checkpoint_from_a_recreated_stream_is_discarded() -> None:
    """The bug found in the P2 crash test: an old checkpoint silently skipped data in a new stream."""
    fk = FakeKinesis()
    old_epoch = datetime(2026, 12, 1, tzinfo=UTC).isoformat()
    r = KinesisReader(fk, "cta-events", {"shardId-0": "1796778407031"}, old_epoch)  # type: ignore[arg-type]
    r.read()
    assert [q["ShardIteratorType"] for q in fk.iterator_requests] == ["TRIM_HORIZON"]
    assert r.epoch == fk.created.isoformat()


def test_stream_recreated_while_running() -> None:
    fk = FakeKinesis()
    r = KinesisReader(fk, "cta-events", {}, None)  # type: ignore[arg-type]
    r.read()
    r.commit()
    assert r.checkpoints == {"shardId-0": "5"}
    fk.created = datetime(2026, 12, 9, tzinfo=UTC)  # deleted and created again
    r.reset()
    r.read()
    assert fk.iterator_requests[-1]["ShardIteratorType"] == "TRIM_HORIZON"
    assert r.checkpoints == {}


def test_checkpoint_only_moves_on_commit() -> None:
    fk = FakeKinesis()
    r = KinesisReader(fk, "cta-events", {"shardId-0": "4"}, fk.created.isoformat())  # type: ignore[arg-type]
    r.read()
    assert r.checkpoints == {"shardId-0": "4"}  # read but not flushed yet
    r.commit()
    assert r.checkpoints == {"shardId-0": "5"}


def test_old_stream_reads_never_become_new_stream_checkpoints() -> None:
    """Reviewer finding: records read from a stream that then vanished must not be checkpointed
    under the recreated stream's epoch."""
    fk = FakeKinesis()
    r = KinesisReader(fk, "cta-events", {}, None)  # type: ignore[arg-type]
    r.read()  # reads seq 5 from the old stream; not flushed yet
    fk.created = datetime(2026, 12, 9, tzinfo=UTC)
    r.reset()
    fk.records = []  # the new stream is empty so far
    r.read()
    r.commit()
    assert r.checkpoints == {} and r.epoch == fk.created.isoformat()


def test_expired_iterator_reopens_from_last_read_not_checkpoint() -> None:
    fk = FakeKinesis()
    r = KinesisReader(fk, "cta-events", {"shardId-0": "1"}, fk.created.isoformat())  # type: ignore[arg-type]
    r.read()  # last read = 5
    fk.expire_next = True
    r.read()
    assert fk.iterator_requests[-1]["StartingSequenceNumber"] == "5"
