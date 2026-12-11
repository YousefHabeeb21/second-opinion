{#
  The last complete service day the stats cover: the day before the model's date (the nightly build for day D
  runs early on D, so D-1 is the newest finished day). A backfill of D gives the stats as they were then.
#}
{% macro stats_as_of() -%}
    (date '{{ model_date() }}' - interval '1' day)
{%- endmacro %}
