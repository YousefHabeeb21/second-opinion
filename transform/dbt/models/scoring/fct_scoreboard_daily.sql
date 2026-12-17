-- The scoreboard (docs/design.md C4), per source (live or replay, never mixed), service day, line, station, hour,
-- horizon and model version. Rows and their bias correction come from int_scored_pairs; the numbers from the
-- scoreboard_metrics macro (the same in the stats_* roll-ups).
-- Counts, wins and error sums can be added up across cells (overall, by line, ...). p90 and median bias can't:
-- recompute those from int_scored_pairs (the stats_* models do).
select
    source,
    service_date,
    route,
    station_id,
    hour_of_day,
    horizon_bucket,
    model_version,
    {{ scoreboard_metrics() }}
from {{ ref('int_scored_pairs') }}
group by source, service_date, route, station_id, hour_of_day, horizon_bucket, model_version
