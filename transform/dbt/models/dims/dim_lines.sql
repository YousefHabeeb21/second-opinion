-- One row per L line (GTFS route), using CTA's route codes (Red, Blue, Brn, G, Org, P, Pink, Y),
-- which are the codes the live feed sends (docs/design.md C6.5).
with patterns as (
    select
        route,
        pattern_id,
        max(trip_count) as trip_count,
        count(*) as stop_count
    from {{ ref('dim_station_sequences') }}
    group by route, pattern_id
),

main_pattern as (
    -- The pattern most trips follow; ties broken by ID so the pick never changes between builds.
    select route, pattern_id, stop_count
    from (
        select
            *,
            row_number() over (partition by route order by trip_count desc, pattern_id) as rank_in_route
        from patterns
    )
    where rank_in_route = 1
),

line_counts as (
    select
        route,
        count(distinct station_id) as station_count,
        count(distinct pattern_id) as pattern_count
    from {{ ref('dim_station_sequences') }}
    group by route
)

select
    routes.route_id as route,
    routes.route_long_name as line_name,
    '#' || coalesce(routes.route_color, '565A5C') as color,         -- for the dashboard (P6); grey if GTFS has none
    '#' || coalesce(routes.route_text_color, 'FFFFFF') as text_color,
    line_counts.station_count,
    line_counts.pattern_count,
    main_pattern.pattern_id as main_pattern_id,
    main_pattern.stop_count as main_pattern_stop_count
from {{ ref('stg_gtfs_routes') }} as routes
inner join line_counts
    on routes.route_id = line_counts.route
inner join main_pattern
    on routes.route_id = main_pattern.route
