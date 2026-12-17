-- One row per platform (GTFS stop) of an L station the current timetable serves, with its station.
-- The live feed names a train's destination by platform (destination_stop_id, e.g. 30173 = Howard's
-- platform); the processor maps it to the station to pick which route the train follows (docs/design.md C5).
select
    platforms.stop_id,
    platforms.parent_station as station_id
from {{ ref('stg_gtfs_stops') }} as platforms
inner join {{ ref('dim_stations') }} as stations
    on platforms.parent_station = stations.station_id
where platforms.location_type = 0  -- 0 = a platform within a station
