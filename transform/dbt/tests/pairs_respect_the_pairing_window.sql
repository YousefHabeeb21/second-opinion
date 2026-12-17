-- docs/design.md C4: ours is made at or before CTA's poll, and no more than pairing_window_seconds earlier.
select cta_event_id, polled_at, so_made_at
from {{ ref('fct_prediction_pairs') }}
where is_paired
    and (
        so_made_at > polled_at
        or so_made_at <= polled_at - interval '{{ var("pairing_window_seconds") }}' second
    )
