{#
  Two small generic tests, written here instead of adding the dbt_utils package for them (lean, R10).
  A test passes when its query returns no rows.
#}

{% test unique_combination(model, columns) %}
-- No two rows share the same values in all of these columns.
select {{ columns | join(', ') }}, count(*) as copies
from {{ model }}
group by {{ columns | join(', ') }}
having count(*) > 1
{% endtest %}

{% test exactly_one_row(model) %}
-- The model has exactly one row.
select count(*) as row_count
from {{ model }}
having count(*) <> 1
{% endtest %}
