-- Every CTA countdown, once each, from the current DATA_SOURCE only (live on the real-data machine) (same dedupe as stg_train_positions:
-- keep the earliest poll, so pairing (docs/design.md C4) judges CTA at the moment it first said this).
-- This is the predictor we score against: "CTA said train <run> reaches <station> at <arrival_at>,
-- and it said so at <predicted_at>".
with source as (
    select * from {{ source('raw', 'cta_predictions') }}
    where {{ is_current_source() }}
),

ranked as (
    select
        *,
        -- event_id = hash(station|run|predicted_at|arrival_at) (C7): the same groups, and a filter on predicted_at
        -- can reach the scan.
        row_number() over (partition by station_id, run_number, predicted_at, arrival_at order by polled_at, ingested_at) as copy_number
    from source
)

select
    event_id,
    polled_at,
    predicted_at,
    station_id,
    stop_id,
    route,
    run_number,
    direction_code,
    destination_name,
    arrival_at,
    is_approaching,
    is_scheduled,
    is_delayed,
    is_fault,
    ingested_at
from ranked
where copy_number = 1
