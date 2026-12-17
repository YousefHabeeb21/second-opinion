{#
  Which events count: "live" (the real-data run) or "replay" (synthetic practice data). It comes from the
  same DATA_SOURCE setting that tells ingest where to read from, so it's defined once (docs/design.md B3):
  the real-data machine has DATA_SOURCE=live in .env.dev.local; a fresh clone, CI and demos run replay.
  A one-off override is still possible: --vars '{data_source: replay}'.
#}
{% macro data_source() -%}
    {%- set ds = var('data_source', env_var('DATA_SOURCE')) -%}
    {#- Checked like ingest checks it: a typo would make every view empty while the tests still pass. -#}
    {%- if ds not in ['live', 'replay'] -%}
        {{ exceptions.raise_compiler_error("DATA_SOURCE must be live or replay, got '" ~ ds ~ "'") }}
    {%- endif -%}
    {{ return(ds) }}
{%- endmacro %}

{#
  The SQL test for "this row belongs to the run we're looking at". Older events had no source field,
  and the processor treats a missing one as live (state.py), so this does too.
#}
{% macro is_current_source(column='source') -%}
    coalesce({{ column }}, 'live') = '{{ data_source() }}'
{%- endmacro %}
