{#
  By default dbt names a folder's schema "<profile schema>_<folder schema>" (e.g. staging_staging).
  We want the plain name, so `+schema: staging` means the schema is exactly "staging".
#}
{% macro generate_schema_name(custom_schema_name, node) -%}
    {{ (custom_schema_name or target.schema) | trim }}
{%- endmacro %}
