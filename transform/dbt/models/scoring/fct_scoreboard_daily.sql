-- The scoreboard (PLAN.md C4), per source (live or replay, never mixed), service day, line, station, hour, horizon and model version.
-- Only paired predictions with a known arrival, within the horizon. Errors are bias-corrected (int_station_bias,
-- when a station has at least min_bias_pairs earlier pairs) for the headline; raw ones are kept too.
-- Counts, wins and error sums are stored next to the rates, so a dashboard or the P5 publish step can add cells
-- up (overall, by line, ...) without averaging averages. p90 and median bias can't be added up: recompute those
-- from fct_prediction_pairs for a roll-up.
-- Honesty rule: enough_pairs is false under min_cell_pairs; such a cell is shown as "not enough data".
with pairs as (
    select
        pairs.*,
        coalesce(bias.cta_bias_s, 0) as cta_bias_s,
        coalesce(bias.so_bias_s, 0) as so_bias_s,
        bias.station_id is not null as is_bias_corrected
    from {{ ref('fct_prediction_pairs') }} as pairs
    left join {{ ref('int_station_bias') }} as bias
        on bias.source = pairs.source
        and bias.service_date = pairs.service_date
        and bias.station_id = pairs.station_id
        and bias.bias_pairs >= {{ var('min_bias_pairs') }}  -- too few earlier pairs: no correction
    where pairs.is_paired and pairs.has_truth and pairs.horizon_bucket is not null
),

errors as (
    select
        *,
        cta_error_s - cta_bias_s as cta_adj_s,
        so_error_s - so_bias_s as so_adj_s
    from pairs
),

outcomes as (
    select
        *,
        case
            when abs(abs(so_adj_s) - abs(cta_adj_s)) <= {{ var('tie_seconds') }} then 'tie'
            when abs(so_adj_s) < abs(cta_adj_s) then 'so'
            else 'cta'
        end as winner
    from errors
)

select
    source,
    service_date,
    route,
    station_id,
    hour_of_day,
    horizon_bucket,
    model_version,
    count(*) as pairs,
    count(*) >= {{ var('min_cell_pairs') }} as enough_pairs,
    count_if(is_bias_corrected) as bias_corrected_pairs,
    -- head-to-head (bias-corrected)
    count_if(winner = 'so') as so_wins,
    count_if(winner = 'cta') as cta_wins,
    count_if(winner = 'tie') as ties,
    cast(count_if(winner = 'so') as double) / count(*) as so_win_rate,
    -- mean absolute error, bias-corrected (headline) and raw
    avg(abs(cta_adj_s)) as cta_mae_s,
    avg(abs(so_adj_s)) as so_mae_s,
    avg(abs(cta_error_s)) as cta_mae_raw_s,
    avg(abs(so_error_s)) as so_mae_raw_s,
    sum(abs(cta_adj_s)) as cta_abs_error_sum_s,
    sum(abs(so_adj_s)) as so_abs_error_sum_s,
    -- p90 absolute error (bias-corrected)
    approx_percentile(abs(cta_adj_s), 0.9) as cta_p90_s,
    approx_percentile(abs(so_adj_s), 0.9) as so_p90_s,
    -- median bias, raw (+ = predicted later than the train came)
    approx_percentile(cta_error_s, 0.5) as cta_median_bias_s,
    approx_percentile(so_error_s, 0.5) as so_median_bias_s,
    -- CTA's own claim: within +/- 1 minute (raw errors, as a rider sees them)
    count_if(abs(cta_error_s) <= 60) as cta_within_1min,
    count_if(abs(so_error_s) <= 60) as so_within_1min,
    cast(count_if(abs(cta_error_s) <= 60) as double) / count(*) as cta_within_1min_rate,
    cast(count_if(abs(so_error_s) <= 60) as double) / count(*) as so_within_1min_rate
from outcomes
group by source, service_date, route, station_id, hour_of_day, horizon_bucket, model_version
