# infra/local

Config for the local stand-ins that only exist in dev (docs/design.md B2):

| Folder | Stands in for | Notes |
|---|---|---|
| `trino/catalog/iceberg.properties` | Athena's view of Glue | Reads settings from `.env.dev` with `${ENV:...}` |
| `trino/etc/jvm.config` | (Athena is serverless) | Fixed 5 GB heap so Trino can't starve Floci (Docker needs 12 GB+) |

The namespaces our writers use (`ICEBERG_NAMESPACE`, `REF_NAMESPACE`; Glue databases on AWS) are created by `make bootstrap` (part of `make up`) from the env file's names.

Floci and the Iceberg REST catalog are configured in `docker-compose.yml`.
