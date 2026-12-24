#!/usr/bin/env bash
# Prove that the release images start and work together, with the real server scripts.
#
#   sudo platform/ci/stack-check.sh --throwaway-machine
#
# ONLY for a machine that is thrown away afterwards (the pipeline's): it writes /etc/aadhi,
# /var/lib/aadhi and /opt/aadhi and takes ports 80 and 443. It refuses a machine that
# bootstrap.sh prepared. Run `make contracts edge-routes` first.
#
# It builds every image, puts them in a registry on this machine, and then does what the
# owner does on the server, with the same scripts: deploy (secrets, database, migrations,
# every service ready), open the site and the API, create a workspace, back up, restore the
# backup, deploy the next release, roll back, and recover from a lost database. Building an image does not show that it
# starts; this does.
#
# With STACK_RESULTS=<file> it writes what it proved as test results for the evidence report
# (docs/adr/0011-acceptance-evidence.md). It writes them only when everything worked.
#
# What differs from the server: bootstrap.sh is not run (it would harden this machine), and
# the domain is a .localhost one, so the certificate is made locally and no request goes to
# a certificate authority. Nothing here is secret: every key is made for this run.
set -euo pipefail
SOURCE="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=platform/server/lib.sh
. "$SOURCE/platform/server/lib.sh"

[ "${1:-}" = "--throwaway-machine" ] || die "usage: stack-check.sh --throwaway-machine   (never on a real server)"
need_root
for path in "$AADHI_STATE" "$AADHI_ETC" "$AADHI_REPO"; do
  [ ! -e "$path" ] || die "$path exists: this is not a throwaway machine, or the check already ran here"
done

DOMAIN="quant.localhost"
REGISTRY_IMAGE="registry:2.8.3"
export AADHI_REGISTRY="localhost:5000/aadhi"
WORK="$(mktemp -d)"
ORIGIN="$WORK/origin"

PROVEN=""
# proven "<IDs in brackets> what this run showed", for the requirement tracker. Plain text:
# no quotes, ampersands or angle brackets.
proven() { PROVEN+="<testcase classname=\"stack-check\" name=\"$1\"/>"; }

git_check() { git -c user.name=stack-check -c user.email=stack-check@example.com -C "$ORIGIN" "$@"; }

on_exit() {
  status=$?
  if [ "$status" -ne 0 ] && [ -n "${AADHI_RELEASE:-}" ]; then
    say "The check failed. State of every container, and the end of the logs:"
    export AADHI_DOMAIN="$DOMAIN" AADHI_ACME_EMAIL="ops@example.com"
    compose ps -a || true
    say "Who listens on the ports of the site:"
    ss -Hltnup '( sport = :80 or sport = :443 )' || true
    compose logs --no-color --tail 40 || true
  fi
  rm -rf "$WORK"
  exit "$status"
}
trap on_exit EXIT

say "Making a repository that holds this commit, with a local domain"
mkdir -p "$ORIGIN"
git -c safe.directory='*' -C "$SOURCE" archive HEAD | tar -x -C "$ORIGIN"
sed -i -E "s/(\"domain\": *\")[^\"]*\"/\1$DOMAIN\"/" "$ORIGIN/packages/brand/brand.json"
grep -q "\"$DOMAIN\"" "$ORIGIN/packages/brand/brand.json" || die "could not set the domain"
# On some of the pipeline's machines a program of GitHub's own listens on port 443 of a loopback address, so
# nothing can take port 443 on every address. This copy listens on 127.0.0.1 alone.
server_file="$ORIGIN/platform/compose/docker-compose.server.yml"
sed -i -E 's/^( *- ")(80:80"|443:443"|443:443\/udp")$/\1127.0.0.1:\2/' "$server_file"
[ "$(grep -cE '^ *- "127\.0\.0\.1:(80:80|443:443|443:443/udp)"$' "$server_file")" = 3 ] || die "could not set the address of the site"
git init -q -b main "$ORIGIN"
git_check add -A
git_check commit -q -m "stack check"
first="$(git_check rev-parse HEAD)"
git_check commit -q --allow-empty -m "stack check, next release"
second="$(git_check rev-parse HEAD)"
# Generated files are not in git, but the images are built from them.
for generated in packages/contracts/python/src/aadhi_contracts/_generated \
  packages/contracts/ts/src/generated platform/edge/routes.caddy; do
  [ -e "$SOURCE/$generated" ] || die "$generated is missing: run 'make contracts edge-routes' first"
  cp -r "$SOURCE/$generated" "$ORIGIN/$generated"
done

say "Building every image"
docker run -d --name stack-check-registry -p 127.0.0.1:5000:5000 "$REGISTRY_IMAGE" >/dev/null
build() {
  local image="$1" recipe=service
  case "$image" in web | edge) recipe="$image" ;; esac
  docker build -q -f "$ORIGIN/platform/docker/$recipe.Dockerfile" \
    --build-arg "SERVICE=$image" --build-arg "COMMIT=$first" \
    -t "$AADHI_REGISTRY/$image:$first" -t "$AADHI_REGISTRY/$image:$second" "$ORIGIN" \
    > "$WORK/$image.log" 2>&1 || { cat "$WORK/$image.log"; return 1; }
  docker push -q "$AADHI_REGISTRY/$image:$first" >/dev/null
  docker push -q "$AADHI_REGISTRY/$image:$second" >/dev/null
  say "built $image"
}
build control # first and alone: the others share its layers
builds=()
for image in $AADHI_SERVICES web edge; do
  [ "$image" != control ] || continue
  build "$image" &
  builds+=("$!")
done
for pid in "${builds[@]}"; do wait "$pid" || die "an image did not build"; done

say "Preparing the folders and settings that bootstrap.sh and the owner make"
install -d -m 0750 "$AADHI_ETC"
install -d -m 0711 "$AADHI_SECRETS_DIR"
install -d -m 0755 "$AADHI_ETC/alertmanager" "$AADHI_STATE" "$AADHI_STATE/metrics" "$AADHI_STATE/prometheus-targets"
printf 'AADHI_REGISTRY=%s\nAADHI_ACME_EMAIL=ops@example.com\n' "$AADHI_REGISTRY" > "$AADHI_ETC/server.env"
install -m 0644 "$SOURCE/platform/monitoring/alertmanager.example.yml" "$AADHI_ETC/alertmanager/alertmanager.yml"
echo unused | install -m 0400 -o 65534 /dev/stdin "$AADHI_ETC/alertmanager/smtp-password"
# The newer, post-quantum kind: it is the stricter one (both keys must be of it).
age-keygen -y <(age-keygen -pq 2>/dev/null) > "$AADHI_ETC/backup-recipients.txt"
date -u +%Y-%m-%dT%H:%M:%SZ > "$AADHI_STATE/bootstrapped"
mkdir -p "$(dirname "$AADHI_REPO")"
git clone -q "$ORIGIN" "$AADHI_REPO"

export AADHI_RELEASE="$first"
say "FIRST DEPLOYMENT"
"$AADHI_REPO/platform/server/deploy.sh" "$first"

# deploy.sh asked each service whether it is ready. Here: every container of the stack,
# edge, web and monitoring included, is running, stays running and calls itself healthy.
settled() {
  local id state bad
  for _ in $(seq 1 30); do
    bad=""
    for id in $(docker ps -aq --filter label=com.docker.compose.project=aadhi-quant); do
      state="$(docker inspect -f '{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{else}}healthy{{end}} {{.RestartCount}}' "$id")"
      [ "$state" = "running healthy 0" ] || bad="$bad $(docker inspect -f '{{.Name}}' "$id")($state)"
    done
    [ -n "$bad" ] || return 0
    sleep 3
  done
  die "not running and healthy:$bad"
}
expect() { # expect <status> <url> [curl options]
  local want="$1" url="$2" got=""
  shift 2
  for _ in $(seq 1 20); do
    got="$(curl -ks -o /dev/null -w '%{http_code}' --connect-timeout 3 \
      --resolve "$DOMAIN:443:127.0.0.1" --resolve "api.$DOMAIN:443:127.0.0.1" -m 15 "$@" "$url" || true)"
    if [ "$got" = "$want" ]; then say "$url answered $got"; return 0; fi
    sleep 2
  done
  die "$url answered $got, expected $want"
}
working() {
  settled
  expect 200 "https://$DOMAIN/sign-in"
  expect 200 "https://api.$DOMAIN/v1/auth/jwks"
  expect 401 "https://api.$DOMAIN/v1/orders"
  expect 404 "https://api.$DOMAIN/internal/v1/service-tokens"
  # The live connection opens through the edge on both addresses, and is then closed again
  # because the ticket is not a real one.
  for host in "$DOMAIN" "api.$DOMAIN"; do
    expect 101 "https://$host/v1/stream?ticket=none" --http1.1 -H "Connection: Upgrade" \
      -H "Upgrade: websocket" -H "Sec-WebSocket-Version: 13" \
      -H "Sec-WebSocket-Key: $(head -c 16 /dev/urandom | base64)"
  done
}
working

say "Creating a workspace"
"$AADHI_REPO/platform/server/operator.sh" create-workspace --name "Stack check" --kind ORGANIZATION \
  --admin-email admin@example.com > /dev/null

say "BACKUP AND RESTORE"
"$AADHI_REPO/platform/backup/backup.sh"
"$AADHI_REPO/platform/backup/restore-test.sh"

say "MONITORS"
"$AADHI_REPO/platform/monitoring/write-monitors.sh"
cat "$AADHI_STATE/metrics/monitors.prom"
for quiet in aadhi_passport_unsigned_approvals aadhi_tenant_tables_unprotected \
  aadhi_approvals_on_ended_permission 'aadhi_role_reaches_too_far{service="replay"}'; do
  grep -qF "$quiet 0" "$AADHI_STATE/metrics/monitors.prom" || die "$quiet is not 0 on a new server"
done

say "THE LAST MINUTES"
# The workspace above is newer than the full copy that the first deployment made, so it is
# only in the change log.
in_database() {
  docker exec -i -u postgres "$(docker ps -q --filter label=com.docker.compose.project=aadhi-quant \
    --filter label=com.docker.compose.service=postgres)" psql -X -A -t -q -U aadhi_admin -d aadhi_quant -c "$1"
}
ship_everything() {
  local piece
  piece="$(in_database "SELECT pg_walfile_name(pg_switch_wal())")"
  for _ in $(seq 1 60); do
    [ ! -e "$AADHI_STATE/wal/$piece" ] || break
    sleep 1
  done
  "$AADHI_REPO/platform/backup/ship-log.sh"
  [ -s "/var/backups/aadhi/log/wal/$piece.gz.age" ] || die "piece $piece of the change log was not shipped"
}
ship_everything
AADHI_RECOVERY_CHECK_SQL="SELECT count(*) FROM control.tenants WHERE name = 'Stack check'" \
  "$AADHI_REPO/platform/backup/recover-to-latest.sh" --test | tee "$WORK/recovery.log"
grep -q "Check: 1$" "$WORK/recovery.log" || die "the newest workspace did not come back"

say "NEXT RELEASE"
export AADHI_RELEASE="$second"
# approve <commit>: what merging a change of platform/release does. The timer that starts
# follow-release.sh belongs to systemd and does not run here.
approve() {
  printf '%s\n' "$1" > "$ORIGIN/platform/release"
  git_check add platform/release
  git_check commit -q -m "release $1"
}
approve "$second"
"$AADHI_REPO/platform/server/follow-release.sh"
[ "$(tail -n 1 "$AADHI_STATE/releases.log" | cut -d' ' -f2)" = "$second" ] || die "the approved release is not running"
working

say "A RELEASE THAT DOES NOT START"
git_check commit -q --allow-empty -m "stack check, broken release"
broken="$(git_check rev-parse HEAD)"
for image in $AADHI_SERVICES web edge; do
  from="$AADHI_REGISTRY/$image:$second"
  [ "$image" != control ] || from="$REGISTRY_IMAGE" # not a service at all
  docker tag "$from" "$AADHI_REGISTRY/$image:$broken"
  docker push -q "$AADHI_REGISTRY/$image:$broken" >/dev/null
done
approve "$broken"
! "$AADHI_REPO/platform/server/follow-release.sh" || die "a broken release was reported as running"
[ "$(tail -n 1 "$AADHI_STATE/releases.log" | cut -d' ' -f2-)" = "$second --rollback" ] \
  || die "the server did not go back to the release before the broken one"
working
grep -q "^aadhi_release_not_running 1$" "$AADHI_STATE/metrics/release.prom" || die "the alert would stay silent"
"$AADHI_REPO/platform/server/follow-release.sh" # does not try the broken one again
[ "$(wc -l < "$AADHI_STATE/releases.log")" = 3 ] || die "the broken release was tried again"

say "ROLL BACK"
export AADHI_RELEASE="$first"
"$AADHI_REPO/platform/server/rollback.sh"
working
[ "$(tail -n 1 "$AADHI_STATE/releases.log" | cut -d' ' -f2-)" = "$first --rollback" ] \
  || die "the roll back was not recorded"
proven "[AT-32.05] [V3-16.03] a release was rolled back on a running stack and every service answered again"

say "THE DATABASE IS LOST"
# As in docs/runbooks/backups.md: recover into a new volume and start the same release on it.
"$AADHI_REPO/platform/server/operator.sh" create-workspace --name "Just before" --kind ORGANIZATION \
  --admin-email last@example.com > /dev/null
# How long until a change is safe? Nothing is hurried here: PostgreSQL closes the piece by
# itself. The timer that ships the pieces belongs to systemd and does not run here, so it is
# stood in for, and the minute it may wait is added.
changed_at="$(date +%s)"
piece="$(in_database "SELECT pg_walfile_name(pg_current_wal_lsn())")"
until [ -s "/var/backups/aadhi/log/wal/$piece.gz.age" ]; do
  [ "$(($(date +%s) - changed_at))" -lt 240 ] || die "a change was not safe within 5 minutes"
  sleep 10
  "$AADHI_REPO/platform/backup/ship-log.sh"
done
safe_after="$(($(date +%s) - changed_at))"
say "A change was safe after $safe_after seconds, and up to 60 more for the timer."
[ "$((safe_after + 60))" -le 300 ] || die "a change was not safe within 5 minutes"
lost_at="$(date +%s)"
docker ps -q --filter label=com.docker.compose.project=aadhi-quant | xargs docker rm -f >/dev/null
docker volume rm aadhi-quant_pgdata >/dev/null
"$AADHI_REPO/platform/backup/recover-to-latest.sh" --into aadhi-quant_pgdata_recovered
echo "AADHI_PGDATA_VOLUME=aadhi-quant_pgdata_recovered" >> "$AADHI_ETC/server.env"
"$AADHI_REPO/platform/server/deploy.sh" "$first" --rollback
working
[ "$(in_database "SELECT count(*) FROM control.tenants WHERE name IN ('Stack check', 'Just before')")" = 2 ] \
  || die "a workspace is missing after the recovery"
"$AADHI_REPO/platform/backup/ship-log.sh" --base
took="$(($(date +%s) - lost_at))"
say "Back from a lost database in $took seconds."
[ "$took" -le 3600 ] || die "the recovery took longer than the 60 minutes allowed"
proven "[AT-10.04] [V3-17.10] [V3-16.04] a backup was restored and a lost database came back, nothing missing, within 60 minutes; a change was safe within 5 (small database, pipeline machine)"

"$AADHI_REPO/platform/server/status.sh"
say "Every image starts, and deploy, backup, restore, next release, roll back and recovery work."
if [ -n "${STACK_RESULTS:-}" ]; then
  printf '<testsuites><testsuite name="stack-check">%s</testsuite></testsuites>\n' "$PROVEN" > "$STACK_RESULTS"
fi
