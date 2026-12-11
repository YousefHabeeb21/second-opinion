{#
  The scored stations (SCORED_STATIONS, the same list ingest polls and the processor predicts for), checked
  like Go and Python check it: CTA station IDs ("mapids") are 4xxxx. A bad or empty value fails the build
  instead of quietly publishing no stations.
#}
{% macro scored_station_ids() -%}
    {%- set ids = env_var('SCORED_STATIONS', '').split(',') | map('trim') | reject('equalto', '') | list -%}
    {%- if not ids -%}
        {{ exceptions.raise_compiler_error("SCORED_STATIONS is empty") }}
    {%- endif -%}
    {%- for i in ids if not modules.re.match('^4\\d{4}$', i) -%}
        {{ exceptions.raise_compiler_error("SCORED_STATIONS: '" ~ i ~ "' is not a CTA station ID (4xxxx)") }}
    {%- endfor -%}
    {{- return(ids) -}}
{%- endmacro %}
