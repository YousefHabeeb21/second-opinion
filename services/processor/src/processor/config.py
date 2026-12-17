"""Every setting the processor reads, validated once at startup (docs/design.md B3, C8).

pydantic-settings maps each field to the environment variable with the same name (upper case), converts
it to the declared type, and refuses to start with a list of every problem if anything is missing or wrong.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class LakeSettings(BaseSettings):
    """What every program that reads or writes the lake needs: where AWS is and which catalog to use.
    The processor and the GTFS loader each add their own settings on top."""

    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore")

    app_env: Literal["dev", "hybrid", "prod"]
    aws_region: str = Field(min_length=1)
    # Read by boto3 by itself. Also handed to pyiceberg's file layer, which doesn't read it (catalog.py).
    aws_endpoint_url: str | None = None

    catalog_type: Literal["rest", "glue"]
    catalog_uri: str | None = None

    @model_validator(mode="after")
    def _rest_needs_uri(self) -> LakeSettings:
        if self.catalog_type == "rest" and not self.catalog_uri:
            raise ValueError("CATALOG_URI is required when CATALOG_TYPE=rest")
        return self

    def catalog_label(self) -> str:
        return f"{self.catalog_type}({self.catalog_uri})" if self.catalog_type == "rest" else "glue"


class Settings(LakeSettings):
    """The processor's settings."""

    cta_events_stream: str = Field(min_length=1)
    lake_bucket: str = Field(min_length=1)
    live_table_name: str = Field(min_length=1)
    status_table_name: str = Field(min_length=1)

    iceberg_namespace: str = Field(min_length=1)
    iceberg_commit_seconds: int = Field(gt=0)
    health_port: int = Field(gt=0, le=65535)

    # Predictions (P4, docs/design.md C5): the model file comes from the serving bucket; only trains of this
    # source are predicted (a replay during the live run never gets the live model, or the other way round).
    data_source: Literal["live", "replay"]
    serving_bucket: str = Field(min_length=1)
    scored_stations: str = Field(min_length=1)  # comma-separated station IDs (mapids), same list ingest polls
    # How far ahead we predict. At least 20: scoring judges arrivals up to 15 min out by the ACTUAL arrival, so a
    # cap at 15 would drop our worst over-predictions (docs/design.md C4 "As built").
    prediction_horizon_max_min: int = Field(ge=20, le=60)
    model_refresh_minutes: int = Field(gt=0)
    live_snapshot_seconds: int = Field(gt=0)  # how often live/*.json are rewritten for the dashboard

    @field_validator("scored_stations")
    @classmethod
    def _station_ids(cls, v: str) -> str:
        ids = [x.strip() for x in v.split(",")]
        if not all(x.isdigit() for x in ids):
            raise ValueError("SCORED_STATIONS must be comma-separated station IDs, e.g. 40380,41400")
        return ",".join(ids)

    def scored_station_ids(self) -> frozenset[str]:
        return frozenset(self.scored_stations.split(","))

    def banner(self) -> str:
        where = self.aws_endpoint_url or f"AWS {self.aws_region}"
        catalog = self.catalog_label()
        return (
            f"[processor] APP_ENV={self.app_env} | stream={self.cta_events_stream} @ {where} | "
            f"lake=s3://{self.lake_bucket} | catalog={catalog} ns={self.iceberg_namespace} | "
            f"state={self.live_table_name} | commit every {self.iceberg_commit_seconds}s | "
            f"predict {self.data_source} trains -> {len(self.scored_station_ids())} stations within "
            f"{self.prediction_horizon_max_min} min, model s3://{self.serving_bucket}/model/ "
            f"(checked every {self.model_refresh_minutes} min) | live files every {self.live_snapshot_seconds}s"
        )


class GtfsSettings(LakeSettings):
    """The GTFS loader's settings (processor.gtfs)."""

    gtfs_static_url: str = Field(min_length=1)
    ref_namespace: str = Field(min_length=1)

    def banner(self) -> str:
        where = self.aws_endpoint_url or f"AWS {self.aws_region}"
        return (
            f"[gtfs] APP_ENV={self.app_env} | feed={self.gtfs_static_url} | lake @ {where} | "
            f"catalog={self.catalog_label()} ns={self.ref_namespace}"
        )


class PublishSettings(LakeSettings):
    """The model publisher's settings (processor.publish_model). It reads dbt's tables and writes the
    model file the processor loads, so it needs dbt's schema names and the serving bucket."""

    data_source: Literal["live", "replay"]
    model_namespace: str = Field(min_length=1)
    marts_namespace: str = Field(min_length=1)
    serving_bucket: str = Field(min_length=1)

    def banner(self) -> str:
        where = self.aws_endpoint_url or f"AWS {self.aws_region}"
        return (
            f"[publish-model] APP_ENV={self.app_env} source={self.data_source} | catalog={self.catalog_label()} "
            f"reads {self.model_namespace}.segment_times + {self.marts_namespace}.dim_station_sequences/dim_stops | "
            f"writes s3://{self.serving_bucket}/model/ @ {where}"
        )


class MarkRunSettings(BaseSettings):
    """processor.mark_run: records a nightly job's outcome in pipeline_status (for live/health.json)."""

    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore")

    app_env: Literal["dev", "hybrid", "prod"]
    aws_region: str = Field(min_length=1)
    aws_endpoint_url: str | None = None
    status_table_name: str = Field(min_length=1)

    def banner(self) -> str:
        where = self.aws_endpoint_url or f"AWS {self.aws_region}"
        return f"[mark-run] APP_ENV={self.app_env} | writes {self.status_table_name} @ {where}"


class StatsSettings(LakeSettings):
    """processor.publish_stats: reads dbt's stats_* tables and writes the dashboard's stats/*.json."""

    data_source: Literal["live", "replay"]
    marts_namespace: str = Field(min_length=1)
    serving_bucket: str = Field(min_length=1)

    def banner(self) -> str:
        where = self.aws_endpoint_url or f"AWS {self.aws_region}"
        return (
            f"[publish-stats] APP_ENV={self.app_env} source={self.data_source} | catalog={self.catalog_label()} "
            f"reads {self.marts_namespace}.stats_* | writes s3://{self.serving_bucket}/stats/ @ {where}"
        )


class QueryEngineSettings(LakeSettings):
    """Which query engine runs SQL on the lake (QUERY_ENGINE, one of the two environment switches) and how to
    reach it. Only the chosen engine's settings are required."""

    query_engine: Literal["trino", "athena"]
    trino_host: str | None = None
    trino_port: int | None = Field(default=None, gt=0, le=65535)
    trino_catalog: str | None = None
    athena_workgroup: str | None = None
    athena_results_s3: str | None = None

    @model_validator(mode="after")
    def _engine_settings(self) -> QueryEngineSettings:
        need = (
            {"TRINO_HOST": self.trino_host, "TRINO_PORT": self.trino_port, "TRINO_CATALOG": self.trino_catalog}
            if self.query_engine == "trino"
            else {"ATHENA_WORKGROUP": self.athena_workgroup}
        )
        missing = [k for k, v in need.items() if not v]
        if missing:
            raise ValueError(f"QUERY_ENGINE={self.query_engine} needs {', '.join(missing)}")
        return self

    def engine_label(self) -> str:
        if self.query_engine == "trino":
            return f"trino({self.trino_host}:{self.trino_port}/{self.trino_catalog})"
        return f"athena(workgroup={self.athena_workgroup})"


class MaintainSettings(QueryEngineSettings):
    """processor.maintain: compacts every lake table and expires its old snapshots (iceberg_maintenance DAG)."""

    iceberg_namespace: str = Field(min_length=1)  # raw
    ref_namespace: str = Field(min_length=1)
    staging_namespace: str = Field(min_length=1)
    marts_namespace: str = Field(min_length=1)
    model_namespace: str = Field(min_length=1)
    # How much history (time travel, undo) each table keeps. Trino refuses less than 7 days unless its
    # catalog is told otherwise, and a week covers every backfill we'd want to check against.
    iceberg_snapshot_retention_days: int = Field(ge=7, le=90)

    def namespaces(self) -> list[str]:
        names = [
            self.iceberg_namespace,
            self.ref_namespace,
            self.staging_namespace,
            self.marts_namespace,
            self.model_namespace,
        ]
        return list(dict.fromkeys(names))  # in order, once each

    def banner(self) -> str:
        return (
            f"[maintain] APP_ENV={self.app_env} | engine={self.engine_label()} catalog={self.catalog_label()} | "
            f"schemas {','.join(self.namespaces())} | keep {self.iceberg_snapshot_retention_days} days of snapshots"
        )
