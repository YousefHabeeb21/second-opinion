-- Every scored pair (paired, with a known arrival, within the horizon), with both errors bias-corrected and the
-- winner (docs/design.md C4). One definition for every scoreboard: fct_scoreboard_daily and the stats_* roll-ups all
-- read this, so a win or an error means the same thing everywhere.
-- Bias (int_station_bias) is subtracted only when the station has at least min_bias_pairs earlier pairs.
-- A view, read by three tables each night (the bias join runs three times): cheap at today's volume. Once
-- months of pairs make it slow, materialize it (incremental by service_date, like fct_prediction_pairs).
{{ config(materialized='view') }}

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
)

select
    *,
    case
        when abs(abs(so_adj_s) - abs(cta_adj_s)) <= {{ var('tie_seconds') }} then 'tie'
        when abs(so_adj_s) < abs(cta_adj_s) then 'so'
        else 'cta'
    end as winner
from errors
