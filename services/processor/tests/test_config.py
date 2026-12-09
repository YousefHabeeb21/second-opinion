import pytest
from pydantic import ValidationError

from processor.config import Settings

DEV = {
    "APP_ENV": "dev",
    "AWS_REGION": "us-east-2",
    "AWS_ENDPOINT_URL": "http://floci:4566",
    "CTA_EVENTS_STREAM": "cta-events",
    "LAKE_BUCKET": "so-lake-dev",
    "LIVE_TABLE_NAME": "live_trains",
    "STATUS_TABLE_NAME": "pipeline_status",
    "CATALOG_TYPE": "rest",
    "CATALOG_URI": "http://iceberg-rest:8181",
    "ICEBERG_NAMESPACE": "raw",
    "ICEBERG_COMMIT_SECONDS": "60",
    "HEALTH_PORT": "8082",
}


def test_valid_dev(monkeypatch: pytest.MonkeyPatch) -> None:
    for k, v in DEV.items():
        monkeypatch.setenv(k, v)
    s = Settings()
    assert s.iceberg_commit_seconds == 60
    assert "stream=cta-events @ http://floci:4566" in s.banner()


def test_rest_catalog_needs_uri(monkeypatch: pytest.MonkeyPatch) -> None:
    for k, v in DEV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("CATALOG_URI")
    with pytest.raises(ValidationError, match="CATALOG_URI is required"):
        Settings()


def test_reports_every_problem(monkeypatch: pytest.MonkeyPatch) -> None:
    for k, v in DEV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("CATALOG_TYPE", "hive")
    monkeypatch.setenv("ICEBERG_COMMIT_SECONDS", "0")
    with pytest.raises(ValidationError) as e:
        Settings()
    assert {err["loc"][0] for err in e.value.errors()} >= {"catalog_type", "iceberg_commit_seconds"}
