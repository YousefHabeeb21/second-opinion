-- How much of CTA's output was scored, and how many schedule-only countdowns were ghosts, over the last 7
-- complete days (stats/scoreboard.json "coverage"), overall and per line, current DATA_SOURCE.
-- Shown next to the win rate: a high win rate on a small, easy share of trains would mislead (C4).
with coverage as (
    select
        coalesce(route, '*') as route,
        sum(cta_predictions) as cta_predictions,
        sum(paired) as paired,
        sum(scored) as scored,
        sum(unpaired_in_horizon) as unpaired_in_horizon,
        sum(beyond_horizon) as beyond_horizon
    from {{ ref('fct_scoring_coverage') }}
    where source = '{{ data_source() }}'
        and service_date <= {{ stats_as_of() }}
        and service_date > {{ stats_as_of() }} - interval '7' day
    group by grouping sets ((), (route))
),

ghosts as (
    select
        coalesce(route, '*') as route,
        count(*) as schedule_only,
        count_if(is_ghost) as ghosts
    from {{ ref('fct_schedule_only_predictions') }}
    where source = '{{ data_source() }}'
        and service_date <= {{ stats_as_of() }}
        and service_date > {{ stats_as_of() }} - interval '7' day
    group by grouping sets ((), (route))
)

select
    {{ stats_as_of() }} as as_of,
    coalesce(coverage.route, ghosts.route) as route,
    coalesce(coverage.cta_predictions, 0) as cta_predictions,
    coalesce(coverage.paired, 0) as paired,
    coalesce(coverage.scored, 0) as scored,
    coalesce(coverage.unpaired_in_horizon, 0) as unpaired_in_horizon,
    coalesce(coverage.beyond_horizon, 0) as beyond_horizon,
    -- of the CTA countdowns that could be judged (truth, within the horizon), the share we also answered;
    -- like every rate, only with at least min_cell_pairs judged countdowns
    case
        when coverage.scored + coverage.unpaired_in_horizon >= {{ var('min_cell_pairs') }}
            then cast(coverage.scored as double) / (coverage.scored + coverage.unpaired_in_horizon)
    end as answered_share,
    coalesce(ghosts.schedule_only, 0) as schedule_only,
    coalesce(ghosts.ghosts, 0) as ghosts
from coverage
full outer join ghosts on ghosts.route = coverage.route
