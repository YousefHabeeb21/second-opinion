-- One row describing the stats_* tables this build made (docs/design.md C7): which service day they cover, which
-- DATA_SOURCE, which code and model, and the thresholds behind them. processor.publish_stats refuses to
-- publish when it doesn't match (wrong source, a -dirty build, not the model Airflow just tested, tables from
-- different builds), and copies it into the JSON so every public number says where it came from.
select
    '{{ data_source() }}' as source,
    {{ stats_as_of() }} as as_of,
    '{{ model_version() }}' as model_version,
    '{{ var("git_sha", env_var("DBT_GIT_SHA", "nogit")) }}' as code_version,
    {{ build_timestamp() }} as built_at,
    {{ var('min_cell_pairs') }} as min_cell_pairs,
    {{ var('tie_seconds') }} as tie_seconds,
    {{ var('leader_tie_seconds') }} as leader_tie_seconds,
    {{ var('horizon_max_minutes') }} as horizon_max_minutes,
    {{ var('pairing_window_seconds') }} as pairing_window_seconds,
    {{ var('truth_wait_minutes') }} as truth_wait_minutes,
    {{ var('bias_days') }} as bias_days,
    {{ var('min_bias_pairs') }} as min_bias_pairs
