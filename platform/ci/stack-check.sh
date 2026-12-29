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
# backup, deploy the next release, roll back, recover from a lost database, and move to a
# second machine. Building an image does not show that it starts; this does.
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
    [ ! -e "$WORK/move.log" ] || cat "$WORK/move.log"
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

say "No mailbox is set, so no customer gets email and there is no way out for it"
[ "$(cat "$AADHI_SECRETS_DIR/smtp_password")" = not-set ] || die "the mailbox password is not the placeholder"
docker exec -i "$(containers -q --filter label=com.docker.compose.service=control)" python - <<'PY' || die "the relay opened a way to a mail server that is not set"
import socket
from aadhi_control.settings import Settings
assert not Settings.from_env().can_send_email
for port in (25, 465, 587):
    with socket.create_connection(("sign-in-relay", 8000), 10) as relay:
        relay.sendall(f"CONNECT smtp.example.com:{port} HTTP/1.1\r\n\r\n".encode())
        assert b" 403 " in relay.recv(100), port
PY

say "Creating a workspace"
"$AADHI_REPO/platform/server/operator.sh" create-workspace --name "Stack check" --kind ORGANIZATION \
  --admin-email admin@example.com > /dev/null

in_database() {
  docker exec -i -u postgres "$(docker ps -q --filter label=com.docker.compose.project=aadhi-quant \
    --filter label=com.docker.compose.service=postgres)" psql -X -A -t -q -U aadhi_admin -d aadhi_quant -c "$1"
}

say "TESTERS"
# Two people are invited with one command, one of them is removed again, and nothing of that
# person is left. The other one stays.
"$AADHI_REPO/platform/server/operator.sh" invite-testers first@example.com second@example.com \
  > /tmp/testers.txt
[ "$(grep -c "accept-invitation?token=inv1" /tmp/testers.txt)" -eq 2 ] || die "two links were expected"
# Invited again: only the newest link works.
"$AADHI_REPO/platform/server/operator.sh" invite-testers First@example.com > /tmp/testers.txt
[ "$(in_database "SELECT count(*) FROM control.invitations
  WHERE email = 'first@example.com' AND status = 'PENDING'")" = 1 ] || die "the earlier invitation still works"
rm /tmp/testers.txt
echo second@example.com | AADHI_REMOVE_WAIT=1 "$AADHI_REPO/platform/server/remove-person.sh" second@example.com
AADHI_REMOVE_WAIT=1 "$AADHI_REPO/platform/server/remove-person.sh" --again
if echo second@example.com | "$AADHI_REPO/platform/server/remove-person.sh" second@example.com 2> /dev/null; then
  die "the removed person was still there"
fi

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
# The monitoring runs as another user and must be able to read every one of these files.
unreadable="$(find "$AADHI_STATE/metrics" -name '*.prom' ! -perm -o=r)"
[ -z "$unreadable" ] || die "the monitoring cannot read $unreadable"
# The targets of version 3.0 are measured: both uptimes have a number, and the services count.
measured=""
for _ in $(seq 1 60); do
  measured="$("$AADHI_REPO/platform/server/targets.sh" 2>/dev/null || true)"
  # Not the public address: this machine has no certificate that the probe would trust.
  if grep -Eq "Trading available .* [0-9.]+%" <<< "$measured" \
    && grep -Eq "requests that failed .* [0-9.]+%" <<< "$measured"; then break; fi
  sleep 5
done
printf '%s\n' "$measured"
grep -Eq "Platform available .* [0-9.]+%" <<< "$measured" || die "the platform's uptime is not measured"
grep -Eq "Trading available .* [0-9.]+%" <<< "$measured" || die "the uptime of trading is not measured"
grep -Eq "requests that failed .* [0-9.]+%" <<< "$measured" || die "the services do not count"

say "THE LAST MINUTES"
# The workspace above is newer than the full copy that the first deployment made, so it is
# only in the change log.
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

say "A NEW PASSWORD FOR THE SAME MAILBOX"
# Only the file changes and no setting, so compose alone would leave the old one in use.
control_reads() {
  docker exec "$(containers -q --filter label=com.docker.compose.service=control)" cat /run/secrets/smtp_password
}
printf 'an-earlier-one' > "$AADHI_SECRETS_DIR/smtp_password.new"
chown 10001:10001 "$AADHI_SECRETS_DIR/smtp_password.new"
chmod 0400 "$AADHI_SECRETS_DIR/smtp_password.new"
mv "$AADHI_SECRETS_DIR/smtp_password.new" "$AADHI_SECRETS_DIR/smtp_password"
docker restart "$(containers -q --filter label=com.docker.compose.service=control)" > /dev/null
[ "$(control_reads)" = an-earlier-one ] || die "control does not read the password that was put there"
"$AADHI_REPO/platform/server/customer-mailbox.sh" --off
[ "$(control_reads)" = not-set ] || die "control still has the earlier mailbox password"
working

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

say "A SECOND MACHINE"
# With its own disk and its own Docker. The two reach each other over SSH only.
docker builder prune -af >/dev/null # the second machine needs the room
docker build -q -t stack-check-second "$SOURCE/platform/ci/second-server" >/dev/null
mkdir -p "$WORK/raw/$first/platform"
cp -r "$SOURCE/platform/offsite" "$WORK/raw/$first/platform/"
docker run -d --privileged --name second-server --add-host old-server:host-gateway \
  -e AADHI_REGISTRY -v "$ORIGIN:/srv/origin:ro" -v "$WORK/raw:/srv/raw:ro" stack-check-second \
  dockerd --host=unix:///var/run/docker.sock >/dev/null
second() { docker exec -i second-server "$@"; }
for _ in $(seq 1 60); do ! second docker info >/dev/null 2>&1 || break; sleep 1; done
second install -m 0755 /dev/stdin /usr/local/bin/age < "$(command -v age)"
second install -m 0755 /dev/stdin /usr/local/bin/age-keygen < "$(command -v age-keygen)"
# Both machines fetch their images from the registry of this check, under the same name.
relay="$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.Gateway}}{{end}}' second-server)"
docker run -d --name stack-check-relay --network host --entrypoint socat stack-check-second \
  "TCP-LISTEN:5001,bind=$relay,fork,reuseaddr" TCP:127.0.0.1:5000 >/dev/null
docker exec -d second-server socat TCP-LISTEN:5000,bind=127.0.0.1,fork,reuseaddr TCP:old-server:5001
second bash -s <<PREPARE
set -euo pipefail
install -d -m 0750 $AADHI_ETC
install -d -m 0711 $AADHI_ETC/secrets
install -d -m 0755 $AADHI_ETC/alertmanager $AADHI_STATE $AADHI_STATE/metrics $AADHI_STATE/prometheus-targets
date -u > $AADHI_STATE/bootstrapped
git config --global --add safe.directory '*'
git clone -q /srv/origin $AADHI_REPO
PREPARE

say "THE NIGHTLY COPY ON ANOTHER SERVER"
# What the owner does: start it here, paste two lines there, bring the code back.
second install -d -m 0755 /run/sshd
second /usr/sbin/sshd -p 2222 -o PermitRootLogin=no -o PasswordAuthentication=no
others="$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' second-server)"
offsite="$AADHI_REPO/platform/offsite/copy-offsite.sh"
mkfifo "$WORK/code"
AADHI_RAW="file:///srv/raw" "$offsite" setup "$others:2222" < "$WORK/code" > "$WORK/offsite.log" &
setting_up=$!
exec 4> "$WORK/code"
for _ in $(seq 1 30); do ! grep -q "^Then paste" "$WORK/offsite.log" || break; sleep 1; done
grep -E "^(curl|bash) " "$WORK/offsite.log" > "$WORK/paste" || die "it did not say what to paste"
second bash -e < "$WORK/paste" | tee /dev/stderr | tail -n 1 >&4
wait "$setting_up" || { cat "$WORK/offsite.log"; die "the second location was not set up"; }
exec 4>&-
"$offsite"
stored="$(second sh -c 'ls /var/lib/aadhi-copies/copies/*.tar')"
newest="$(find /var/backups/aadhi -maxdepth 1 -name '20*Z' | sort | tail -n 1)"
second cat "$stored" | tar -xf - -C "$WORK"
diff -r "$newest" "$WORK/$(basename "$newest")" || die "the copy is not the backup"
"$AADHI_REPO/platform/backup/restore-test.sh" "$WORK/$(basename "$newest")"
"$offsite" | grep -q "made already" || die "a second copy was sent the same night"
# The key opens nothing but that one script: no shell, no files, no tunnel.
as_sender() {
  timeout 20 "$@" -o BatchMode=yes -o UserKnownHostsFile="$AADHI_ETC/offsite/known_hosts" -i "$AADHI_ETC/offsite/ssh"
}
! as_sender ssh -p 2222 "aadhi-copies@$others" cat /etc/passwd < /dev/null 2>/dev/null | grep -q root || die "the key opens a shell"
! as_sender scp -P 2222 "aadhi-copies@$others:$stored" "$WORK/stolen" < /dev/null 2>/dev/null || die "the key reads files"
second bash /usr/local/lib/aadhi-copies/receiver.sh remove
second test -s "$stored" || die "removing it took the copies along"
sed -i '/^AADHI_OFFSITE=/d' "$AADHI_ETC/server.env"

say "MOVE TO ANOTHER SERVER"
# docs/runbooks/move-to-another-server.md.
# This machine takes SSH the way bootstrap.sh leaves it: the operator, with a key.
id aadhi >/dev/null 2>&1 || useradd --create-home --shell /bin/bash aadhi
install -d -m 0700 -o aadhi -g aadhi /home/aadhi/.ssh
install -m 0600 -o aadhi -g aadhi /dev/null /home/aadhi/.ssh/authorized_keys
echo "ssh-ed25519 AAAAexample somebody@example" >> /home/aadhi/.ssh/authorized_keys
install -d -m 0755 /run/sshd
[ -s /etc/ssh/ssh_host_ed25519_key ] || ssh-keygen -q -t ed25519 -N '' -f /etc/ssh/ssh_host_ed25519_key
"$(command -v sshd)" -f /dev/null -p 2222 -h /etc/ssh/ssh_host_ed25519_key -o UsePAM=yes \
  -o PasswordAuthentication=no -o KbdInteractiveAuthentication=no -o PermitRootLogin=no -o AllowUsers=aadhi

# move: what the owner does. Start it on the new server, paste its line here, and give the
# code that this machine shows back to it.
move() {
  local line="" code result=0
  rm -f "$WORK/answers" "$WORK/move.log"
  mkfifo "$WORK/answers"
  second "$AADHI_REPO/platform/server/move.sh" from old-server:2222 < "$WORK/answers" > "$WORK/move.log" 2>&1 &
  local moving=$!
  exec 5> "$WORK/answers"
  for _ in $(seq 1 30); do
    line="$(grep "^$AADHI_REPO/platform/server/move.sh allow" "$WORK/move.log" || true)"
    [ -z "$line" ] || break
    sleep 1
  done
  [ -n "$line" ] || { cat "$WORK/move.log"; die "the new server did not say what to paste"; }
  code="$(bash -c "$line" | tee /dev/stderr | tail -n 1)"
  printf '%s\n' "$code" >&5
  wait "$moving" || result=$?
  exec 5>&-
  cat "$WORK/move.log"
  return "$result"
}
nothing_left() {
  [ ! -e /etc/sudoers.d/aadhi-move ] || die "the permission of the move is still there"
  [ "$(cat /home/aadhi/.ssh/authorized_keys)" = "ssh-ed25519 AAAAexample somebody@example" ] \
    || die "the operator's keys are not as they were"
  [ ! -e "$AADHI_STATE/move" ] || die "a key of the move is still on this server"
  ! second test -e "$AADHI_STATE/move" || die "a key of the move is still on the new server"
}
tenants="$(in_database "SELECT string_agg(tenant_id || name, ',' ORDER BY tenant_id) FROM control.tenants")"
keys="$(curl -ks --resolve "api.$DOMAIN:443:127.0.0.1" "https://api.$DOMAIN/v1/auth/jwks")"
certificate() { # certificate <command that reaches a machine>...
  "$@" sh -c "echo | openssl s_client -connect 127.0.0.1:443 -servername $DOMAIN 2>/dev/null | openssl x509 -noout -fingerprint"
}
shown="$(certificate env)"

# First a move that cannot work: something else has the new server's port 443.
docker exec -d second-server socat TCP-LISTEN:443,bind=127.0.0.1,fork TCP:127.0.0.1:1
! move || die "a move that cannot work was reported as done"
grep -q "Nothing was lost" "$WORK/move.log" || die "the old server was not told to carry on"
nothing_left
[ -z "$(second docker ps -aq)" ] || die "the new server was not emptied"
! second test -e "$AADHI_ETC/server.env" || die "settings were left on the new server"
working
second pkill -f TCP-LISTEN:443

# Then one that does.
moved_at="$(date +%s)"
move || die "the move failed"
say "Moved in $(($(date +%s) - moved_at)) seconds, the fetching of the images included."
nothing_left
[ -z "$(docker ps -q --filter label=com.docker.compose.project=aadhi-quant)" ] || die "the old platform still runs"
! "$AADHI_REPO/platform/server/deploy.sh" "$first" || die "the old server would start a second copy"
for url in "https://$DOMAIN/sign-in" "https://api.$DOMAIN/v1/auth/jwks"; do
  second curl -kfs -o /dev/null --resolve "$DOMAIN:443:127.0.0.1" --resolve "api.$DOMAIN:443:127.0.0.1" "$url" \
    || die "the new server does not answer $url"
done
[ "$(second curl -ks --resolve "api.$DOMAIN:443:127.0.0.1" "https://api.$DOMAIN/v1/auth/jwks")" = "$keys" ] \
  || die "the new server signs with other keys"
[ "$(certificate second)" = "$shown" ] || die "the certificate did not come along"
there="$(second sh -c "docker exec -u postgres \$(docker ps -q --filter label=com.docker.compose.service=postgres) \
  psql -X -A -t -q -U aadhi_admin -d aadhi_quant -c \"SELECT string_agg(tenant_id || name, ',' ORDER BY tenant_id) FROM control.tenants\"")"
[ -n "$tenants" ] || die "there was no workspace to compare"
[ "$there" = "$tenants" ] || die "the workspaces did not come along"
second "$AADHI_REPO/platform/backup/restore-test.sh"
second "$AADHI_REPO/platform/server/status.sh"
proven "[V3-16.03] the whole platform moved to another machine with its data, keys and certificate, and a move that failed left the old one running"

say "BACK AGAIN"
second sh -c 'docker ps -q | xargs docker stop' >/dev/null
"$AADHI_REPO/platform/server/move.sh" stay
working

say "A LOAD TEST THAT TOUCHES NOTHING"
# A short one: this machine is busy with everything else, so its times prove nothing here.
real="$(in_database "SELECT string_agg(tenant_id || name, ',' ORDER BY tenant_id) FROM control.tenants")"
pieces="$(find /var/backups/aadhi/log -type f | sort)"
"$AADHI_REPO/platform/server/load-window.sh" --people 16 --seconds 30 --orders 1 > "$WORK/load.log" || true
cat "$WORK/load.log"
python3 - "$(find "$AADHI_STATE/load" -name '*.json')" <<'PY' || die "the load test did not run to its end"
import json, sys
result = json.load(open(sys.argv[1]))
sys.exit(bool(result["stopped"] or result["failures"] or result["lost"]))
PY
grep -q "Every table of the real database is as it was" "$WORK/load.log" || die "the real database changed"
docker logs "$(docker ps -q --filter label=com.docker.compose.project=aadhi-quant \
  --filter label=com.docker.compose.service=alertmanager)" 2>&1 | sed -n '/^LOAD TEST /,$p' > "$WORK/load-panel.log"
for line in "The empty platform at the end of the test" "control: running, exit 0, out of memory false" \
  "Every table of the real database is as it was" "every service is ready" \
  "risk POST /internal/v1/risk/reservations: [0-9]* times, middle [0-9.]* ms" "processors: steal  *[0-9.]* %"; do
  grep -q "$line" "$WORK/load-panel.log" \
    || die "the log of the load test cannot be read without a terminal: $line"
done
[ "$(in_database "SELECT string_agg(tenant_id || name, ',' ORDER BY tenant_id) FROM control.tenants")" = "$real" ] \
  || die "the real database is not the one that runs"
[ "$(find /var/backups/aadhi/log -type f | sort)" = "$pieces" ] || die "the test got into the real change log"
! docker volume ls -q | grep -q load || die "a throwaway volume was left"
working
# As after a restart of the server half way: the mark is there and the wrong database runs.
echo "not the same" > "$AADHI_STATE/load-window"
! "$AADHI_REPO/platform/backup/backup.sh" || die "a throwaway database would be kept as a backup"
rm "$AADHI_STATE/load-window" && : > "$AADHI_STATE/load-window"
"$AADHI_REPO/platform/server/follow-release.sh"
[ ! -e "$AADHI_STATE/load-window" ] || die "the real platform was not put back"
working

"$AADHI_REPO/platform/server/status.sh"
say "Every image starts, and deploy, backup, restore, next release, roll back, recovery and a move work."
if [ -n "${STACK_RESULTS:-}" ]; then
  printf '<testsuites><testsuite name="stack-check">%s</testsuite></testsuites>\n' "$PROVEN" > "$STACK_RESULTS"
fi
