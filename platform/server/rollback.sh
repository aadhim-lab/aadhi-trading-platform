#!/usr/bin/env bash
# Go back to the release that ran before the current one.
#
#   sudo platform/server/rollback.sh
#
# This starts the previous commit's images. It does not undo database migrations: every
# migration must keep the previous release working (add first, remove in a later release),
# which is what makes going back safe. If data itself must go back, restore a backup
# instead (docs/runbooks/backups.md).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=platform/server/lib.sh
. "$HERE/lib.sh"
need_root

RELEASES="$AADHI_STATE/releases.log"
[ -s "$RELEASES" ] || die "no release has been recorded on this server"
current="$(tail -n 1 "$RELEASES" | cut -d' ' -f2)"
# A deployment that failed is not in the list of releases: going back then means the newest
# release in the list, not the one before it.
started="$(cat "$AADHI_STATE/release-started" 2>/dev/null || true)"
if [ -n "$started" ] && [ "$started" != "$current" ]; then
  say "Going back from the failed deployment of $started to $current"
  exec "$HERE/deploy.sh" "$current" --rollback
fi
target="$(cut -d' ' -f2 "$RELEASES" | awk -v current="$current" '$0 != current { last = $0 } END { print last }')"
[ -n "$target" ] || die "there is no earlier release to go back to"

say "Going back from $current to $target"
exec "$HERE/deploy.sh" "$target" --rollback
