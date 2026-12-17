-- The station list (stats/stations.json, docs/design.md C7): every scored station with its name, lines and position,
-- and who has been more accurate there over the last 7 complete days: the lower bias-corrected MAE ("leader";
-- none when the two are within leader_tie_seconds, or under min_cell_pairs). The win rates are published too:
-- a station can lead on win rate but not on MAE (many small wins, a few big losses).
-- Its platforms and their labels come from dim_platforms.
{% set scored = scored_station_ids() %}
with lately as (
    select *
    from {{ ref('stats_scoreboard') }}
    where period = 'last_7_days' and scope = 'station'
)

select
    {{ stats_as_of() }} as as_of,
    stations.station_id,
    stations.station_name,
    stations.routes,
    stations.lat,
    stations.lon,
    stations.is_accessible,
    coalesce(lately.pairs, 0) as pairs,
    coalesce(lately.enough_pairs, false) as enough_pairs,
    lately.so_win_rate,
    lately.cta_win_rate,
    lately.so_mae_s,
    lately.cta_mae_s,
    case
        when not coalesce(lately.enough_pairs, false) then null
        when abs(lately.so_mae_s - lately.cta_mae_s) <= {{ var('leader_tie_seconds') }} then 'tie'
        when lately.so_mae_s < lately.cta_mae_s then 'so'
        else 'cta'
    end as leader
from {{ ref('dim_stations') }} as stations
left join lately on lately.station_id = stations.station_id
where stations.station_id in ({% for s in scored %}'{{ s }}'{% if not loop.last %}, {% endif %}{% endfor %})
