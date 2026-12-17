-- Every time a train went from one station to the next, and how long it took (docs/design.md C5).
-- Built from consecutive passages of the same run. Rebuilt whole each night: fine at v1's size; make it
-- incremental by service day if it ever gets slow. A pair is kept only if it is a step in the
-- timetable's station order (dim_station_sequences), which drops:
--   * a missed station in between (A -> C): two segments' time in one, so not one segment's time
--   * a turnaround (87th -> 95th -> 87th shows up as 87th -> 87th)
--   * feed quirks (Pink: LaSalle reported before Harold Washington Library)
--   * a run number reused hours later somewhere else
with passages as (
    select
        event_id,
        route,
        run_number,
        station_id,
        passed_at,
        uncertainty_s,
        lead(station_id) over (partition by route, run_number order by passed_at, event_id) as next_station_id,
        lead(passed_at) over (partition by route, run_number order by passed_at, event_id) as next_passed_at,
        lead(uncertainty_s) over (partition by route, run_number order by passed_at, event_id) as next_uncertainty_s
    from {{ ref('stg_station_passages') }}
),

steps as (
    select distinct route, station_id, next_station_id
    from {{ ref('dim_station_sequences') }}
    where next_station_id is not null
),

traversals as (
    select
        passages.event_id as traversal_id,  -- the starting passage's ID: one traversal per passage at most
        passages.route,
        passages.run_number,
        passages.station_id as from_station_id,
        passages.next_station_id as to_station_id,
        passages.passed_at as from_passed_at,
        passages.next_passed_at as to_passed_at,
        cast(date_diff('millisecond', passages.passed_at, passages.next_passed_at) as double) / 1000 as travel_s,
        -- each passage time is +/- its uncertainty, so the travel time is +/- their sum at worst
        passages.uncertainty_s + passages.next_uncertainty_s as travel_uncertainty_s,
        passages.passed_at at time zone {{ cta_timezone() }} as from_passed_local
    from passages
    inner join steps
        on passages.route = steps.route
        and passages.station_id = steps.station_id
        and passages.next_station_id = steps.next_station_id
)

select
    traversal_id,
    route,
    run_number,
    from_station_id,
    to_station_id,
    from_passed_at,
    to_passed_at,
    travel_s,
    travel_uncertainty_s,
    -- Chicago calendar date and hour the train left the first station. (A 1 a.m. Saturday trip counts as
    -- Saturday, not as Friday's late service: simple, and the hour already separates it.)
    cast(from_passed_local as date) as service_date,
    hour(from_passed_local) as hour_of_day,
    case day_of_week(from_passed_local)
        when 6 then 'saturday'
        when 7 then 'sunday'
        else 'weekday'
    end as day_type
from traversals
