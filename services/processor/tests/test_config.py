import pytest
from pydantic import ValidationError

from processor.config import GtfsSettings, Settings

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
    "DATA_SOURCE": "live",
    "SERVING_BUCKET": "so-serving-dev",
    "SCORED_STATIONS": "40380, 41400",
    "PREDICTION_HORIZON_MAX_MIN": "30",
    "MODEL_REFRESH_MINUTES": "60",
    "LIVE_SNAPSHOT_SECONDS": "15",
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


GTFS = {
    "APP_ENV": "dev",
    "AWS_REGION": "us-east-2",
    "AWS_ENDPOINT_URL": "http://floci:4566",
    "CATALOG_TYPE": "rest",
    "CATALOG_URI": "http://iceberg-rest:8181",
    "GTFS_STATIC_URL": "https://example.test/google_transit.zip",
    "REF_NAMESPACE": "ref",
}


def test_gtfs_settings_need_only_lake_and_feed(monkeypatch: pytest.MonkeyPatch) -> None:
    # The loader must start without the processor's stream and table settings.
    for k in DEV:
        monkeypatch.delenv(k, raising=False)
    for k, v in GTFS.items():
        monkeypatch.setenv(k, v)
    s = GtfsSettings()
    assert "ns=ref" in s.banner()
    assert "feed=https://example.test/google_transit.zip" in s.banner()


def test_gtfs_settings_require_the_feed_url(monkeypatch: pytest.MonkeyPatch) -> None:
    for k, v in GTFS.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("GTFS_STATIC_URL")
    with pytest.raises(ValidationError, match="gtfs_static_url"):
        GtfsSettings()


def test_scored_stations_are_trimmed_and_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    for k, v in DEV.items():
        monkeypatch.setenv(k, v)
    assert Settings().scored_station_ids() == frozenset({"40380", "41400"})
    monkeypatch.setenv("SCORED_STATIONS", "40380,Clark/Lake")
    with pytest.raises(ValidationError, match="SCORED_STATIONS"):
        Settings()


def test_horizon_must_reach_past_scoring(monkeypatch: pytest.MonkeyPatch) -> None:
    # Scoring judges arrivals up to 15 min out; predicting only to 15 would drop our worst over-predictions (C4).
    for k, v in DEV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("PREDICTION_HORIZON_MAX_MIN", "15")
    with pytest.raises(ValidationError):
        Settings()
