"""Every setting the processor reads, validated once at startup (PLAN.md B3, C8).

pydantic-settings maps each field to the environment variable with the same name (upper case), converts
it to the declared type, and refuses to start with a list of every problem if anything is missing or wrong.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore")

    app_env: Literal["dev", "hybrid", "prod"]
    aws_region: str = Field(min_length=1)
    # Read by boto3 by itself. Also handed to pyiceberg's file layer, which doesn't read it (catalog.py).
    aws_endpoint_url: str | None = None

    cta_events_stream: str = Field(min_length=1)
    lake_bucket: str = Field(min_length=1)
    live_table_name: str = Field(min_length=1)
    status_table_name: str = Field(min_length=1)

    catalog_type: Literal["rest", "glue"]
    catalog_uri: str | None = None
    iceberg_namespace: str = Field(min_length=1)
    iceberg_commit_seconds: int = Field(gt=0)
    health_port: int = Field(gt=0, le=65535)

    @model_validator(mode="after")
    def _rest_needs_uri(self) -> Settings:
        if self.catalog_type == "rest" and not self.catalog_uri:
            raise ValueError("CATALOG_URI is required when CATALOG_TYPE=rest")
        return self

    def banner(self) -> str:
        where = self.aws_endpoint_url or f"AWS {self.aws_region}"
        catalog = f"{self.catalog_type}({self.catalog_uri})" if self.catalog_type == "rest" else "glue"
        return (
            f"[processor] APP_ENV={self.app_env} | stream={self.cta_events_stream} @ {where} | "
            f"lake=s3://{self.lake_bucket} | catalog={catalog} ns={self.iceberg_namespace} | "
            f"state={self.live_table_name} | commit every {self.iceberg_commit_seconds}s"
        )
