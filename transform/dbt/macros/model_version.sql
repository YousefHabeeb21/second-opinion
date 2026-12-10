{#
  CTA runs on Chicago time, so day types (weekday/Saturday/Sunday) and hours of the day use it.
  One place for the name (dbt var cta_timezone), like model.Chicago in the Go ingest.
#}
{% macro cta_timezone() -%}
    '{{ var("cta_timezone") }}'
{%- endmacro %}

{#
  The day the model is built for (PLAN.md C5). It may use only traversals from BEFORE this day, so a
  prediction never learns from the day it is predicting. Defaults to today in Chicago; set
  --vars '{model_date: "2026-12-01"}' to rebuild a past day's model from the same window
  (with the current timetable).
  A future date is refused: that version would contain today's data and could be picked up today
  (look-ahead). A preview may pass allow_future_model_date: true, and must not be published.
#}
{% macro model_date() -%}
    {%- set today = modules.datetime.datetime.now(modules.pytz.timezone(var('cta_timezone'))).strftime('%Y-%m-%d') -%}
    {%- set chosen = var('model_date', today) | string -%}
    {%- if not modules.re.match('^\d{4}-\d{2}-\d{2}$', chosen) -%}
        {{ exceptions.raise_compiler_error("model_date must look like 2026-12-01, got '" ~ chosen ~ "'") }}
    {%- endif -%}
    {%- if chosen > today and not var('allow_future_model_date', false) -%}
        {{ exceptions.raise_compiler_error("model_date " ~ chosen ~ " is after today (" ~ today ~ ", Chicago): that model would learn from today's data") }}
    {%- endif -%}
    {{- chosen -}}
{%- endmacro %}

{#
  model_version = build date + the git commit of the SQL that built it, e.g. 2026-12-11-3f9c2ab.
  make dbt passes the commit as DBT_GIT_SHA, with "-dirty" when transform/dbt has uncommitted or
  untracked changes. built_at (a column) tells two builds of the same label apart.
  A model trained on replay data ends in "-replay", so it can never replace (or be published as) the live
  model built from the same commit on the same day.
#}
{% macro model_version() -%}
    {%- set suffix = '' if data_source() == 'live' else '-' ~ data_source() -%}
    {{- model_date() ~ '-' ~ var('git_sha', env_var('DBT_GIT_SHA', 'nogit')) ~ suffix -}}
{%- endmacro %}

{# When this build ran (microseconds, which Iceberg requires). A macro so unit tests can pin it. #}
{% macro build_timestamp() -%}
    cast(current_timestamp as timestamp(6) with time zone)
{%- endmacro %}
