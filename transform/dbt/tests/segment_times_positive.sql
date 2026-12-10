{{ config(severity='warn') }}
-- A travel time of 0 s or less would make an ETA jump. Warns only: it can come from a timetable with the
-- same minute at two stations, and P4 clamps the first segment to at least 15 s anyway.
select model_version, route, from_station_id, to_station_id, day_type, hour_of_day, p50_s, fallback_level
from {{ ref('model_segment_times') }}
where p50_s <= 0
