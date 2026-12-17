"""The event contracts from docs/design.md C7, as validated models.

Ingest (Go) writes these to Kinesis. Anything that doesn't match goes to quarantine with the reason,
instead of crashing the processor or slipping bad data into the lake.
"""

from __future__ import annotations

import json
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

Route = Literal["Red", "Blue", "Brn", "G", "Org", "P", "Pink", "Y"]
NonEmpty = Annotated[str, Field(min_length=1)]


class Envelope(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    schema_version: Literal[1]
    event_id: Annotated[str, Field(min_length=16)]
    emitted_at: AwareDatetime
    source: Literal["live", "replay"] | None = None  # optional (C7); missing = older ingest


class TrainPosition(Envelope):
    type: Literal["train_position"]
    polled_at: AwareDatetime
    route: Route
    run_number: NonEmpty
    direction_code: str
    destination_stop_id: str = ""
    destination_name: str = ""
    next_station_id: NonEmpty
    next_stop_id: str = ""
    next_station_name: str = ""
    predicted_at: AwareDatetime
    arrival_at: AwareDatetime
    is_approaching: bool
    is_delayed: bool
    lat: Annotated[float, Field(ge=-90, le=90)] | None = None
    lon: Annotated[float, Field(ge=-180, le=180)] | None = None
    heading: Annotated[int, Field(ge=0, le=359)] | None = None


class CtaPrediction(Envelope):
    type: Literal["cta_prediction"]
    polled_at: AwareDatetime
    station_id: NonEmpty
    stop_id: str = ""
    route: Route
    run_number: NonEmpty
    direction_code: str
    destination_name: str = ""
    predicted_at: AwareDatetime
    arrival_at: AwareDatetime
    is_approaching: bool
    is_scheduled: bool
    is_delayed: bool
    is_fault: bool


Event = Annotated[TrainPosition | CtaPrediction, Field(discriminator="type")]
_event = TypeAdapter(Event)


class InvalidEvent(Exception):
    """Raised by parse(); the message is the quarantine reason."""


def parse(raw: bytes) -> TrainPosition | CtaPrediction:
    """Decode and validate one Kinesis record."""
    try:
        doc = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise InvalidEvent(f"not JSON: {e}") from None
    if not isinstance(doc, dict):
        raise InvalidEvent("not a JSON object")
    try:
        return _event.validate_python(doc)
    except ValidationError as e:
        problems = "; ".join(f"{'.'.join(str(p) for p in err['loc']) or '(root)'}: {err['msg']}" for err in e.errors())
        raise InvalidEvent(problems) from None
