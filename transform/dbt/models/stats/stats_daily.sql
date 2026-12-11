-- One point per service day for the dashboard's history chart (stats/scoreboard.json "daily"), overall and per
-- line, for the last stats_daily_days complete days of the current DATA_SOURCE.
select
    {{ stats_as_of() }} as as_of,
    service_date,
    coalesce(route, '*') as route,  -- '*' = all lines
    {{ scoreboard_metrics() }}
from {{ ref('int_scored_pairs') }}
where source = '{{ data_source() }}'
    and service_date <= {{ stats_as_of() }}
    and service_date > {{ stats_as_of() }} - interval '{{ var("stats_daily_days") }}' day
group by grouping sets ((service_date), (service_date, route))
