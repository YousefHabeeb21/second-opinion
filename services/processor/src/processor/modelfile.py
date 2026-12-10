"""The model file's contract, shared by the publisher (publish_model.py) and the processor (model.py).

s3://<serving>/model/<model_version>.json   the model
s3://<serving>/model/current-<source>.json  the pointer (live or replay), written last
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

# CTA's clock: "today", day types and hours are Chicago time (same as the dbt var cta_timezone and Go's model.Chicago).
CTA_TZ = ZoneInfo("America/Chicago")
DAY_TYPES = ("weekday", "saturday", "sunday")
HOURS = 24
FORMAT_VERSION = 1  # bump when the file's shape changes; the processor refuses a format it doesn't know


def model_key(model_version: str) -> str:
    return f"model/{model_version}.json"


def pointer_key(data_source: str) -> str:
    """One pointer per source, so a replay publish can never re-point the live processor."""
    return f"model/current-{data_source}.json"


def chicago_today(now: datetime) -> date:
    """The CTA calendar date. A nightly publish at 03:00 UTC is still the previous day in Chicago."""
    return now.astimezone(CTA_TZ).date()


def day_type(local: datetime) -> str:
    """weekday / saturday / sunday for a Chicago-local time (matches the dbt model's day_type)."""
    return DAY_TYPES[max(local.weekday() - 4, 0)]  # Mon-Fri 0-4 -> weekday, Sat 5, Sun 6


def as_utc(t: datetime) -> datetime:
    """Timestamps from the lake are UTC; one without a zone (some engines drop it) is treated as UTC, not local."""
    return t.replace(tzinfo=UTC) if t.tzinfo is None else t.astimezone(UTC)


def is_from_source(model_version: str, data_source: str) -> bool:
    """dbt adds "-replay" to versions trained on replay data (macros/model_version.sql), so a live
    model and a practice model are never confused."""
    return model_version.endswith("-replay") == (data_source == "replay")
