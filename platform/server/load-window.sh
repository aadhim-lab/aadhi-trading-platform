#!/usr/bin/env bash
# Measure the load this server can carry, without touching what people have on it (AT-10.01).
#
#   platform/server/load-window.sh [options for tools/load/load_test.py]     as root
#
# The test makes a workspace and records that by design can never be deleted. So the platform
# is offline for about 20 minutes: it stops, the same release starts on an EMPTY database, an
# empty event bus and a folder of its own, the test runs against the public address, those are
# deleted, and the real platform starts again. That last part happens in every case: after an
# error, after a time limit, and by itself when the server restarts half way
# (follow-release.sh calls this script with --put-back).
#
# The result is one line of JSON in /var/lib/aadhi/load/, with no secret in it. The log beside
# it holds everything this script said, and what the empty platform had to say when the test
# ended, because those containers are deleted. In the end the log is also written to the log of
# the running alertmanager container, where the hosting panel shows it to whoever may read
# there. So nobody has to copy it out of a terminal.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=platform/server/lib.sh
. "$HERE/lib.sh"
# shellcheck source=platform/backup/lib.sh
. "$HERE/../backup/lib.sh"
umask 077

MARK="$AADHI_STATE/load-window"    # while it exists, the database that runs is not the real one
ROOM="$AADHI_STATE/load-room"      # the folder of the empty platform
RESULTS="$AADHI_STATE/load"
VOLUMES=(aadhi-quant_load_pgdata aadhi-quant_load_redpanda)
LIMIT="${AADHI_LOAD_MINUTES:-16}m" # the test stops itself before this

stop_everything() { containers -aq | xargs -r docker rm -f >/dev/null; } # the volumes stay

# used <name> <id>: the processor time of a container since it started, how long it was held back
# by a limit of its own, how often it had to read its own pages again from the disk because its
# memory was full, and how long it waited for a processor, for memory and for the disk.
used() {
  local group="/sys/fs/cgroup/system.slice/docker-$2.scope"
  [ -r "$group/cpu.stat" ] || return 0
  awk -v name="$1" '
    FILENAME ~ /cpu.stat$/ { cpu[$1] = $2 }
    FILENAME ~ /memory.stat$/ { memory[$1] = $2 }
    FILENAME ~ /memory.events$/ { event[$1] = $2 }
    FILENAME ~ /pressure$/ && $1 == "some" { kind = FILENAME; gsub(/.*\/|\.pressure$/, "", kind); sub(/.*total=/, ""); waited[kind] = $0 }
    END {
      printf "%s: used %.1f s of processor, held back %.1f s, at its memory limit %d times, reread %d pages, waited %.1f s for a processor, %.1f s for memory, %.1f s for the disk\n",
        name, cpu["usage_usec"] / 1e6, cpu["throttled_usec"] / 1e6, event["max"], memory["workingset_refault_file"],
        waited["cpu"] / 1e6, waited["memory"] / 1e6, waited["io"] / 1e6
    }' "$group/cpu.stat" "$group/memory.stat" "$group/memory.events" \
    "$group/cpu.pressure" "$group/memory.pressure" "$group/io.pressure"
}

# What the containers of the empty platform had to say, before they are deleted: whether one was
# killed or started again, its memory, its warnings, every kind of request that failed, the kinds
# that took longest and how long, and how busy the machine was meanwhile.
# Services write no secrets in their logs, and the proxy hides what follows a question mark.
troubles() {
  local id name
  say "The empty platform at the end of the test"
  timeout 30 docker stats --no-stream --format '{{.Name}} memory {{.MemUsage}}' | grep '^aadhi-quant-'
  containers -a --format '{{.ID}} {{.Label "com.docker.compose.service"}}' | sort -k2 | while read -r id name; do
    docker inspect -f "$name: {{.State.Status}}, exit {{.State.ExitCode}}, out of memory {{.State.OOMKilled}}, started again {{.RestartCount}} times" "$id"
    used "$name" "$(docker inspect -f '{{.Id}}' "$id")"
    if [ "$name" = edge ]; then
      timeout 60 docker logs "$id" 2>&1 | jq -rR 'fromjson? | select((.status // 0) >= 400)
        | "\(.status) \(.request.method) \(.request.uri | split("?")[0] | gsub("_01[0-9a-z]{24}"; "_*"))"' \
        | sort | uniq -c | sort -rn | head -n 15
    elif [[ " $AADHI_SERVICES " = *" $name "* ]]; then
      timeout 60 docker logs "$id" 2>&1 | grep -E '"level": "(WARNING|ERROR|CRITICAL)"|^[A-Za-z.]*(Error|Exception)\b' \
        | cut -c1-300 | tail -n 5
      # Of every kind of request: how often, the middle one and 95 of 100, in milliseconds.
      timeout 60 docker logs "$id" 2>&1 | grep '"duration_ms"' | jq -rRn --arg service "$name" '
        reduce (inputs | fromjson? | select(.message == "request" and .path != "/healthz" and .path != "/readyz")) as $r
          ({}; .["\($r.method) \($r.path | gsub("[a-z]+_[0-9a-zA-Z]{20,}"; "*"))"] += [$r.duration_ms])
        | to_entries | map(.value |= sort | .n = (.value | length)) | sort_by(-(.value | add)) | .[:6][]
        | "\($service) \(.key): \(.n) times, middle \(.value[.n / 2 | floor]) ms, 95 of 100 \(.value[.n * 0.95 | floor]) ms"'
    fi
  done
  timeout -k 5 90 "$HERE/machine.sh" --load-test # the real platform waits for this to end
}

# Puts the newest log where it can be read without a terminal on this server.
report() {
  local log
  log="$(find "$RESULTS" -name '*.log' 2>/dev/null | sort | tail -n 1)"
  [ -n "$log" ] || return 0
  sleep 1 # the last lines are still on their way into the file
  # Without what docker compose says about every container, which is most of the log: the panel
  # shows only the newest lines.
  { printf 'LOAD TEST %s\n' "$(basename "$log" .log)"; grep -vE '^( |NOTICE:)' "$log" | tail -n 260 | cut -c1-12000; } \
    | to_panel
}

# Runs in the end, whatever happened. It can be run again after an interruption.
put_back() {
  local commit now failed=0
  [ -e "$MARK" ] || return 0
  timers start # first: if this stops half way, the next look for a release tries it again
  troubles || true
  say "Putting the real platform back"
  docker rm -f aadhi-load-test >/dev/null 2>&1 || true
  stop_everything
  docker volume rm -f "${VOLUMES[@]}" >/dev/null
  rm -rf "$ROOM"
  commit="$(tail -n 1 "$AADHI_STATE/releases.log" | cut -d' ' -f2)"
  (
    load_server_env
    AADHI_DOMAIN="$(brand_domain)"
    export AADHI_DOMAIN AADHI_RELEASE="$commit"
    compose up -d --wait postgres
  )
  if [ -s "$MARK" ]; then
    now="$(row_counts)"
    if [ "$now" = "$(cat "$MARK")" ]; then
      say "Every table of the real database is as it was."
    else
      say "WARNING: THE REAL DATABASE IS NOT AS IT WAS. Compare it with the newest backup."
    fi
  fi
  rm -f "$MARK"
  "$HERE/deploy.sh" "$commit" --rollback || failed=1
  report || say "The log could not be passed on. It is in $RESULTS."
  return "$failed"
}

# The window is over only when its last line has reached the log and whoever called this.
# shellcheck disable=SC2317  # the trap in window calls it
finish() {
  put_back
  exec >&- 2>&-
  wait "$WRITER" || true
}

window() {
  local stamp commit result status=0 invitation program="$AADHI_REPO/tools/load/load_test.py" extra=()
  [ -s "$AADHI_STATE/releases.log" ] || die "the platform does not run on this server"
  [ ! -e "$AADHI_STATE/moved-away" ] || die "the platform moved to another server"
  [ ! -e "$MARK" ] || die "a window was interrupted. Run this with --put-back first."
  [ -f "$program" ] || die "this release has no load test"
  commit="$(tail -n 1 "$AADHI_STATE/releases.log" | cut -d' ' -f2)"
  mkdir -p "$RESULTS"
  stamp="$(date -u +%Y%m%dT%H%M%SZ)"
  # The writer lives on when this script is stopped or its reader goes away: without it the script could not even say
  # that it puts the real platform back.
  exec > >(trap '' INT TERM HUP PIPE; exec tee -a "$RESULTS/$stamp.log") 2>&1
  WRITER=$!
  "$HERE/../backup/backup.sh"

  say "The platform is offline from here on."
  timers pause
  trap finish EXIT
  trap 'exit 130' INT TERM HUP
  exec 8> "$BACKUP_DIR/.lock"
  flock -w 900 8 || die "a backup does not finish"
  containers --format '{{.ID}} {{.Label "com.docker.compose.service"}}' \
    | awk '$2 != "postgres" { print $1 }' | xargs -r docker stop -t 60 >/dev/null
  : > "$MARK"
  row_counts > "$MARK.new"
  mv "$MARK.new" "$MARK"
  exec 8>&-
  stop_everything
  docker volume rm -f "${VOLUMES[@]}" >/dev/null

  # An empty platform beside the real one: its own state, change log, backups and volumes.
  # Only the server's own secrets are the same, so that the same configuration runs.
  rm -rf "$ROOM"
  install -d -m 0755 "$ROOM" "$ROOM/state" "$ROOM/state/metrics" "$ROOM/state/prometheus-targets" "$ROOM/etc"
  cp -a "$AADHI_ETC/alertmanager" "$AADHI_ETC/backup-recipients.txt" "$ROOM/etc/"
  cp "$AADHI_STATE/bootstrapped" "$ROOM/state/"
  grep -vE '^(AADHI_PGDATA_VOLUME|AADHI_REDPANDA_VOLUME|AADHI_RATE_[A-Z_]*|AADHI_BACKUP_REMOTE|AADHI_OFFSITE|AADHI_SMTP_[A-Z]*)=' \
    "$AADHI_ETC/server.env" > "$ROOM/etc/server.env"
  cat >> "$ROOM/etc/server.env" <<ENV
AADHI_PGDATA_VOLUME=${VOLUMES[0]}
AADHI_REDPANDA_VOLUME=${VOLUMES[1]}
AADHI_RATE_PER_MINUTE=6000
AADHI_RATE_CHANGES_PER_MINUTE=6000
AADHI_RATE_SIGN_IN_PER_MINUTE=600
ENV
  in_the_room() {
    env AADHI_ETC="$ROOM/etc" AADHI_STATE="$ROOM/state" AADHI_BACKUP_DIR="$ROOM/backups" \
      AADHI_SECRETS_DIR="$AADHI_SECRETS_DIR" "$@"
  }
  mkdir "$ROOM/backups"
  say "Starting $commit on an empty database"
  in_the_room "$HERE/deploy.sh" "$commit"
  # Nobody needs a message about these minutes.
  containers -q --filter label=com.docker.compose.service=alertmanager | xargs -r docker stop >/dev/null
  invitation="$(in_the_room "$HERE/operator.sh" create-workspace --name "Load" --kind ORGANIZATION \
    --admin-email load@example.com | grep -E '^[^ ]{60,}$')"

  load_server_env
  AADHI_DOMAIN="$(brand_domain)"
  case "$AADHI_DOMAIN" in
    *.localhost) # the pipeline: this name and its certificate authority exist on that machine only
      docker run --rm --network none -v aadhi-quant_edge-data:/data:ro --entrypoint cat \
        "$(database_image)" /data/caddy/pki/authorities/local/root.crt > "$ROOM/ca.crt"
      chmod 0644 "$ROOM/ca.crt"
      extra=(--add-host "api.$AADHI_DOMAIN:127.0.0.1" -v "$ROOM/ca.crt:/ca.crt:ro" -e AADHI_LOAD_CA=/ca.crt)
      ;;
  esac
  result="$RESULTS/$stamp.json"
  say "Running the load test, $LIMIT at most"
  AADHI_LOAD_INVITATION="$invitation" timeout --kill-after=30 "$LIMIT" \
    docker run --rm --name aadhi-load-test --network host --read-only --cap-drop ALL \
    -e AADHI_LOAD_URL="https://api.$AADHI_DOMAIN" -e AADHI_LOAD_EMAIL=load@example.com -e AADHI_LOAD_INVITATION \
    "${extra[@]}" -v "$program:/load_test.py:ro" --entrypoint python \
    "$AADHI_REGISTRY/control:$commit" /load_test.py "$@" > "$result" || status=$?
  chmod 0644 "$result"
  say "The test ended with $status. Its result, also in $result:"
  cat "$result"
  exit "$status"
}

need_root
exec 6> "$AADHI_STATE/load.lock"
if [ "${1:-}" = "--put-back" ]; then
  flock -n 6 || exit 0 # a window is running
  put_back
else
  flock -n 6 || die "another window is running"
  window "$@"
fi
exit 0
