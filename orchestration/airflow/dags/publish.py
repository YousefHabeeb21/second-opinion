"""publish (PLAN.md C6.6): write the model file the live processor loads, after tonight's nightly build passed.

Starts when nightly_build marks NIGHTLY_BUILT, which it does only for tonight's run and only after every dbt
test passed. The event names the version that was tested, and exactly that one is published (`--version`):
dbt writes the model table before its tests run, so a version that failed them is still in the table and must
never be picked by the newest-version rule. The same command as `make model-publish` otherwise, with every
publish rule still applied (C5). The processor picks the new model up at its next pointer check.
Step 3 adds stats/*.json here.
"""

from __future__ import annotations

from airflow.providers.standard.operators.bash import BashOperator
from airflow.sdk import DAG

from include.tasks import DEFAULT_ARGS, MACROS, NIGHTLY_BUILT, START, processor_module

with DAG(
    dag_id="publish",
    description="Publish the model version tonight's build tested to s3://SERVING_BUCKET/model/",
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
