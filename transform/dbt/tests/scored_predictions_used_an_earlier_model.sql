-- docs/design.md C5 "No look-ahead": every scored prediction of ours came from a model dated on or before its day
-- (model_version starts with the model's date, e.g. 2026-12-11-3f9c2ab).
select cta_event_id, service_date, model_version
from {{ ref('fct_prediction_pairs') }}
where is_paired
    and cast(substr(model_version, 1, 10) as date) > service_date
