-- A station board labels each row by its platform: two platforms of one station must never share a label.
select station_id, platform_label, count(*) as platforms
from {{ ref('dim_platforms') }}
group by station_id, platform_label
having count(*) > 1
