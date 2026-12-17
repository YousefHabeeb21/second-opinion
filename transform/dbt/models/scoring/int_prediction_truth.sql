-- The truth both predictors are scored against (docs/design.md C4): every detected passage, with the platform it
-- happened on. CTA predicts each visit of a station separately by platform (a Loop round trip passes some
-- stations twice, on different platforms: C5 "Two visits"), so the truth must name the platform too.
-- The platform is the one the train reported heading to in its last reading before it passed
-- (the reading at last_seen_at, whose next station was this one).
{{ config(materialized='view') }}

select
    passages.event_id as passage_id,
    passages.route,
    passages.run_number,
    passages.station_id,
    positions.next_stop_id as stop_id,
    passages.passed_at,
    passages.last_seen_at,
    passages.uncertainty_s
from {{ ref('stg_station_passages') }} as passages
inner join {{ ref('stg_train_positions') }} as positions
    on positions.route = passages.route
    and positions.run_number = passages.run_number
    and positions.predicted_at = passages.last_seen_at
    and positions.next_station_id = passages.station_id
where positions.next_stop_id <> ''
