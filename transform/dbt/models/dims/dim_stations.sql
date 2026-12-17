-- One row per L station that the current timetable serves (docs/design.md C6.5).
-- station_id is the GTFS parent station, which is CTA's station ID ("mapid") in the live feed.
-- Stations no trip stops at (closed or not yet open) are left out.
with stations as (
    select
        stop_id as station_id,
        stop_name as station_name,
        stop_lat as lat,
        stop_lon as lon,
        wheelchair_boarding = 1 as is_accessible
    from {{ ref('stg_gtfs_stops') }}
    where location_type = 1  -- 1 = station (the parent); 0 = a platform within it
),

lines_served as (
    select
        station_id,
        array_join(array_sort(array_agg(distinct route)), ',') as routes,
        count(distinct route) as route_count
    from {{ ref('dim_station_sequences') }}
    group by station_id
)

select
    stations.station_id,
    stations.station_name,
    stations.lat,
    stations.lon,
    stations.is_accessible,
    lines_served.routes,       -- e.g. "Brn,G,Org,P,Pink" at Clark/Lake
    lines_served.route_count
from stations
inner join lines_served
    on stations.station_id = lines_served.station_id
