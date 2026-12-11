# Airflow (PLAN.md C6.6): runs the nightly jobs. One container, `airflow standalone` (scheduler, DAG
# processor, API server + UI, triggerer) with the LocalExecutor and a SQLite metadata database: enough for 4
# DAGs that run one after another, and the smallest footprint next to the real-data run.
#
# dbt and the processor's Python code each get their own virtualenv, so their pinned libraries never clash
# with Airflow's own (Airflow pins hundreds). Tasks call them with BashOperator, the same commands as the
# Makefile.
#
# The code (DAGs, dbt project, processor) is COPIED in, not mounted: what runs at night is exactly the commit
# the image was built from, stamped as DBT_GIT_SHA (with -dirty when transform/dbt had uncommitted changes),
# so every model_version names the SQL that built it. After changing a DAG or SQL: `make airflow` rebuilds.
# Everything lives under /opt/so, outside AIRFLOW_HOME (/opt/airflow, a volume for run history and logs),
# so a rebuild always replaces it.
ARG AIRFLOW_IMAGE=apache/airflow:3.3.2-python3.13

# Build stage: one of dbt's libraries (mmh3) has no prebuilt package for Python 3.13 yet, so it is compiled
# here, with a compiler that never reaches the final image.
FROM ${AIRFLOW_IMAGE} AS venvs
USER root
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends build-essential >/dev/null && rm -rf /var/lib/apt/lists/* \
 && mkdir -p /opt/so/venvs && chown airflow /opt/so/venvs
USER airflow
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
COPY --from=dbt requirements.txt /tmp/dbt-requirements.txt
RUN python -m venv /opt/so/venvs/dbt && /opt/so/venvs/dbt/bin/pip install -q -r /tmp/dbt-requirements.txt
COPY --from=processor requirements.txt /tmp/processor-requirements.txt
RUN python -m venv /opt/so/venvs/processor && /opt/so/venvs/processor/bin/pip install -q -r /tmp/processor-requirements.txt

FROM ${AIRFLOW_IMAGE} AS runtime
COPY --from=venvs /opt/so/venvs /opt/so/venvs
COPY --from=dbt --exclude=target --exclude=logs --exclude=dbt_packages . /opt/so/dbt
COPY --from=processor src /opt/so/processor
COPY pyproject.toml /opt/so/airflow/pyproject.toml
COPY dags /opt/so/airflow/dags
COPY include /opt/so/airflow/include
ARG DBT_GIT_SHA=nogit

# Where tasks find things inside the container (docker-compose mounts the code at these paths).
ENV DBT_GIT_SHA=${DBT_GIT_SHA} \
    SO_DBT=/opt/so/venvs/dbt/bin/dbt \
    SO_PYTHON=/opt/so/venvs/processor/bin/python \
    DBT_PROJECT_DIR=/opt/so/dbt DBT_PROFILES_DIR=/opt/so/dbt \
    DBT_TARGET_PATH=/tmp/dbt/target DBT_LOG_PATH=/tmp/dbt/logs DBT_SEND_ANONYMOUS_USAGE_STATS=false \
    PYTHONPATH=/opt/so/airflow
COPY --chmod=755 entrypoint.sh /opt/so/entrypoint.sh
HEALTHCHECK --interval=30s --timeout=5s --start-period=120s \
  CMD curl -fsS http://127.0.0.1:8080/api/v2/monitor/health || exit 1
ENTRYPOINT ["/opt/so/entrypoint.sh"]

# Test stage: lint and DAG tests (make test-airflow, and CI).
FROM runtime AS test
RUN pip install -q ruff==0.17.6 pytest==9.2.0
COPY tests /opt/so/airflow/tests
WORKDIR /opt/so/airflow
ENTRYPOINT []
ENV RUFF_NO_CACHE=true
CMD ["bash", "-c", "ruff check . && ruff format --check . && pytest -q -p no:cacheprovider"]
