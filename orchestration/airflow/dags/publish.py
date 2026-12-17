"""publish (docs/design.md C6.6): write the model file the live processor loads, after tonight's nightly build passed.

Starts when nightly_build marks NIGHTLY_BUILT, which it does only for tonight's run and only after every dbt
test passed. The event names the version that was tested, and exactly that one is published (`--version`):
dbt writes the model table before its tests run, so a version that failed them is still in the table and must
never be picked by the newest-version rule. The same command as `make model-publish` otherwise, with every
publish rule still applied (C5). The processor picks the new model up at its next pointer check.
publish_stats, alongside: the dashboard's history files, stats/scoreboard.json and stats/stations.json, from
the stats_* tables tonight's build just made (the same command as `make stats-publish`).
"""

from __future__ import annotations

from airflow.providers.standard.operators.bash import BashOperator
from airflow.sdk import DAG

from include.tasks import DEFAULT_ARGS, MACROS, NIGHTLY_BUILT, START, processor_module

with DAG(
    dag_id="publish",
    description="Publish tonight's tested model (model/) and the dashboard's stats (stats/) to the serving bucket",
    schedule=NIGHTLY_BUILT,
    start_date=START,
    catchup=False,
    max_active_runs=1,
    default_args=DEFAULT_ARGS,
    user_defined_macros=MACROS,
    tags=["nightly", "publish"],
):
    BashOperator(
        task_id="publish_model",
        bash_command=processor_module(
            "processor.publish_model", "--version {{ version_under_test(triggering_asset_events) }}"
        ),
    )
    # Same check as the model: only stats from tonight's build, from committed SQL (stats_meta says which).
    BashOperator(
        task_id="publish_stats",
        bash_command=processor_module(
            "processor.publish_stats", "--version {{ version_under_test(triggering_asset_events) }}"
        ),
    )
