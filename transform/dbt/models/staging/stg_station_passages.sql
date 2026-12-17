-- Every detected station passage, once each, from the current DATA_SOURCE only (live on the real-data machine): the "truth" (docs/design.md C4).
-- passed_at is the midpoint of the two CTA readings either side of the passage, +/- uncertainty_s.
with source as (
    select * from {{ source('raw', 'station_passages') }}
    where {{ is_current_source() }}
),

ranked as (
    select
        *,
        -- event_id = hash(source|route|run|station|passed_at): the same groups, and a filter on passed_at can reach the scan.
        row_number() over (partition by route, run_number, station_id, passed_at order by detected_at, first_gone_at) as copy_number
    from source
)

select
    event_id,
    route,
    run_number,
    direction_code,
    station_id,
    station_name,
    passed_at,
    uncertainty_s,
    last_seen_at,
    first_gone_at,
    detected_at
from ranked
where copy_number = 1
