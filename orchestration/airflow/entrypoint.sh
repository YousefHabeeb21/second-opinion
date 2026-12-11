#!/usr/bin/env bash
# Check the settings first (one-line banner, or exit with the problem), then start Airflow.
set -euo pipefail
python -m include.settings
exec airflow standalone
