"""Airflow's settings (docs/design.md B3, C8): validated at startup, with a one-line banner (docs/design.md B3).

The DAGs only pass these on to the jobs they run (dbt, processor.gtfs, ...), which validate their own
settings too. Run `python -m include.settings` to check them. Plain pydantic (a direct Airflow dependency)
reading the environment, so an Airflow upgrade can't break startup.
"""

from __future__ import annotations

import os
import sys
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

# CTA runs on Chicago time; service days and schedules follow it (same value as processor.modelfile.CTA_TZ).
CTA_TZ = "America/Chicago"

# dbt's target must use the same engine as everything else that reads the lake (docs/design.md B3).
ENGINE_FOR_TARGET = {"dev": "trino", "prod": "athena"}


class Settings(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    app_env: Literal["dev", "hybrid", "prod"]
    data_source: Literal["live", "replay"]
    aws_region: str = Field(min_length=1)
    aws_endpoint_url: str | None = None
    serving_bucket: str = Field(min_length=1)
    catalog_type: Literal["rest", "glue"]
    query_engine: Literal["trino", "athena"]
    dbt_target: Literal["dev", "prod"]
    dbt_git_sha: str = "nogit"

    @model_validator(mode="after")
    def engine_matches_dbt_target(self) -> Settings:
        if ENGINE_FOR_TARGET[self.dbt_target] != self.query_engine:
            raise ValueError(
                f"DBT_TARGET={self.dbt_target} builds on {ENGINE_FOR_TARGET[self.dbt_target]}, "
                f"but QUERY_ENGINE={self.query_engine}"
            )
        return self

    @classmethod
    def from_env(cls) -> Settings:
        env = {k.lower(): v for k, v in os.environ.items() if v != ""}
        return cls.model_validate(env)

    def banner(self) -> str:
        where = self.aws_endpoint_url or f"AWS {self.aws_region}"
        return (
            f"[airflow] APP_ENV={self.app_env} | DATA_SOURCE={self.data_source} | AWS @ {where} | "
            f"catalog={self.catalog_type} | engine={self.query_engine} | dbt target={self.dbt_target} | "
            f"code={self.dbt_git_sha} | serving=s3://{self.serving_bucket}"
        )


def main() -> int:
    try:
        s = Settings.from_env()
    except ValidationError as e:
        print(f"[airflow] bad config: {e}", file=sys.stderr)
        return 2
    print(s.banner(), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
