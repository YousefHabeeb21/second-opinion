-- CTA's schedule-only countdowns (isSch: the clock icon, no live train behind it), scored separately
-- (docs/design.md C4). A "ghost" is one no real train matched: no passage of that run on that platform from the
-- poll until truth_window_minutes after the time CTA gave (matched per platform: a Loop train's two visits
-- are different platforms, C5). Incremental by service day and source, like fct_prediction_pairs.
{{ config(
    materialized='incremental',
    incremental_strategy='append',
    on_schema_change='fail',
    partitioned_by=['service_date'],
    properties={'partitioning': "ARRAY['service_date']"},
    pre_hook="{% if is_incremental() %}delete from {{ this }} where source = '{{ data_source() }}' and service_date >= date '{{ score_from() }}'{% endif %}"
) }}

{%- set read_from = "with_timezone(timestamp '" ~ score_from() ~ " 00:00:00', " ~ cta_timezone() ~ ")" if is_incremental() else none %}

with scheduled as (
    select
        event_id,
        route,
        run_number,
        station_id,
        stop_id,
        polled_at,
        arrival_at as cta_eta,
        cast(polled_at at time zone {{ cta_timezone() }} as date) as service_date
    from {{ ref('stg_cta_predictions') }}
    where is_scheduled
        and arrival_at < {{ build_timestamp() }} - interval '{{ var("truth_wait_minutes") }}' minute
        {% if read_from %}
        and predicted_at >= {{ read_from }} - interval '1' hour
        and polled_at >= {{ read_from }}
        {% endif %}
),

matched as (
    select
        scheduled.event_id,
        min(truth.passed_at) as actual_at
    from scheduled
    inner join {{ ref('int_prediction_truth') }} as truth
        on truth.route = scheduled.route
        and truth.run_number = scheduled.run_number
        and truth.stop_id = scheduled.stop_id
        and truth.passed_at >= scheduled.polled_at - interval '{{ var("truth_early_seconds") }}' second
        and truth.passed_at <= scheduled.cta_eta + interval '{{ var("truth_window_minutes") }}' minute
    {% if read_from %}
    where truth.passed_at >= {{ read_from }} - interval '{{ var("truth_early_seconds") }}' second
        and truth.last_seen_at >= {{ read_from }} - interval '1' hour
    {% endif %}
    group by scheduled.event_id
)

select
    {{ "'" ~ data_source() ~ "'" }} as source,
    scheduled.service_date,
    scheduled.route,
    scheduled.station_id,
    scheduled.stop_id,
    scheduled.run_number,
    scheduled.event_id as cta_event_id,
    scheduled.polled_at,
    scheduled.cta_eta,
    matched.actual_at,
    matched.actual_at is null as is_ghost,
    cast(date_diff('millisecond', matched.actual_at, scheduled.cta_eta) as double) / 1000 as cta_error_s
from scheduled
left join matched on matched.event_id = scheduled.event_id
