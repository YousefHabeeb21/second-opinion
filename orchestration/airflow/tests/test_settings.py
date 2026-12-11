from __future__ import annotations

import pytest

from include.settings import main

GOOD = {
    "APP_ENV": "dev",
    "DATA_SOURCE": "live",
    "AWS_REGION": "us-east-2",
    "AWS_ENDPOINT_URL": "http://floci:4566",
    "SERVING_BUCKET": "so-serving-dev",
    "CATALOG_TYPE": "rest",
    "QUERY_ENGINE": "trino",
    "DBT_TARGET": "dev",
}


def test_banner(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    for k, v in GOOD.items():
        monkeypatch.setenv(k, v)
    assert main() == 0
    out = capsys.readouterr().out
    assert out.startswith("[airflow] APP_ENV=dev | DATA_SOURCE=live") and "engine=trino" in out


def test_bad_query_engine_exits_2(monkeypatch: pytest.MonkeyPatch) -> None:
    for k, v in GOOD.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("QUERY_ENGINE", "postgres")
    assert main() == 2


def test_dbt_target_must_match_the_engine(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    for k, v in GOOD.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("DBT_TARGET", "prod")  # Athena, while QUERY_ENGINE=trino
    assert main() == 2
    assert "builds on athena" in capsys.readouterr().err


def test_missing_data_source_exits_2(monkeypatch: pytest.MonkeyPatch) -> None:
    for k, v in GOOD.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("DATA_SOURCE")
    assert main() == 2


def test_banner_shows_the_code_version(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    for k, v in GOOD.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("DBT_GIT_SHA", "abc1234-dirty")
    assert main() == 0
    assert "code=abc1234-dirty" in capsys.readouterr().out
