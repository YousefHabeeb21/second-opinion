-- The head-to-head, one row per CTA prediction (docs/design.md C4): what CTA said, what Second Opinion said at
-- the same moment, and when the train actually came.
--   pairing: our latest prediction for the same train and platform made at or before CTA's poll, and
--            no more than pairing_window_seconds earlier. Both are judged on what they said at that moment.
--   truth:   the first passage of that train at that platform from truth_early_seconds before the poll
--            (a train at the platform as CTA polls) up to truth_window_minutes after.
-- CTA's schedule-only predictions (no live train behind them) are not here: fct_schedule_only_predictions.
-- Rebuilt for the last score_days service days (or back to the last day scored) on every build; a day is
-- scored only up to truth_wait_minutes ago, so every prediction kept has had time to come true.
-- Holds both sources side by side (a `source` column): a build only deletes and rebuilds its own DATA_SOURCE's
-- days, so a replay build on the live machine never touches live results.
-- The delete and the insert are two statements: if the insert fails, those days are empty until the next
-- successful build (which rebuilds them).
{{ config(
    materialized='incremental',
    incremental_strategy='append',
    on_schema_change='fail',
    partitioned_by=['service_date'],
    properties={'partitioning': "ARRAY['service_date']"},
    pre_hook="{% if is_incremental() %}delete from {{ this }} where source = '{{ data_source() }}' and service_date >= date '{{ score_from() }}'{% endif %}"
) }}

{%- set read_from = "with_timezone(timestamp '" ~ score_from() ~ " 00:00:00', " ~ cta_timezone() ~ ")" if is_incremental() else none %}

with cta as (
    select
        event_id as cta_event_id,
        route,
        run_number,
        station_id,
        stop_id,
        polled_at,
        arrival_at as cta_eta,
        is_delayed as cta_is_delayed,
        cast(polled_at at time zone {{ cta_timezone() }} as date) as service_date,
        -- 60 s buckets for the pairing join: ours is within 20 s before the poll, so in this bucket or the one before
        cast(floor(to_unixtime(polled_at) / 60) as bigint) as minute_bucket
    from {{ ref('stg_cta_predictions') }}
    where not is_scheduled
        and polled_at < {{ build_timestamp() }} - interval '{{ var("truth_wait_minutes") }}' minute
        {% if read_from %}
        and predicted_at >= {{ read_from }} - interval '1' hour  -- lets the time filter reach the scan (CTA's reading time is just before the poll)
        and polled_at >= {{ read_from }}
        {% endif %}
),

so as (
    select
        event_id,
        route,
        run_number,
        stop_id,
        made_at,
        eta,
        model_version,
        cast(floor(to_unixtime(made_at) / 60) as bigint) as minute_bucket
    from {{ ref('stg_model_predictions') }}
    {% if read_from %}
    where made_at >= {{ read_from }} - interval '{{ var("pairing_window_seconds") }}' second
    {% endif %}
),

ours as (
    select
        cta.cta_event_id,
        so.eta as so_eta,
        so.made_at as so_made_at,
        so.model_version,
        row_number() over (partition by cta.cta_event_id order by so.made_at desc, so.event_id) as pick
    from cta
    cross join unnest(array[cta.minute_bucket, cta.minute_bucket - 1]) as b (minute_bucket)
    inner join so
        on so.minute_bucket = b.minute_bucket
        and so.route = cta.route
        and so.run_number = cta.run_number
        and so.stop_id = cta.stop_id
        and so.made_at <= cta.polled_at
        and so.made_at > cta.polled_at - interval '{{ var("pairing_window_seconds") }}' second
),

truth as (
    select
        cta.cta_event_id,
        t.passage_id,
        t.passed_at as actual_at,
        t.uncertainty_s,
        row_number() over (partition by cta.cta_event_id order by t.passed_at, t.passage_id) as pick
    from cta
    inner join {{ ref('int_prediction_truth') }} as t
        on t.route = cta.route
        and t.run_number = cta.run_number
        and t.stop_id = cta.stop_id
        and t.passed_at >= cta.polled_at - interval '{{ var("truth_early_seconds") }}' second
        and t.passed_at <= cta.polled_at + interval '{{ var("truth_window_minutes") }}' minute
    {% if read_from %}
    where t.passed_at >= {{ read_from }} - interval '{{ var("truth_early_seconds") }}' second
        -- last_seen_at is the reading's own time, so this bound reaches the positions scan too (the view joins on it)
        and t.last_seen_at >= {{ read_from }} - interval '1' hour
    {% endif %}
),

joined as (
    select
        cta.*,
        ours.so_eta,
        ours.so_made_at,
        ours.model_version,
        truth.passage_id,
        truth.actual_at,
        truth.uncertainty_s
    from cta
    left join ours on ours.cta_event_id = cta.cta_event_id and ours.pick = 1
    left join truth on truth.cta_event_id = cta.cta_event_id and truth.pick = 1
),

scored as (
    select
        *,
        -- A train already at the platform as CTA polls (passed up to truth_early_seconds before) is horizon 0.
        greatest(cast(date_diff('millisecond', polled_at, actual_at) as double) / 1000, 0) as horizon_s,
        cast(date_diff('millisecond', actual_at, cta_eta) as double) / 1000 as cta_error_s,  -- + = said later than it came
        cast(date_diff('millisecond', actual_at, so_eta) as double) / 1000 as so_error_s
    from joined
)

select
    {{ "'" ~ data_source() ~ "'" }} as source,
    service_date,
    route,
    station_id,
    stop_id,
    run_number,
    cta_event_id,
    polled_at,
    hour(polled_at at time zone {{ cta_timezone() }}) as hour_of_day,
    cta_eta,
    cta_is_delayed,
    so_eta,
    so_made_at,
    model_version,
    passage_id,
    actual_at,
    uncertainty_s,
    horizon_s,
    case
        when horizon_s < 120 then '0-2'
        when horizon_s < 300 then '2-5'
        when horizon_s < 600 then '5-10'
        when horizon_s <= {{ var('horizon_max_minutes') }} * 60 then '10-15'
    end as horizon_bucket,
    cta_error_s,
    so_error_s,
    so_eta is not null as is_paired,
    actual_at is not null as has_truth
from scored
