{#
  Model v1 (docs/design.md C5): how long each stretch of track takes, by day type and hour, learned from
  the last 28 days of real traversals. One new version per build; old versions are kept, so every
  prediction can be traced to the exact model that made it.
  Rebuilding the same day replaces that day's version: the pre-hook deletes it, then the new rows are
  appended (a merge alone would keep rows for segments that have since left the timetable).
#}
{{
    config(
        materialized='incremental',
        incremental_strategy='append',
        pre_hook="{% if is_incremental() %}delete from {{ this }} where model_version = '{{ model_version() }}'{% endif %}",
        alias='segment_times',
        on_schema_change='fail',
        partitioned_by=['model_version'],
        properties={'partitioning': "ARRAY['model_version']"}
    )
}}
{#- partitioned_by is dbt-athena's setting and properties is dbt-trino's; each adapter ignores the other's. -#}

{%- set model_date = model_date() -%}
{%- set window_days = var('model_window_days') -%}
{%- set min_samples = var('min_segment_samples') %}

with recent as (
    -- The trailing window, ending the day BEFORE model_date: no look-ahead.
    select *
    from {{ ref('int_segment_traversals') }}
    where service_date >= date '{{ model_date }}' - interval '{{ window_days }}' day
        and service_date < date '{{ model_date }}'
        -- and arrived before the build day too (a 23:55 departure can arrive after midnight)
        and cast(to_passed_at at time zone {{ cta_timezone() }} as date) < date '{{ model_date }}'
        and travel_s > 0
        and travel_s <= {{ var('max_segment_seconds') }}  -- over 30 min: a train held out of service, not travel
),

cutoffs as (
    select route, from_station_id, to_station_id, approx_percentile(travel_s, 0.99) as p99_s
    from recent
    group by route, from_station_id, to_station_id
),

clean as (
    -- Drop each segment's slowest 1%: one stuck train shouldn't move the p80.
    select recent.*, recent.hour_of_day / 3 as hour_block  -- 0 = midnight-3 a.m., ..., 7 = 9 p.m.-midnight
    from recent
    inner join cutoffs
        on recent.route = cutoffs.route
        and recent.from_station_id = cutoffs.from_station_id
        and recent.to_station_id = cutoffs.to_station_id
    where recent.travel_s <= cutoffs.p99_s
),

{% set levels = {
    'by_hour': ['day_type', 'hour_of_day'],
    'by_block': ['day_type', 'hour_block'],
    'by_day_type': ['day_type'],
    'by_segment': [],
} %}
{% for name, keys in levels.items() %}
{{ name }} as (
    select
        route, from_station_id, to_station_id,
        {% for k in keys %}{{ k }}, {% endfor %}
        approx_percentile(travel_s, 0.5) as p50_s,
        approx_percentile(travel_s, 0.8) as p80_s,
        count(*) as n
    from clean
    group by route, from_station_id, to_station_id{% for k in keys %}, {{ k }}{% endfor %}
),
{% endfor %}

segments as (
    -- Every step in the timetable, including ones with no traversals yet (they fall back to the schedule).
    -- scheduled time weighted by how many trips run each pattern
    select route, station_id as from_station_id, next_station_id as to_station_id,
        cast(approx_percentile(scheduled_s_to_next, trip_count, 0.5) as double) as scheduled_s
    from {{ ref('dim_station_sequences') }}
    where next_station_id is not null
    group by route, station_id, next_station_id
),

grid as (
    select segments.*, day_types.day_type, hours.hour_of_day, hours.hour_of_day / 3 as hour_block
    from segments
    cross join (values 'weekday', 'saturday', 'sunday') as day_types (day_type)
    cross join unnest(sequence(0, 23)) as hours (hour_of_day)
),

picked as (
    -- The most specific level with enough samples: hour -> 3-hour block -> day type -> all -> schedule.
    select
        grid.route,
        grid.from_station_id,
        grid.to_station_id,
        grid.day_type,
        grid.hour_of_day,
        grid.scheduled_s,
        case
            when h.n >= {{ min_samples }} then 'hour'
            when b.n >= {{ min_samples }} then 'hour_block'
            when d.n >= {{ min_samples }} then 'day_type'
            when s.n >= {{ min_samples }} then 'segment'
            else 'schedule'
        end as fallback_level,
        h.p50_s as h_p50, h.p80_s as h_p80, h.n as h_n,
        b.p50_s as b_p50, b.p80_s as b_p80, b.n as b_n,
        d.p50_s as d_p50, d.p80_s as d_p80, d.n as d_n,
        s.p50_s as s_p50, s.p80_s as s_p80, s.n as s_n
    from grid
    left join by_hour as h
        on grid.route = h.route and grid.from_station_id = h.from_station_id and grid.to_station_id = h.to_station_id
        and grid.day_type = h.day_type and grid.hour_of_day = h.hour_of_day
    left join by_block as b
        on grid.route = b.route and grid.from_station_id = b.from_station_id and grid.to_station_id = b.to_station_id
        and grid.day_type = b.day_type and grid.hour_block = b.hour_block
    left join by_day_type as d
        on grid.route = d.route and grid.from_station_id = d.from_station_id and grid.to_station_id = d.to_station_id
        and grid.day_type = d.day_type
    left join by_segment as s
        on grid.route = s.route and grid.from_station_id = s.from_station_id and grid.to_station_id = s.to_station_id
)

select
    '{{ model_version() }}' as model_version,
    date '{{ model_date }}' as model_date,
    route,
    from_station_id,
    to_station_id,
    day_type,
    hour_of_day,
    case fallback_level
        when 'hour' then h_p50 when 'hour_block' then b_p50 when 'day_type' then d_p50
        when 'segment' then s_p50 else scheduled_s
    end as p50_s,
    case fallback_level
        when 'hour' then h_p80 when 'hour_block' then b_p80 when 'day_type' then d_p80
        when 'segment' then s_p80
    end as p80_s,  -- null when falling back to the schedule: there is no spread to report
    case fallback_level
        when 'hour' then h_n when 'hour_block' then b_n when 'day_type' then d_n
        when 'segment' then s_n else 0
    end as n,      -- traversals behind this row's numbers
    fallback_level,
    {{ build_timestamp() }} as built_at
from picked
