-- Bias correction (docs/design.md C4). CTA predicts when a train *arrives*, but the truth is when it *passes*
-- (leaves), so dwell time makes CTA look early by about the same amount every time at a station. Each
-- predictor's median signed error per station, learned from the bias_days days BEFORE the day being
-- scored (never that day itself), is subtracted. Same rule for both predictors. The scoreboard applies it
-- only with at least min_bias_pairs earlier pairs (bias_pairs).
-- Each scored pair counts toward the bias of the bias_days days after it (unnest), so the work grows with
-- the data, not with days x data.
with history as (
    select source, service_date, station_id, cta_error_s, so_error_s
    from {{ ref('fct_prediction_pairs') }}
    where is_paired and has_truth and horizon_bucket is not null
)

select
    history.source,
    target.service_date,
    history.station_id,
    approx_percentile(history.cta_error_s, 0.5) as cta_bias_s,
    approx_percentile(history.so_error_s, 0.5) as so_bias_s,
    count(*) as bias_pairs
from history
cross join unnest(
    sequence(history.service_date + interval '1' day, history.service_date + interval '{{ var("bias_days") }}' day, interval '1' day)
) as target (service_date)
where target.service_date in (select distinct service_date from {{ ref('fct_prediction_pairs') }})
group by history.source, target.service_date, history.station_id
