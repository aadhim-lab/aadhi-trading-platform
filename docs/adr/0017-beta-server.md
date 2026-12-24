# 0017. The beta server: one machine, prepared in the repository, deployed by a person

Status: Accepted, 23 December 2026. Who starts a deployment is changed by 0041.

## Context

The 30-day beta runs on one new server that the owner is buying; it does not exist yet.
Version 3.0 sections 5.1, 15.1, 16 and 17 ask for an edge with TLS and rate limits, isolated
secrets, egress limits, encrypted backups with restore tests, monitoring and a deployment
with rollback. The multi-zone production topology of section 16.1 is phase 3. The platform
must stay completely separate from the existing AADHI servers (rule 8).

## Decision

**One server, Docker Compose, images by commit.** `platform/compose/docker-compose.server.yml`
runs the edge, the web app, the ten services, PostgreSQL, Redis, Redpanda and monitoring.
Before a deployment the pipeline builds one image per service, the web app and the edge from
the newest commit on `main`, tagged with the commit, with a bill of materials, provenance and
a signature, in the repository's
registry (public, like the code). It is started by hand, because most commits
are never deployed. The brand file and each service's migrations are inside its
image, so a release is one immutable set.

**A person deploys.** Nothing in the pipeline reaches the server. The owner or operator runs
`platform/server/deploy.sh <commit>` on the server. The script accepts only a commit on
`main`, takes a backup first, runs migrations with each service's own database role and
waits for every service to report ready. `rollback.sh` returns to the previous release's
images; migrations are never undone, so every migration must keep the previous release
working.

**The edge is Caddy with a routing table generated from the contract.** Two public names:
the brand domain serves the web app (whose server-side proxy reaches the API through a
private listener), and `api.<domain>` serves the API for the mobile apps and enterprise
clients. Routes are one anchored expression per service, generated from the public beta
operations of the contract. Everything else is refused at the edge: `/internal` paths,
later-phase paths, unknown paths. The edge trusts nothing a client says about its address
and removes any tenant header. Each address has a request budget and a much smaller one for
sign-in, per client address, on top of the per-account lockout in the control service.
Certificates are issued and renewed automatically.

**Networks.** Only the edge publishes ports (80, 443). The backend network has no route to
the internet; only the data service (market data), alert delivery and the outside probe are
also on a network that has one. The database, cache, event bus and monitoring are never
published; Prometheus listens on the server's loopback for an SSH tunnel.

**Containers are locked down.** Read-only file systems, all capabilities dropped (the edge
keeps only the right to bind low ports), no privilege escalation, memory and process limits,
an unprivileged user in our own images.

**Secrets are files made on the server.** `init-secrets.sh` generates every secret on the
server; each container mounts only its own, read through `*_FILE` variables
(`aadhi_sdk.config.secret`). No secret is in git, in an image or in a variable. The only copy
that leaves the server is inside an encrypted backup.

**Backups are encrypted for two readers and proven nightly.** Hourly and before each
deployment, the database, roles and secrets are piped into `age` for the owner's key (never
on the server) and the server's restore-test key. Every night the newest backup is
decrypted, restored into a throwaway database and compared table by table with the row
counts recorded at backup time. Monitoring alerts when a backup or a restore test is
overdue. A second location is configured with `rclone` when the owner provides one.

**Monitoring asks every service whether it is ready.** Prometheus probes each `/readyz`,
the web app and both public addresses (including certificate expiry), and watches the
server, the database and the edge. Each alert links to a section of `docs/runbooks/alerts.md`.
A deployment refuses to start until alert delivery is configured.

**Preparing the server is a script that refuses a used machine.** `bootstrap.sh` hardens a
fresh Ubuntu server (automatic security updates, firewall, key-only SSH, intrusion
banning) and stops before changing anything if it finds a web server, a database or
containers already there.

## Consequences

- With one server there is no failover. Losing it means rebuilding from the second backup
  location (`docs/runbooks/backups.md`). The recovery targets of section 17 (60 minutes,
  5 minutes of data) are not met by hourly dumps and are not claimed; continuous log
  shipping and a second zone belong to phase 3.
- The event bus and cache have no client authentication beyond the private network and, for
  the cache, a password. That is acceptable on one machine and must change when services
  move to separate hosts.
- Services expose readiness, not metrics. Per-service metrics (ingest lag, signer health,
  risk rejections) of section 17 come with the services that own them.
- The job "Every image starts" in `ci.yml` runs deploy, backup, restore, the next release and roll back with every
  image on the pipeline's machine. The hardening script cannot run there; it is exercised on
  the server on the first day.
- Image signatures are made but not yet verified at deployment; WP-20 adds the check.
