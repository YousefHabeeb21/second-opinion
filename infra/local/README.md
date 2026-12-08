# infra/local

Config for the local stand-ins that only exist in dev (PLAN.md B2):

| Folder | Stands in for | Notes |
|---|---|---|
| `trino/catalog/iceberg.properties` | Athena's view of Glue | Reads settings from `.env.dev` with `${ENV:...}` |
| `trino/bootstrap.sql` | Glue databases | Run by `make up`; safe to re-run |

Floci and the Iceberg REST catalog are configured in `docker-compose.yml`.
