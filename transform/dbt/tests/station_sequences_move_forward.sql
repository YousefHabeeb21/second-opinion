-- Every step of a station pattern goes to a different station and does not go back in time.
-- Passes when it returns no rows.
select route, pattern_id, seq, station_id, next_station_id, scheduled_s_to_next
from {{ ref('dim_station_sequences') }}
where next_station_id = station_id
   or scheduled_s_to_next < 0
