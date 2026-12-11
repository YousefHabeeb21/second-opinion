-- One row per platform (GTFS stop) with a label riders recognise: where its trains go, from the timetable's
-- destination signs, most common first (e.g. 30090 Merchandise Mart = "to Kimball, Linden"; 30091 = "to Loop").
-- The timetable's own platform names don't tell the two sides apart, and a Loop station's two visits are
-- different platforms (C5), so the dashboard needs this to label each row of a station board.
with signs as (
    select
        stop_times.stop_id,
        stop_times.stop_headsign as headsign,
        count(*) as trips
    from {{ ref('stg_gtfs_stop_times') }} as stop_times  -- the current timetable only
    where stop_times.stop_headsign <> ''
    group by stop_times.stop_id, stop_times.stop_headsign
),

ranked as (
    select *, row_number() over (partition by stop_id order by trips desc, headsign) as rank_by_trips
    from signs
)

select
    stops.stop_id,
    stops.station_id,
    coalesce(
        'to ' || array_join(array_agg(ranked.headsign order by ranked.rank_by_trips) filter (where ranked.rank_by_trips <= 3), ', '),
        stations.station_name || ' (platform ' || stops.stop_id || ')'  -- no destination signs: still tell them apart
    ) as platform_label
from {{ ref('dim_stops') }} as stops
inner join {{ ref('dim_stations') }} as stations on stations.station_id = stops.station_id
left join ranked on ranked.stop_id = stops.stop_id
group by stops.stop_id, stops.station_id, stations.station_name
