"""Reads every shard of the stream, remembering how far it got (the checkpoint).

The checkpoint is the sequence number of the last record *processed* in each shard. On restart we ask
for records AFTER it, so nothing is skipped; anything processed but not yet flushed is read again,
and event_id dedupe makes that harmless (at-least-once).

A checkpoint only means something for the stream that produced it. The stream's creation time is
saved with it (the "epoch"); if the stream was deleted and recreated since, the old sequence numbers
would silently skip data in the new stream, so the checkpoints are dropped and reading starts from
the oldest record instead.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from botocore.exceptions import ClientError

if TYPE_CHECKING:
    from mypy_boto3_kinesis import KinesisClient

log = logging.getLogger(__name__)


class StreamMissing(Exception):
    """The stream doesn't exist (e.g. Floci restarted in dev; `make up` recreates it)."""


class KinesisReader:
    def __init__(self, client: KinesisClient, stream: str, checkpoints: dict[str, str], epoch: str | None) -> None:
        self.client, self.stream = client, stream
        self.checkpoints = dict(checkpoints)  # shard id -> last processed sequence number
        self.epoch = epoch  # creation time of the stream the checkpoints belong to
        self.last_read: dict[str, str] = {}  # shard id -> newest sequence number read (not yet checkpointed)
        self._iterators: dict[str, str] = {}
        self.lag_ms = 0

    def _code(self, e: ClientError) -> str:
        return str(e.response.get("Error", {}).get("Code", ""))

    def _open_iterators(self) -> None:
        try:
            summary = self.client.describe_stream_summary(StreamName=self.stream)["StreamDescriptionSummary"]
            shards = self.client.list_shards(StreamName=self.stream)["Shards"]
        except ClientError as e:
            if self._code(e) == "ResourceNotFoundException":
                raise StreamMissing(self.stream) from None
            raise
        epoch = summary["StreamCreationTimestamp"].isoformat()
        if self.epoch != epoch:
            if self.checkpoints:
                log.warning(
                    "stream was recreated since the checkpoint; reading it from the oldest record",
                    extra={"checkpoint_epoch": self.epoch, "stream_epoch": epoch},
                )
            self.checkpoints.clear()
            self.last_read.clear()
            self.epoch = epoch
        for shard in shards:
            sid = shard["ShardId"]
            if sid not in self._iterators:
                self._iterators[sid] = self._iterator(sid)

    def _iterator(self, shard_id: str) -> str:
        # Reopen from what we last read (an expired iterator mid-run), else from the saved checkpoint.
        seq = self.last_read.get(shard_id) or self.checkpoints.get(shard_id)
        if seq:
            try:
                return self.client.get_shard_iterator(
                    StreamName=self.stream,
                    ShardId=shard_id,
                    ShardIteratorType="AFTER_SEQUENCE_NUMBER",
                    StartingSequenceNumber=seq,
                )["ShardIterator"]
            except ClientError as e:
                # The checkpoint points at data that's gone (past retention, or the stream was recreated).
                log.warning(
                    "checkpoint not usable, reading shard from the oldest record",
                    extra={"shard": shard_id, "error": self._code(e)},
                )
        return self.client.get_shard_iterator(
            StreamName=self.stream, ShardId=shard_id, ShardIteratorType="TRIM_HORIZON"
        )["ShardIterator"]

    def read(self, limit: int = 10_000) -> list[tuple[str, Any]]:
        """One GetRecords per shard. Returns (shard_id, record) pairs in shard order."""
        if not self._iterators:
            self._open_iterators()
        out: list[tuple[str, Any]] = []
        lag = 0
        for sid, it in list(self._iterators.items()):
            try:
                resp = self.client.get_records(ShardIterator=it, Limit=limit)
            except ClientError as e:
                code = self._code(e)
                if code == "ExpiredIteratorException":  # iterators expire after 5 minutes unused
                    self._iterators[sid] = self._iterator(sid)
                    continue
                if code == "ProvisionedThroughputExceededException":  # >5 reads/s on this shard: try later
                    continue
                if code == "ResourceNotFoundException":
                    self._iterators.clear()
                    raise StreamMissing(self.stream) from None
                raise
            records = resp["Records"]
            out.extend((sid, r) for r in records)
            if records:
                self.last_read[sid] = records[-1]["SequenceNumber"]
            lag = max(lag, int(resp.get("MillisBehindLatest", 0)))
            nxt = resp.get("NextShardIterator")
            if nxt:
                self._iterators[sid] = nxt
            else:  # shard closed (after a reshard): its children are picked up on the next listing
                del self._iterators[sid]
        self.lag_ms = lag
        return out

    def commit(self) -> None:
        """Everything read so far has been processed and flushed: move the checkpoints up to it.
        Called by the flush only after the lake and the train state are saved."""
        self.checkpoints.update(self.last_read)

    def reset(self) -> None:
        """Forget open iterators (e.g. after the stream was recreated)."""
        self._iterators.clear()
