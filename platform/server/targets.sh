#!/usr/bin/env bash
# How the platform did against the targets of version 3.0, over the last 30 days or since the
# measuring began (platform/monitoring/targets.yml).   sudo platform/server/targets.sh
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=platform/server/lib.sh
. "$HERE/lib.sh"

prometheus="$(containers -q --filter label=com.docker.compose.service=prometheus)"
[ -n "$prometheus" ] || die "Prometheus is not running"

# value <rule>: its number now, or nothing.
value() {
  docker exec "$prometheus" promtool query instant http://localhost:9090 "$1" \
    | sed -nE 's/^.* => ([^ ]+) @.*$/\1/p' | head -n 1
}
# line <what> <rule> <target> <unit> <times>
line() {
  local got
  got="$(value "$2")"
  if [ -z "$got" ] || [ "$got" = NaN ]; then
    printf '%-52s %12s%s\n' "$1" "no data" "${3:+   target $3}"
  else
    printf '%-52s %12s%s\n' "$1" "$(awk -v v="$got" -v t="$5" 'BEGIN { printf "%.3f", v * t }')$4" "${3:+   target $3}"
  fi
}
seconds="$(value aadhi:measured_seconds)"
[ -n "$seconds" ] || die "nothing has been measured yet; try again in a few minutes"
printf 'Measured over %s days\n\n' "$(awk -v s="$seconds" 'BEGIN { printf "%.1f", s / 86400 }')"
line "Platform available (V3-17.03)" aadhi:api_availability "at least 99.9%" % 100
line "  minutes down" aadhi:api_down_seconds "at most 43.2 in 30 days" "" 0.0166666667
line "  requests that failed" aadhi:api_failed_share "" % 100
line "Trading available (V3-17.04)" aadhi:trading_availability "at least 99.95%" % 100
line "  minutes down" aadhi:trading_down_seconds "at most 21.6 in 30 days" "" 0.0166666667
line "  orders without an answer" aadhi:orders_unanswered_share "" % 100
real='{source!="SYNTHETIC"}'
line "Real prices on the screen in a second (V3-17.08)" "aadhi:screen_prices_within_a_second$real" "at least 95%" % 100
line "  95 of 100 were on the screen after" "aadhi:screen_price_lag_p95_seconds$real" "at most 1 s" " s" 1
line "  95 of 100 left the server after" "aadhi:price_age_p95_seconds$real" "" " s" 1
