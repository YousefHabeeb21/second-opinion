"""The flush: what makes the processor safe to kill at any moment (docs/design.md C6.2).

Order matters:
    1. Iceberg commit (+ quarantine file)   the rows are safe in the lake
    2. train state  -> DynamoDB live_trains the state now matches everything read so far
    3. checkpoint   -> DynamoDB pipeline_status

If any step fails, the later steps don't run, so the saved checkpoint never gets ahead of the saved
data or state. After a crash, the processor re-reads from the last checkpoint: rows may repeat (dbt
removes them by event_id), but nothing is lost.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from processor.kinesis_reader import KinesisReader
from processor.sinks import IcebergSink, QuarantineSink
from processor.state import States, StateStore
from processor.status import StatusStore


@dataclass
class FlushReport:
    rows: dict[str, int]
    quarantined: int
    states_saved: int
    trains_pruned: int


class Flusher:
    def __init__(
        self,
        iceberg: IcebergSink,
        quarantine: QuarantineSink,
        state_store: StateStore,
        status: StatusStore,
        reader: KinesisReader,
        states: States,
    ) -> None:
        self.iceberg, self.quarantine, self.state_store = iceberg, quarantine, state_store
        self.status, self.reader, self.states = status, reader, states

    def flush(self, now: datetime, totals: dict[str, int], final: bool = False) -> FlushReport:
        rows = self.iceberg.commit()  # 1. lake
        quarantined = self.quarantine.flush(now)
        saved = self.state_store.save_dirty(self.states, now)  # 2. state
        self.reader.commit()  # 3. checkpoint
        stats: dict[str, Any] = {
            **totals,
            "lag_ms": self.reader.lag_ms,
            "trains": len(self.states.trains),
            "last_commit_at": now.isoformat(),
        }
        self.status.save("stopped" if final else "running", self.reader.checkpoints, self.reader.epoch, stats, now)
        pruned = self.states.prune()
        return FlushReport(rows, quarantined, saved, pruned)
