#!/usr/bin/env bash
# How busy this machine was, and how much of its processors the host gave to somebody else.
#
#   platform/server/machine.sh [<minutes> [<moment>]]   as root; the last 60 minutes otherwise
#   platform/server/machine.sh --load-test              during the newest load test, and an hour
#                                                       before it for comparison
#
# The load test says what is slow and not why. Prometheus watches the machine all the time, also
# during a load test, so what it saw then can be asked for later. The figures are of the whole
# machine: nothing of any workspace is in them.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=platform/server/lib.sh
. "$HERE/lib.sh"
need_root

prometheus="$(containers -q --filter label=com.docker.compose.service=prometheus)"
[ -n "$prometheus" ] || die "Prometheus is not running"

# After a start it reads its records for a while before it answers.
for _ in $(seq 1 15); do
  if docker exec "$prometheus" wget -q -T 2 -O /dev/null http://localhost:9090/-/ready 2>/dev/null; then break; fi
  sleep 2
done

# line <what> <unit> <query>: one number, over the minutes before the moment.
line() {
  local got
  got="$(docker exec "$prometheus" promtool query instant --time="$MOMENT" http://localhost:9090 "$3" 2>/dev/null \
    | sed -nE 's/^.* => ([^ ]+) @.*$/\1/p' | head -n 1 || true)"
  if [ -z "$got" ] || [ "$got" = NaN ]; then got="no data"; else got="$(printf '%.2f' "$got")$2"; fi
  printf '%-46s %12s\n' "$1" "$got"
}

# measured <minutes> <moment>
measured() {
  local over="[$1m]" mode
  MOMENT="$2"
  say "The machine in the $1 minutes up to $MOMENT"
  for mode in user system softirq iowait steal idle; do
    line "processors: $mode" " %" "100 * avg(rate(node_cpu_seconds_total{mode=\"$mode\"}$over))"
  done
  line "processors: steal, worst minute" " %" "max_over_time((100 * avg(rate(node_cpu_seconds_total{mode=\"steal\"}[1m])))[${1}m:15s])"
  line "work waited for a processor" " % of the time" "100 * rate(node_pressure_cpu_waiting_seconds_total$over)"
  line "work waited for the disk" " % of the time" "100 * rate(node_pressure_io_waiting_seconds_total$over)"
  line "one write to the disk" " ms" "1000 * sum(rate(node_disk_write_time_seconds_total$over)) / sum(rate(node_disk_writes_completed_total$over))"
  line "one flush of the disk" " ms" "1000 * sum(rate(node_disk_flush_requests_time_seconds_total$over)) / sum(rate(node_disk_flush_requests_total$over))"
  line "changes of task" " a second" "sum(rate(node_context_switches_total$over))"
  line "memory available, least" " %" "100 * min_over_time((node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes)[${1}m:15s])"
}

if [ "${1:-}" = --load-test ]; then
  newest="$(find "$AADHI_STATE/load" -name '*.json' -size +0 2>/dev/null | sort | tail -n 1)"
  [ -n "$newest" ] || { say "No load test has run on this server."; exit 0; }
  began="$(jq -er .began "$newest")"
  # The first minutes only make the workspace: what is asked for is the part under load.
  minutes="$(jq -er '[(.load.seconds / 60 | floor), 1] | max' "$newest")"
  ended="$(($(date -d "$began" +%s) + $(jq -er '.took_seconds | floor' "$newest")))"
  measured "$minutes" "$(date -u -d "@$ended" +%Y-%m-%dT%H:%M:%SZ)"
  measured "$minutes" "$(date -u -d "@$((ended - 3600))" +%Y-%m-%dT%H:%M:%SZ)"
else
  minutes="${1:-60}"
  [[ "$minutes" =~ ^[0-9]{1,5}$ ]] || die "usage: machine.sh [<minutes> [<moment>]] | --load-test"
  measured "$minutes" "$(date -u ${2:+-d "$2"} +%Y-%m-%dT%H:%M:%SZ)"
fi
