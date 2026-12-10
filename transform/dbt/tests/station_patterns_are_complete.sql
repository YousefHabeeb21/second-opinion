-- Every station pattern numbers its stops 1..n with no gaps, has at least two stops, and only its last
-- stop has no next station. Passes when it returns no rows.
select route, pattern_id, count(*) as stops, max(seq) as last_seq, count_if(next_station_id is null) as ends
from {{ ref('dim_station_sequences') }}
group by route, pattern_id
having count(*) < 2
    or max(seq) <> count(*)
    or min(seq) <> 1
    or count_if(next_station_id is null) <> 1
    or max_by(next_station_id, seq) is not null
