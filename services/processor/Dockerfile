# Base: dependencies only, so code changes don't reinstall them.
FROM python:3.13-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

# Test stage: lint, type-check and unit tests (make test-py, and CI).
FROM base AS test
COPY requirements-dev.txt .
RUN pip install -r requirements-dev.txt
COPY pyproject.toml .
COPY src ./src
COPY tests ./tests
CMD ["sh", "-c", "ruff check . && ruff format --check . && mypy src tests && pytest -q"]

# Runtime: just the code, as a non-root user.
FROM base AS runtime
COPY src ./src
ENV PYTHONPATH=/app/src
RUN useradd --uid 10001 --no-create-home app
USER app
EXPOSE 8082
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s \
  CMD python -c "import os,urllib.request,sys; urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"HEALTH_PORT\"]}/healthz', timeout=3)" || exit 1
CMD ["python", "-m", "processor.main"]
