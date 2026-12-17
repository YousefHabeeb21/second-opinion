-- The order trains visit stations, from the current GTFS timetable (docs/design.md C6.5).
-- One row per stop of each distinct "pattern": one exact list of stations that timetable trips follow.
-- Examples: Red Line Howard -> 95th; Brown Line Kimball -> Loop -> Kimball (the Loop lines run each trip
-- out and back as one round trip, so a station such as Merchandise Mart appears twice in one pattern).
-- Short-turn and express trips are patterns of their own; trip_count says how often each one runs.
--
-- There is no CTA direction code (trDr) here on purpose: the live feed flips it partway through Loop
-- trips (a Brown Line train is "5" up to Merchandise Mart and "1" from Washington/Wells), so the model
-- names a segment by its ordered station pair, which already says which way the train is going (docs/design.md C5).
with platform_stops as (
    select
        trips.route_id as route,
        trips.trip_id,
        stop_times.stop_sequence,
        stops.stop_id,  -- the platform, e.g. Merchandise Mart's inbound side
        -- A platform's parent station is CTA's station ID ("mapid"), the ID the live feed uses.
        coalesce(stops.parent_station, stops.stop_id) as station_id,
        stop_times.arrival_s,
        coalesce(stop_times.departure_s, stop_times.arrival_s) as departure_s
    from {{ ref('stg_gtfs_trips') }} as trips
    inner join {{ ref('stg_gtfs_stop_times') }} as stop_times
        on trips.trip_id = stop_times.trip_id
    inner join {{ ref('stg_gtfs_stops') }} as stops
        on stop_times.stop_id = stops.stop_id
),

trip_stops as (
    -- Two stops in a row at the same station (a platform change) count as one visit, so no step goes
    -- from a station to itself.
    select *
    from (
        select
            *,
            lag(station_id) over (partition by trip_id order by stop_sequence) as previous_station_id
        from platform_stops
    )
    where previous_station_id is null or previous_station_id <> station_id
),

trip_paths as (
    select
        route,
        trip_id,
        array_join(array_agg(station_id order by stop_sequence), '>') as station_path
    from trip_stops
    group by route, trip_id
),

patterns as (
    select
        route,
        station_path,
        -- Stable ID: the same stations in the same order get the same ID in every timetable version.
        substr(to_hex(sha256(to_utf8(route || ':' || station_path))), 1, 12) as pattern_id,
        -- First and last station, so a live train can be matched to a pattern by its destination (P4).
        split_part(station_path, '>', 1) as first_station_id,
        element_at(split(station_path, '>'), -1) as last_station_id,
        count(*) as trip_count
    from trip_paths
    group by route, station_path
),

stops_in_order as (
    select
        trip_stops.route,
        patterns.pattern_id,
        patterns.first_station_id,
        patterns.last_station_id,
        patterns.trip_count,
        row_number() over (partition by trip_stops.trip_id order by trip_stops.stop_sequence) as seq,
        trip_stops.station_id,
        trip_stops.stop_id,
        lead(trip_stops.station_id) over (partition by trip_stops.trip_id order by trip_stops.stop_sequence) as next_station_id,
        lead(trip_stops.arrival_s) over (partition by trip_stops.trip_id order by trip_stops.stop_sequence)
            - trip_stops.departure_s as scheduled_s_to_next
    from trip_stops
    inner join trip_paths
        on trip_stops.trip_id = trip_paths.trip_id
    inner join patterns
        on trip_paths.route = patterns.route
        and trip_paths.station_path = patterns.station_path
)

select
    route,
    pattern_id,
    seq,
    station_id,
    next_station_id,  -- null at the pattern's last stop
    -- One of the pattern's platforms at this stop (trips on the same pattern nearly always use the same
    -- one). The live feed's next_stop_id is a platform, which tells the two Loop visits of a station apart.
    min(stop_id) as stop_id,
    -- Approximate median of the timetable seconds to the next station across the pattern's trips. A
    -- reference value only: the model learns real travel times from passages (step 4).
    cast(approx_percentile(scheduled_s_to_next, 0.5) as integer) as scheduled_s_to_next,
    first_station_id,
    last_station_id,
    trip_count
from stops_in_order
group by route, pattern_id, seq, station_id, next_station_id, first_station_id, last_station_id, trip_count
