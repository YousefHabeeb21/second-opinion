-- docs/design.md C4: only predictions made at most horizon_max_minutes before the train came are scored.
select cta_event_id, horizon_s
from {{ ref('fct_prediction_pairs') }}
where horizon_bucket is not null
    and (horizon_s < 0 or horizon_s > {{ var('horizon_max_minutes') }} * 60)
