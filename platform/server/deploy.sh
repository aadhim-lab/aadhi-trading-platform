#!/usr/bin/env bash
# Put one commit of the platform on this server.
#
#   sudo platform/server/deploy.sh <commit>            deploy that commit
#   sudo platform/server/deploy.sh <commit> --rollback  go back to it (no migrations run)
#
# The commit must be on the main branch and its images must have been built by the Images
# workflow. Steps: take a backup, check out the commit, pull its images, make missing
# secrets, start the database, run each service's migrations, start everything, wait until
# every service says it is ready. If a service does not become ready the script says so and
# exits non-zero; rollback.sh then returns to the release that ran before.
#
# The beta trades in simulation only. Nothing here can turn live trading on.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=platform/server/lib.sh
. "$HERE/lib.sh"

COMMIT="${1:-}"
MODE="${2:-}"
[[ "$COMMIT" =~ ^[0-9a-f]{40}$ ]] || die "usage: deploy.sh <full 40-character commit> [--rollback]"
[ -z "$MODE" ] || [ "$MODE" = "--rollback" ] || die "unknown option $MODE"
need_root
[ -f "$AADHI_STATE/bootstrapped" ] || die "this server was not prepared with bootstrap.sh"
[ ! -e "$AADHI_STATE/moved-away" ] || die "the platform moved to another server (move.sh stay brings it back here)"
load_server_env

RELEASES="$AADHI_STATE/releases.log"

if [ "${AADHI_DEPLOY_STAGE:-1}" = 1 ]; then
  exec 9> "$AADHI_STATE/deploy.lock"
  flock -n 9 || die "another deployment is running"

  if [ -z "$MODE" ] && [ -s "$RELEASES" ]; then
    say "Taking a backup before the change"
    "$AADHI_REPO/platform/backup/backup.sh"
  fi

  say "Checking out $COMMIT"
  git -C "$AADHI_REPO" fetch --quiet origin main
  git -C "$AADHI_REPO" merge-base --is-ancestor "$COMMIT" origin/main \
    || die "$COMMIT is not on the main branch"
  git -C "$AADHI_REPO" checkout --quiet --detach "$COMMIT"
  # Carry on with the scripts of the commit being deployed (the lock stays held).
  AADHI_DEPLOY_STAGE=2 exec "$AADHI_REPO/platform/server/deploy.sh" "$@"
fi

AADHI_DOMAIN="$(brand_domain)"
export AADHI_DOMAIN AADHI_RELEASE="$COMMIT"
say "Release $COMMIT for $AADHI_DOMAIN"

cat > "$AADHI_STATE/prometheus-targets/public.yml" <<TARGETS
- targets:
    - https://$AADHI_DOMAIN/sign-in
    - https://api.$AADHI_DOMAIN/v1/auth/jwks
TARGETS

[ -s "$AADHI_ETC/alertmanager/alertmanager.yml" ] \
  || die "$AADHI_ETC/alertmanager/alertmanager.yml is missing: alerts would go nowhere (docs/runbooks/first-deploy.md)"

say "Pulling images"
compose pull --quiet

"$AADHI_REPO/platform/server/init-secrets.sh" "$AADHI_REGISTRY/passport:$COMMIT"

AADHI_LAST_ROTATION="$(secrets_changed)"
export AADHI_LAST_ROTATION

# From here on the running release changes. rollback.sh reads this after a failure.
printf '%s\n' "$COMMIT" > "$AADHI_STATE/release-started"

say "Starting the database"
# The database hands its change log over here. 70 is the postgres user of its image.
install -d -m 0700 -o 70 -g 70 "$AADHI_STATE/wal"
compose up -d --wait postgres redis redpanda

if [ -z "$MODE" ]; then
  say "Setting database roles and sign-ins"
  # The same file that prepares a new database. It only adds what is missing, so a service
  # added in this release gets its schema and role here.
  admin_sql < "$AADHI_REPO/platform/postgres/init/001_schemas_and_roles.sql"
  {
    for service in $AADHI_SERVICES; do
      password="$(sed -E 's|^postgresql://[^:]+:([^@]+)@.*$|\1|' "$AADHI_SECRETS_DIR/database_url_$service")"
      [[ "$password" =~ ^[0-9a-f]{64}$ ]] || die "database_url_$service has an unexpected form"
      printf "ALTER ROLE svc_%s PASSWORD '%s';\n" "$service" "$password"
    done
    monitor="$(tr -d '\n' < "$AADHI_SECRETS_DIR/postgres_monitor_password")"
    [[ "$monitor" =~ ^[0-9a-f]{64}$ ]] || die "postgres_monitor_password has an unexpected form"
    cat <<SQL
DO \$\$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'aadhi_monitor') THEN
    CREATE ROLE aadhi_monitor LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
  END IF;
END \$\$;
GRANT pg_monitor TO aadhi_monitor;
ALTER ROLE aadhi_monitor PASSWORD '$monitor';
SQL
  } | admin_sql

  say "Running migrations"
  for service in $AADHI_SERVICES; do
    compose run --rm --no-deps -T "$service" python -m aadhi_sdk.db migrate "$service"
  done
fi

say "Starting everything"
compose up -d --remove-orphans

say "Waiting until every service is ready"
not_ready=""
for service in $AADHI_SERVICES; do
  ok=0
  for _ in $(seq 1 60); do
    if compose exec -T "$service" python -c \
      "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/readyz', timeout=2).status == 200 else 1)" \
      >/dev/null 2>&1; then ok=1; break; fi
    sleep 2
  done
  [ "$ok" -eq 1 ] || not_ready="$not_ready $service"
done
if [ -n "$not_ready" ]; then
  say "NOT READY:$not_ready"
  say "Look at:  docker compose logs <service>   then either fix forward or run rollback.sh"
  exit 1
fi

printf '%s %s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$COMMIT" "${MODE:-deploy}" >> "$RELEASES"
rm -f "$AADHI_STATE/release-started"
if ! compgen -G "${AADHI_BACKUP_DIR:-/var/backups/aadhi}/log/base/20*Z" >/dev/null; then
  "$AADHI_REPO/platform/backup/ship-log.sh" --base \
    || say "WARNING: no full copy of the database yet, so recovery reaches the last hourly backup only."
fi
say "Release $COMMIT is running and every service is ready."
# What the machine went through, and whether the records of all services agree, where it can be
# read without a terminal. Only figures and counts; a release does not depend on them.
if [ -z "$MODE" ]; then
  figures="$(
    server="$AADHI_REPO/platform/server"
    timeout -k 5 90 "$server/machine.sh" --load-test 2>&1 || true
    timeout -k 5 90 "$server/machine.sh" 60 2>&1 || true
    timeout -k 5 90 "$server/books.sh" 2>&1 || true
  )"
  printf '%s\n' "$figures" | to_panel || true
fi
