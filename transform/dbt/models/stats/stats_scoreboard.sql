-- The published scoreboard (stats/scoreboard.json, docs/design.md C7), for the current DATA_SOURCE: each scope
-- (overall, line, station, horizon, line x horizon, model version, hour of day in Chicago) over the last 7 complete days and all time. Computed
-- from the pairs themselves (int_scored_pairs), so medians and p90s are real, never averages of averages.
-- A cell under min_cell_pairs has enough_pairs = false: the dashboard shows "not enough data".
with pairs as (
    select pairs.*, periods.period
    from {{ ref('int_scored_pairs') }} as pairs
    cross join unnest(array['last_7_days', 'all_time']) as periods (period)
    where pairs.source = '{{ data_source() }}'
        and pairs.service_date <= {{ stats_as_of() }}
        and (periods.period = 'all_time' or pairs.service_date > {{ stats_as_of() }} - interval '7' day)
)

-- grouping(...) has one bit per column, the last column lowest; a bit is 1 when that column is rolled up.
select
    {{ stats_as_of() }} as as_of,
    period,
    -- bits: route 16, station_id 8, horizon_bucket 4, model_version 2, hour_of_day 1 (31 = all rolled up)
    case grouping(route, station_id, horizon_bucket, model_version, hour_of_day)
        when 31 then 'overall'
        when 15 then 'line'
        when 23 then 'station'
        when 27 then 'horizon'
        when 11 then 'line_horizon'
        when 29 then 'model_version'
        when 30 then 'hour'
    end as scope,
    route,
    station_id,
    horizon_bucket,
    model_version,
    hour_of_day,  -- the Chicago hour CTA's countdown was read (P6: "when" each side wins)
    min(service_date) as from_date,
    max(service_date) as to_date,
    {{ scoreboard_metrics() }}
from pairs
group by grouping sets (
    (period),
    (period, route),
    (period, station_id),
    (period, horizon_bucket),
    (period, route, horizon_bucket),
    (period, model_version),  -- a new model mid-week: each version's share and result
    (period, hour_of_day)
)
