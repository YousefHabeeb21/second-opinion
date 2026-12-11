"""The processor's row in DynamoDB pipeline_status: heartbeat (for the health panel) + Kinesis checkpoint."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from boto3.dynamodb.types import TypeDeserializer, TypeSerializer

if TYPE_CHECKING:
    from mypy_boto3_dynamodb import DynamoDBClient

COMPONENT = "processor"
_ser, _de = TypeSerializer(), TypeDeserializer()


class StatusStore:
    def __init__(self, client: DynamoDBClient, table: str) -> None:
        self.client, self.table = client, table

    def load_checkpoints(self) -> tuple[dict[str, str], str | None]:
        """Returns (shard id -> sequence number, creation time of the stream they belong to)."""
        item = self.client.get_item(TableName=self.table, Key={"component": {"S": COMPONENT}}, ConsistentRead=True).get(
            "Item"
        )
        if not item:
            return {}, None
        cps = _de.deserialize(item["checkpoints"]) if "checkpoints" in item else {}
        epoch = _de.deserialize(item["stream_epoch"]) if "stream_epoch" in item else None
        return {str(k): str(v) for k, v in cps.items()}, (str(epoch) if epoch else None)

    def save(
        self, state: str, checkpoints: dict[str, str], epoch: str | None, stats: dict[str, Any], now: datetime
    ) -> None:
        doc = {
            "component": COMPONENT,
            "state": state,
            "checkpoints": checkpoints,
            "stream_epoch": epoch,
            "updated_at": now.astimezone(UTC).isoformat(),
            **stats,
        }
        item = {k: _ser.serialize(v) for k, v in doc.items() if v is not None}
        self.client.put_item(TableName=self.table, Item=item)

    def read(self, component: str) -> dict[str, Any] | None:
        """Another component's row (e.g. ingest's heartbeat for live/health.json), as plain JSON-ready values."""
        item = self.client.get_item(TableName=self.table, Key={"component": {"S": component}}).get("Item")
        if not item:
            return None
        return {k: _plain(_de.deserialize(v)) for k, v in item.items()}


def _plain(v: Any) -> Any:
    """DynamoDB numbers come back as Decimal, which JSON can't write."""
    if isinstance(v, Decimal):
        return int(v) if v == v.to_integral_value() else float(v)
    return v
