{#
  The scoreboard's numbers for a group of int_scored_pairs rows (docs/design.md C4), the same in every table that
  shows them (fct_scoreboard_daily, stats_*). Bias-corrected for the head-to-head and MAE (the headline), raw
  beside it, and the +/- 1 minute share raw (as a rider sees it). Counts and sums are kept next to the rates.
  Honesty rule: enough_pairs is false under min_cell_pairs; such a cell is shown as "not enough data".
#}
{% macro scoreboard_metrics() -%}
    count(*) as pairs,
    count(*) >= {{ var('min_cell_pairs') }} as enough_pairs,
    count_if(is_bias_corrected) as bias_corrected_pairs,
    -- head-to-head (bias-corrected)
    count_if(winner = 'so') as so_wins,
    count_if(winner = 'cta') as cta_wins,
    count_if(winner = 'tie') as ties,
    cast(count_if(winner = 'so') as double) / count(*) as so_win_rate,
    cast(count_if(winner = 'cta') as double) / count(*) as cta_win_rate,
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
{%- endmacro %}
