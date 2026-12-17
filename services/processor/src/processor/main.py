"""Entry point: the long-running loop (docs/design.md C6.2).

read Kinesis (every 1 s) -> core.process_batch -> buffer rows
every ICEBERG_COMMIT_SECONDS, flush in this order:
    1. Iceberg commit    (the data is safe in the lake)
    2. train state       -> DynamoDB live_trains
    3. checkpoint + heartbeat -> DynamoDB pipeline_status
A crash between steps re-reads from the previous checkpoint: rows may repeat (removed by event_id
in dbt) but are never lost, and the state matches the checkpoint it was saved with.
"""

from __future__ import annotations

import json
import logging
import signal
import sys
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
from pydantic import ValidationError

from processor.catalog import ensure_tables, make_catalog
from processor.config import Settings
from processor.core import Predictor, SeenIDs, process_batch
from processor.flush import Flusher
from processor.health import Health, serve
from processor.kinesis_reader import KinesisReader, StreamMissing
from processor.live import LiveView, health_doc, iso
from processor.model import ModelStore
from processor.sinks import IcebergSink, LiveSnapshotSink, QuarantineSink
from processor.state import StateStore
from processor.status import StatusStore
from processor.tables import CTA_PREDICTIONS, MODEL_PREDICTIONS, STATION_PASSAGES, TRAIN_POSITIONS

log = logging.getLogger("processor")
POLL_SECONDS = 1.0  # idle wait between reads (docs/design.md C6.2)
BUSY_SECONDS = 0.25  # wait between reads while catching up: Kinesis allows 5 reads/s per shard


class JsonFormatter(logging.Formatter):
    """One JSON object per line, like the Go service (docs/design.md C6.8)."""

    def format(self, r: logging.LogRecord) -> str:
        doc: dict[str, Any] = {"time": datetime.now(UTC).isoformat(), "level": r.levelname, "msg": r.getMessage()}
        for k, v in r.__dict__.items():
            if k not in logging.LogRecord("", 0, "", 0, "", None, None).__dict__ and k not in ("message", "asctime"):
                doc[k] = v
        if r.exc_info:
            doc["exc"] = self.formatException(r.exc_info)
        return json.dumps(doc, default=str)


def main() -> int:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    logging.getLogger("botocore").setLevel(logging.WARNING)

    try:
        cfg = Settings()  # values come from the environment
    except ValidationError as e:
        print(f"[processor] invalid config:\n{e}", file=sys.stderr)
        return 2
    print(cfg.banner(), flush=True)

    stop = False

    def on_signal(signum: int, _frame: object) -> None:
        nonlocal stop
        log.info("stopping", extra={"signal": signum})
        stop = True

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    # boto3 reads AWS_ENDPOINT_URL and credentials by itself: Floci in dev, real AWS otherwise.
    session = boto3.session.Session(region_name=cfg.aws_region)
    kinesis, dynamodb, s3 = session.client("kinesis"), session.client("dynamodb"), session.client("s3")

    tables = ensure_tables(make_catalog(cfg), cfg.iceberg_namespace)
    iceberg = IcebergSink(tables)
    quarantine = QuarantineSink(s3, cfg.lake_bucket)
    state_store = StateStore(dynamodb, cfg.live_table_name)
    status = StatusStore(dynamodb, cfg.status_table_name)

    now = datetime.now(UTC)
    states = state_store.load(now)
    checkpoints, epoch = status.load_checkpoints()
    reader = KinesisReader(kinesis, cfg.cta_events_stream, checkpoints, epoch)
    seen = SeenIDs()
    models = ModelStore(s3, cfg.serving_bucket, cfg.data_source, timedelta(minutes=cfg.model_refresh_minutes))
    scored, horizon = cfg.scored_station_ids(), timedelta(minutes=cfg.prediction_horizon_max_min)
    live, live_sink = LiveView(cfg.data_source), LiveSnapshotSink(s3, cfg.serving_bucket)
    last_snapshot = 0.0

    def read_status(component: str) -> dict[str, Any] | None:
        """Another component's pipeline_status row; unreadable = None, so the live files are still written."""
        try:
            return status.read(component)
        except Exception:
            log.warning("pipeline_status unreadable", extra={"component": component})
            return None

    def snapshot() -> None:
        """The dashboard's files. A failure is logged and retried next time; it never stops processing."""
        nonlocal last_snapshot
        last_snapshot = time.monotonic()
        now = datetime.now(UTC)
        try:
            live.prune(now)
            m = models.model
            built = iso(m.built_at) if m else None
            health = health_doc(
                now,
                read_status("ingest"),
                reader.lag_ms,
                m.version if m else None,
                built,
                read_status("nightly_build"),
                read_status("gtfs_static_refresh"),
            )
            live_sink.write({"trains": live.trains_doc(now), "boards": live.boards_doc(now), "health": health})
        except Exception:
            log.exception("live snapshot failed; will retry")

    log.info("started", extra={"trains_restored": len(states.trains), "checkpoints": reader.checkpoints})

    health = Health(cfg.iceberg_commit_seconds)
    server = serve(health, cfg.health_port)
    totals = {
        "records_in": 0,
        "duplicates": 0,
        "stale": 0,
        "quarantined": 0,
        "passages": 0,
        "passages_skipped_gap": 0,
        "glitches": 0,
        "model_predictions": 0,
        "not_predicted": 0,
    }
    flusher = Flusher(iceberg, quarantine, state_store, status, reader, states)
    last_flush = time.monotonic()

    def flush(final: bool = False) -> None:
        nonlocal last_flush
        report = flusher.flush(datetime.now(UTC), totals, final)
        last_flush = time.monotonic()
        health.last_flush_ok = last_flush
        model_version = models.model.version if models.model else None
        health.info = {"lag_ms": reader.lag_ms, "trains": len(states.trains), "model_version": model_version, **totals}
        log.info(
            "flushed",
            extra={
                "rows": report.rows,
                "quarantined": report.quarantined,
                "states_saved": report.states_saved,
                "trains_pruned": report.trains_pruned,
                "lag_ms": reader.lag_ms,
            },
        )

    while not stop:
        health.last_loop = time.monotonic()
        try:
            batch = reader.read()
        except StreamMissing:
            log.warning("stream missing; waiting for it to be recreated (make up)")
            reader.reset()
            time.sleep(5)
            continue

        if batch:
            now = datetime.now(UTC)
            model = models.refresh(now)
            predictor = Predictor(model, cfg.data_source, scored, horizon) if model else None
            res = process_batch([r["Data"] for _, r in batch], states, seen, now, predictor)
            iceberg.add(TRAIN_POSITIONS.name, res.positions)
            iceberg.add(CTA_PREDICTIONS.name, res.predictions)
            iceberg.add(STATION_PASSAGES.name, res.passages)
            iceberg.add(MODEL_PREDICTIONS.name, res.model_predictions)
            live.add(res)
            quarantine.add(res.quarantined, now)
            totals["records_in"] += len(batch)
            totals["duplicates"] += res.duplicates
            totals["stale"] += res.stale
            totals["quarantined"] += len(res.quarantined)
            totals["passages"] += len(res.passages)
            totals["passages_skipped_gap"] += res.passages_skipped_gap
            totals["glitches"] += res.glitches
            totals["model_predictions"] += len(res.model_predictions)
            totals["not_predicted"] += sum(res.not_predicted.values())

        if time.monotonic() - last_snapshot >= cfg.live_snapshot_seconds:
            snapshot()
        if time.monotonic() - last_flush >= cfg.iceberg_commit_seconds:
            try:
                flush()
            except Exception:
                # Keep the buffers and the old checkpoint; try again next round.
                log.exception("flush failed; will retry")
        time.sleep(BUSY_SECONDS if batch else POLL_SECONDS)

    flush(final=True)
    server.shutdown()
    log.info("stopped", extra=totals)
    return 0


if __name__ == "__main__":
    sys.exit(main())
