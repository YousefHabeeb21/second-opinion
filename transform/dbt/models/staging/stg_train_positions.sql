-- Every train reading, once each, from the current DATA_SOURCE only (live on the real-data machine).
-- Repeats happen (the same CTA reading seen by two polls, retries, a processor restart that re-reads
-- its last minute), and they all share an event_id. We keep the copy from the *earliest poll*: the first
-- time CTA reported it, not the first copy that reached the lake (a redrive can deliver an old poll late).
with source as (
    select * from {{ source('raw', 'train_positions') }}
    where {{ is_current_source() }}
),

ranked as (
    select
        *,
        -- event_id = hash(route|run|predicted_at) (C7): the same groups, and a filter on predicted_at can reach the scan.
        row_number() over (partition by route, run_number, predicted_at order by polled_at, ingested_at) as copy_number
    from source
)

select
    event_id,
    polled_at,
    predicted_at,
    route,
    run_number,
    direction_code,
    next_station_id,
    next_stop_id,
    next_station_name,
    destination_stop_id,
    destination_name,
    arrival_at,
    is_approaching,
    is_delayed,
    lat,
    lon,
    heading,
    ingested_at
from ranked
where copy_number = 1
