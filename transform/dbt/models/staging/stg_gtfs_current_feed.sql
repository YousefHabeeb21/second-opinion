-- The one timetable version everything else uses: the most recently *first* loaded (docs/design.md C6.5).
-- A --force reload of an old timetable keeps its first_loaded_at, so it can't become current by accident.
select
    feed_version,
    first_loaded_at,
    service_start_date,
    service_end_date
from {{ source('ref', 'gtfs_feeds') }}
order by first_loaded_at desc, feed_version desc   -- tie-break, so the answer never flips
limit 1
