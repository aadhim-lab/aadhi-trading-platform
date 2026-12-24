#!/usr/bin/env bash
# Move this server to the release that is approved on main. Started by aadhi-release.timer.
#
#   sudo platform/server/follow-release.sh
#
# The approved release is the commit in platform/release on main, so releasing means merging
# a pull request that changes that file. The server asks GitHub; nothing outside can reach
# into the server, and no key to it is stored anywhere (docs/adr/0041-the-server-fetches-its-release.md).
#
# If the release does not start, the server goes back to the one before and does not try the
# same commit again. The alert ReleaseNotRunning then says so.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=platform/server/lib.sh
. "$HERE/lib.sh"

running() { tail -n 1 "$AADHI_STATE/releases.log" 2>/dev/null | cut -d' ' -f2 || true; }

# not_running <0|1>: what the alert reads.
not_running() {
  local file="$AADHI_STATE/metrics/release.prom"
  mkdir -p "$AADHI_STATE/metrics"
  printf '# HELP aadhi_release_not_running 1 while the approved release is not the one that runs\n# TYPE aadhi_release_not_running gauge\naadhi_release_not_running %s\n' "$1" > "$file.tmp"
  mv "$file.tmp" "$file"
}

# In a function, because a deployment replaces this file while it runs.
main() {
  need_root
  [ -f "$AADHI_STATE/bootstrapped" ] || die "this server was not prepared with bootstrap.sh"
  if [ -e "$AADHI_STATE/load-window" ]; then
    "$HERE/load-window.sh" --put-back # does nothing while that window is open
    return 0
  fi
  if [ -e "$AADHI_STATE/moving-in" ] || [ -e "$AADHI_STATE/moved-away" ]; then
    say "The platform is being moved or has moved (move.sh). Nothing was deployed."
    return 0
  fi
  if [ ! -s "$AADHI_ETC/server.env" ] || [ ! -s "$AADHI_ETC/alertmanager/alertmanager.yml" ] \
    || ! grep -q '^age1' "$AADHI_ETC/backup-recipients.txt" 2>/dev/null; then
    say "Waiting for the owner to run finish-setup.sh. Nothing was deployed."
    return 0
  fi
  load_server_env

  local commit followed="$AADHI_STATE/release-followed" image
  git -C "$AADHI_REPO" fetch --quiet origin main
  commit="$(git -C "$AADHI_REPO" show origin/main:platform/release | grep -v -e '^#' -e '^[[:space:]]*$' || true)"
  if [ -z "$commit" ]; then
    say "No release is approved yet."
    return 0
  fi
  [[ "$commit" =~ ^[0-9a-f]{40}$ ]] || die "platform/release on main must hold one full commit"

  if [ "$commit" = "$(running)" ]; then
    not_running 0
    return 0
  fi
  not_running 1
  if [ "$commit" = "$(cat "$followed" 2>/dev/null || true)" ]; then
    say "$commit was tried before and is not running. It is not tried again."
    return 0
  fi
  # An older release without this script would leave the server unable to follow the next one.
  git -C "$AADHI_REPO" cat-file -e "$commit:platform/server/follow-release.sh" 2>/dev/null \
    || die "$commit is unknown or older than this way of releasing"
  for image in $AADHI_SERVICES web edge; do
    docker pull -q "$AADHI_REGISTRY/$image:$commit" >/dev/null 2>&1 \
      || die "the image of $image for $commit cannot be fetched: build it first (Actions, Images)"
  done

  say "Moving from $(running) to $commit"
  if "$HERE/deploy.sh" "$commit"; then
    printf '%s\n' "$commit" > "$followed"
    not_running 0
    return 0
  fi
  if [ "$(cat "$AADHI_STATE/release-started" 2>/dev/null || true)" != "$commit" ]; then
    die "the deployment stopped before anything changed. It is tried again."
  fi
  [ -n "$(running)" ] || die "the first deployment did not finish. It is tried again."
  printf '%s\n' "$commit" > "$followed"
  "$HERE/rollback.sh" || die "$commit did not start, and going back failed too"
  die "$commit did not start. The release before it runs again."
}

main
exit 0
