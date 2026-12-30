#!/usr/bin/env bash
# Do the records of the services agree with each other? For after a hard stop of the machine, a
# move or a recovery, and whenever somebody doubts it.
#
#   sudo platform/server/books.sh [<minutes>]
#
# Reads only, and shows counts only. What is younger than the minutes (5) may still be on its
# way from one service to another and is not counted. Ends with 1 when a rule is broken.
# It does not check the signatures of the Passport: its verifier does (docs/runbooks/incidents.md).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=platform/server/lib.sh
. "$HERE/lib.sh"
# shellcheck source=platform/backup/lib.sh
. "$HERE/../backup/lib.sh"

minutes="${1:-5}"
case "$minutes" in '' | *[!0-9]*) die "minutes: a whole number" ;; esac

found="$({
  printf "BEGIN TRANSACTION READ ONLY ISOLATION LEVEL REPEATABLE READ;\n"
  printf "SET LOCAL statement_timeout = '60s';\nSET LOCAL aadhi.settle = '%s minutes';\n" "$minutes"
  cat "$HERE/books.sql"
  printf "COMMIT;\n"
} | pg_tool psql -X -A -t -q -F ' ' -v ON_ERROR_STOP=1 -f -)"
[ "$(printf '%s\n' "$found" | wc -l)" -ge 15 ] || die "the check did not answer for every rule"

broken=0
while read -r count rule; do
  if [ "$count" = 0 ]; then
    printf 'ok      %s\n' "$rule"
  else
    printf 'BROKEN  %s: not so in %s places\n' "$rule" "$count"
    broken=1
  fi
done <<< "$found"
if [ "$broken" -eq 0 ]; then say "The records of all services agree."; else say "NOT ALL RECORDS AGREE"; fi
exit "$broken"
