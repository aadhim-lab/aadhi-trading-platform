# Platform

Owner: WP-03 (server setup, deployment, backups, monitoring) and WP-20 (release).

What WP-00 put here, so every thread has the same local setup:

| Path | Purpose |
|---|---|
| `compose/docker-compose.dev.yml` | Local PostgreSQL with TimescaleDB, Redis and Redpanda. `make dev-up` |
| `postgres/init/` | One schema and one role per service, plus the tenant helper used by row-level security |
| `docker/service.Dockerfile` | One image recipe for all Python services, parameterised by service name |

Nothing in this folder deploys anything. The beta server does not exist yet. WP-03 adds the
server compose file, the encrypted secret store, backups, monitoring and the deploy and
rollback steps of the pipeline.
