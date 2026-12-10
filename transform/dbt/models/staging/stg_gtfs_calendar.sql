-- GTFS calendar for the current timetable version only.
select t.*
from {{ source('ref', 'gtfs_calendar') }} as t
inner join {{ ref('stg_gtfs_current_feed') }} as cur
    on t.feed_version = cur.feed_version
