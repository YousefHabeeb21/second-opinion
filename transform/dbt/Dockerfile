# dbt runs as a one-shot tool container (make dbt ARGS="..."), like terraform and awscli.
# Python 3.12: one of dbt's dependencies (mmh3) has no prebuilt wheel for 3.13 yet.
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DBT_PROFILES_DIR=/dbt DBT_SEND_ANONYMOUS_USAGE_STATS=false \
    DBT_TARGET_PATH=/tmp/dbt/target DBT_LOG_PATH=/tmp/dbt/logs
# Build output and logs go inside the container, not into the mounted project folder: the container's user
# can't always write there (on a Linux host the folder belongs to your own user id).
COPY requirements.txt /tmp/requirements.txt
RUN pip install -r /tmp/requirements.txt
# The project itself is mounted at /dbt by docker-compose, so SQL edits need no rebuild.
WORKDIR /dbt
RUN useradd --uid 10001 --no-create-home dbt
USER dbt
ENTRYPOINT ["dbt"]
