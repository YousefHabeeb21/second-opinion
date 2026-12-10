-- Namespaces (= Glue databases on AWS) that our own writers fill.
-- raw: processor (P2) · ref: GTFS loader processor.gtfs (P3). dbt creates its own (model, marts).
CREATE SCHEMA IF NOT EXISTS iceberg.raw;
CREATE SCHEMA IF NOT EXISTS iceberg.ref;
SHOW SCHEMAS FROM iceberg;
