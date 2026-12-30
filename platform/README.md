# Platform

Owner: WP-03 (server setup, deployment, backups, monitoring) and WP-20 (release).

Everything needed to run the beta on one server of its own (decision record
[0017](../docs/adr/0017-beta-server.md)). **Nothing outside
reaches into the server**: it is prepared once, following
[docs/runbooks/first-deploy.md](../docs/runbooks/first-deploy.md), and then fetches the release that
`release` names on `main` (decision record
[0041](../docs/adr/0041-the-server-fetches-its-release.md)). The beta trades in
simulation only, and no file here can change that.

| Path | Purpose |
|---|---|
| `compose/docker-compose.dev.yml` | Local PostgreSQL with TimescaleDB, Redis and Redpanda. `make dev-up` |
| `compose/docker-compose.server.yml` | The beta server: edge, web, eleven services, database, cache, event bus, monitoring |
| `postgres/init/` | One schema and one role per service, plus the tenant helper used by row-level security |
| `docker/service.Dockerfile` | One image recipe for all Python services (brand file and migrations inside) |
| `docker/web.Dockerfile`, `docker/edge.Dockerfile` | The web app and the edge proxy |
| `edge/` | The edge proxy configuration and the generator of its routing table (`make edge-routes`) |
| `release` | The commit that runs on the server. Changing it on `main` is a release |
| `server/` | `make-first-boot.sh`, `bootstrap.sh` and `finish-setup.sh` (prepare a new server), `follow-release.sh` (fetch the approved release), `init-secrets.sh`, `deploy.sh`, `rollback.sh`, `status.sh`, `targets.sh` (uptime and price age against the targets of version 3.0), `machine.sh` (how busy the machine was, also during the newest load test), `books.sh` (whether the records of all services agree, after a hard stop), `operator.sh` |
| `backup/` | `backup.sh`, `restore-test.sh`, `ship-log.sh`, `recover-to-latest.sh` and their timers |
| `ci/` | `stack-check.sh`: starts every image with these same scripts on a machine that is thrown away (the job "Every image starts" in `ci.yml`) |
| `monitoring/` | What is watched, the alerts and where they are sent |
| `platform_tests/` | Runs the edge proxy and the backup scripts for real; checks the stack, alerts and scripts |

## How a request gets in

```
internet ── 443 ──> edge ──┬─ <domain>/...            ──> web ──(adds the token)──> gateway:8080/api
                           └─ api.<domain>/v1/...     ──> the service that owns the path
```

The routing table is generated from the API contract, so the edge can only route what the
contract declares for the beta. `/internal` paths, later-phase paths and anything unknown
get 404 at the edge. The domain comes from `packages/brand/brand.json`.

## Running the tests

```
make edge-routes
uv run pytest platform
```

The edge tests need a Caddy binary with the rate limiter and the firewall (`AADHI_CADDY=/path/to/caddy`,
built as in `docker/edge.Dockerfile`); the backup tests need `age` and the PostgreSQL
tools. Without them those tests are skipped on a developer machine and fail in the pipeline.
