-- Every route ingest polls (CTA_ROUTES) is a line in the timetable, so live data and GTFS use the same
-- route codes. Passes when it returns no rows.
select polled.route
from (
    values {% for r in env_var('CTA_ROUTES').replace(' ', '').split(',') %}('{{ r }}'){{ ',' if not loop.last }}{% endfor %}
) as polled (route)
left join {{ ref('dim_lines') }} as lines
    on polled.route = lines.route
where lines.route is null
