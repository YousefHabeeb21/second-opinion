-- Second Opinion's own ETAs, once each, from the current DATA_SOURCE only (docs/design.md C5, C7).
-- A repeat has the same event_id (the same poll processed twice, e.g. a processor restart re-reading
-- Kinesis). If the model changed in between, the copies differ: keep the newest write, which used the
-- model that was live when the processor caught up.
with source as (
    select * from {{ source('raw', 'model_predictions') }}
    where {{ is_current_source() }}
),

ranked as (
    select
        *,
        -- event_id = hash(source|route|run|stop_id|made_at) (C7): partitioning by those columns gives the same
        -- groups, and lets a time filter on made_at reach the table scan (skipping old files).
        row_number() over (partition by route, run_number, stop_id, made_at order by written_at desc) as copy_number
    from source
)

select
    event_id,
    made_at,
    reading_at,
    route,
    run_number,
    direction_code,
    station_id,
    stop_id,
    eta,
    model_version,
    from_station_id,
    from_passed_at,
    written_at
from ranked
where copy_number = 1
