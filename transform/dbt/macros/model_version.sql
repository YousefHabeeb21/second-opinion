{#
  CTA runs on Chicago time, so day types (weekday/Saturday/Sunday) and hours of the day use it.
  One place for the name (dbt var cta_timezone), like model.Chicago in the Go ingest.
#}
{% macro cta_timezone() -%}
    '{{ var("cta_timezone") }}'
{%- endmacro %}

{#
  The day the model is built for (docs/design.md C5). It may use only traversals from BEFORE this day, so a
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

{#
  Scoring rebuilds the last `score_days` Chicago service days (today included) on every build, so the
  nightly run finishes yesterday and keeps today current. If builds stopped for a while, it reaches back to
  the last day already scored (for this DATA_SOURCE), so no day is skipped. --vars '{score_from: "2026-12-01"}' rebuilds from an
  earlier day (a backfill).
#}
{% macro score_from() -%}
    {%- set tz = modules.pytz.timezone(var('cta_timezone')) -%}
    {%- set today = modules.datetime.datetime.now(tz).date() -%}
    {%- set default = (today - modules.datetime.timedelta(days=var('score_days') - 1)).isoformat() -%}
    {%- if execute and var('score_from', none) is none -%}
        {%- set existing = adapter.get_relation(this.database, this.schema, this.identifier) -%}
        {%- if existing is not none -%}
            {%- set last = run_query('select cast(max(service_date) as varchar) from ' ~ existing ~ " where source = '" ~ data_source() ~ "'").columns[0].values()[0] -%}
            {%- if last and last < default -%}{%- set default = last -%}{%- endif -%}
        {%- endif -%}
    {%- endif -%}
    {%- set chosen = var('score_from', default) | string -%}
    {%- if not modules.re.match('^\d{4}-\d{2}-\d{2}$', chosen) -%}
        {{ exceptions.raise_compiler_error("score_from must look like 2026-12-01, got '" ~ chosen ~ "'") }}
    {%- endif -%}
    {{- chosen -}}
{%- endmacro %}
