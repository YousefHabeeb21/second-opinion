-- How much of CTA's output could be scored, per day and line (docs/design.md C4 "Unpaired predictions are
-- counted and reported"). A low paired share means Second Opinion had nothing to say at that moment
-- (no model, a train with no known last passage, a timetable gap); a low truth share means passages
-- weren't detected (a train vanished from the feed).
select
    source,
    service_date,
    route,
    count(*) as cta_predictions,
    count_if(is_paired) as paired,
    count_if(has_truth) as with_truth,
    count_if(is_paired and has_truth and horizon_bucket is not null) as scored,
    -- CTA was judged but we had no answer: should stay small (the processor predicts past the scoring horizon)
    count_if(not is_paired and has_truth and horizon_bucket is not null) as unpaired_in_horizon,
    count_if(has_truth and horizon_bucket is null) as beyond_horizon
from {{ ref('fct_prediction_pairs') }}
group by source, service_date, route
