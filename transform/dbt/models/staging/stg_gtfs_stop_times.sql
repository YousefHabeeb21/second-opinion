-- GTFS stop_times for the current timetable version only.
select t.*
from {{ source('ref', 'gtfs_stop_times') }} as t
inner join {{ ref('stg_gtfs_current_feed') }} as cur
    on t.feed_version = cur.feed_version
