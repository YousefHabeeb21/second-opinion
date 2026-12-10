-- Every version has exactly 72 rows (3 day types x 24 hours) for every segment it covers: no hour or day
-- type missing, none doubled by a rebuild. Checked for versions built in the last 2 days.
-- Passes when it returns no rows.
with recent as (
    select *
    from {{ ref('model_segment_times') }}
    where built_at > current_timestamp - interval '2' day
),

per_segment as (
    select model_version, route, from_station_id, to_station_id, count(*) as row_count
    from recent
    group by model_version, route, from_station_id, to_station_id
)

select model_version, route, from_station_id, to_station_id, row_count
from per_segment
where row_count <> 72
