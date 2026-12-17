"""The raw Iceberg tables this processor owns (docs/design.md C6.4): schema and partitioning, defined once.

Table names are part of the data contract and are the same in every environment, so they live here
next to their columns. The namespace (Glue database) comes from ICEBERG_NAMESPACE.
"""

from __future__ import annotations

from dataclasses import dataclass

from pyiceberg.partitioning import PartitionField, PartitionSpec
from pyiceberg.schema import Schema
from pyiceberg.transforms import DayTransform, IdentityTransform
from pyiceberg.types import (
    BooleanType,
    DoubleType,
    IcebergType,
    IntegerType,
    NestedField,
    StringType,
    TimestamptzType,
)


@dataclass(frozen=True)
class TableDef:
    name: str
    schema: Schema
    spec: PartitionSpec


def _f(i: int, name: str, typ: IcebergType, required: bool = False) -> NestedField:
    return NestedField(field_id=i, name=name, field_type=typ, required=required)


S, T, B, D, I_ = StringType(), TimestamptzType(), BooleanType(), DoubleType(), IntegerType()


def _spec(time_field_id: int, route_field_id: int, day_name: str) -> PartitionSpec:
    # day(<time>) + route (C6.4): queries for one day and one line read only those files.
    return PartitionSpec(
        PartitionField(source_id=time_field_id, field_id=1000, transform=DayTransform(), name=day_name),
        PartitionField(source_id=route_field_id, field_id=1001, transform=IdentityTransform(), name="route"),
    )


TRAIN_POSITIONS = TableDef(
    "train_positions",
    Schema(
        _f(1, "event_id", S, True),
        _f(2, "source", S),
        _f(3, "emitted_at", T, True),
        _f(4, "polled_at", T, True),
        _f(5, "route", S, True),
        _f(6, "run_number", S, True),
        _f(7, "direction_code", S, True),
        _f(8, "destination_stop_id", S),
        _f(9, "destination_name", S),
        _f(10, "next_station_id", S, True),
        _f(11, "next_stop_id", S),
        _f(12, "next_station_name", S),
        _f(13, "predicted_at", T, True),
        _f(14, "arrival_at", T, True),
        _f(15, "is_approaching", B, True),
        _f(16, "is_delayed", B, True),
        _f(17, "lat", D),
        _f(18, "lon", D),
        _f(19, "heading", I_),
        _f(20, "ingested_at", T, True),
    ),
    _spec(4, 5, "polled_day"),
)

CTA_PREDICTIONS = TableDef(
    "cta_predictions",
    Schema(
        _f(1, "event_id", S, True),
        _f(2, "source", S),
        _f(3, "emitted_at", T, True),
        _f(4, "polled_at", T, True),
        _f(5, "station_id", S, True),
        _f(6, "stop_id", S),
        _f(7, "route", S, True),
        _f(8, "run_number", S, True),
        _f(9, "direction_code", S, True),
        _f(10, "destination_name", S),
        _f(11, "predicted_at", T, True),
        _f(12, "arrival_at", T, True),
        _f(13, "is_approaching", B, True),
        _f(14, "is_scheduled", B, True),
        _f(15, "is_delayed", B, True),
        _f(16, "is_fault", B, True),
        _f(17, "ingested_at", T, True),
    ),
    _spec(4, 7, "polled_day"),
)

STATION_PASSAGES = TableDef(
    "station_passages",
    Schema(
        _f(1, "event_id", S, True),
        _f(2, "source", S),
        _f(3, "route", S, True),
        _f(4, "run_number", S, True),
        _f(5, "direction_code", S, True),
        _f(6, "station_id", S, True),
        _f(7, "station_name", S),
        _f(8, "passed_at", T, True),
        _f(9, "uncertainty_s", D, True),
        _f(10, "last_seen_at", T, True),
        _f(11, "first_gone_at", T, True),
        _f(12, "detected_at", T, True),
    ),
    _spec(8, 3, "passed_day"),
)

# Second Opinion's own predictions (P4, docs/design.md C5, C7). made_at = the poll that brought the reading,
# so scoring can pair it with CTA's prediction from the same moment (C4).
MODEL_PREDICTIONS = TableDef(
    "model_predictions",
    Schema(
        _f(1, "event_id", S, True),
        _f(2, "source", S),
        _f(3, "made_at", T, True),
        _f(4, "reading_at", T, True),
        _f(5, "route", S, True),
        _f(6, "run_number", S, True),
        _f(7, "direction_code", S, True),
        _f(8, "station_id", S, True),
        _f(9, "stop_id", S, True),  # the platform: which visit, on round trips that pass a station twice
        _f(10, "eta", T, True),
        _f(11, "model_version", S, True),
        _f(12, "from_station_id", S, True),
        _f(13, "from_passed_at", T, True),
        _f(14, "written_at", T, True),
    ),
    _spec(3, 5, "made_day"),
)

ALL = (TRAIN_POSITIONS, CTA_PREDICTIONS, STATION_PASSAGES, MODEL_PREDICTIONS)
