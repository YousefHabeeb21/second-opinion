-- stats/stations.json lists every scored station (SCORED_STATIONS): one missing from the timetable's
-- stations would otherwise drop out of the dashboard without a word.
{% set scored = scored_station_ids() %}
select expected.station_id
from (values {% for s in scored %}('{{ s }}'){% if not loop.last %}, {% endif %}{% endfor %}) as expected (station_id)
left join {{ ref('stats_stations') }} as published on published.station_id = expected.station_id
where published.station_id is null
