#!/usr/bin/env bash
# The owner's read-only Upstox token, for real share and futures prices in the owner's own
# workspace (ADR 0096). From your own computer:
#
#   ssh -t aadhi@<server> sudo /opt/aadhi/repo/platform/server/upstox-token.sh
#   ssh -t aadhi@<server> sudo /opt/aadhi/repo/platform/server/upstox-token.sh --check
#   ssh -t aadhi@<server> sudo /opt/aadhi/repo/platform/server/upstox-token.sh --off
#
# It asks for the token (which is not shown), tries it, prints what it can read, and saves it
# only when Upstox accepted it. --check tries the saved token again. --off deletes it here; to
# end it everywhere, press Revoke on Upstox's own page as well.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=platform/server/lib.sh
. "$HERE/lib.sh"

mode="${1:-}"
{ [ $# -le 1 ] && [[ "$mode" =~ ^(--check|--off)?$ ]]; } || die "usage: upstox-token.sh [--check | --off]"
need_root
umask 077
file="$AADHI_SECRETS_DIR/upstox_token"
[ -d "$AADHI_SECRETS_DIR" ] || die "$AADHI_SECRETS_DIR is missing"

if [ "$mode" = --off ]; then
  rm -f "$file"
  say "The token is deleted from this server. Press Revoke on Upstox's page to end it."
  exit 0
fi

if [ "$mode" = --check ]; then
  [ -s "$file" ] || die "no token is saved"
  candidate="$file"
else
  candidate="$(mktemp "$AADHI_SECRETS_DIR/.upstox.XXXXXX")"
  trap 'rm -f "$candidate"' EXIT
  printf 'Upstox Analytics Token (it is not shown while you paste it, then press Enter): '
  IFS= read -rs token
  echo
  [ -n "$token" ] || die "no token given"
  printf '%s' "$token" > "$candidate"
  unset token
fi

data="$(containers -q --filter label=com.docker.compose.service=data)"
[ -n "$data" ] || die "the data service is not running. Nothing was changed."
say "Asking Upstox what this token can read"
# The token goes in through standard input: a command line can be read by others.
docker exec -i "$data" python -m aadhi_adapter_upstox.check < "$candidate" \
  || die "Upstox did not accept the token or could not be read. Nothing was changed."

if [ "$mode" != --check ]; then
  chown 10001:10001 "$candidate" # the user every service image runs as
  chmod 0400 "$candidate"
  mv "$candidate" "$file"
  say "Saved. You can pass the report above on: it holds no prices and not the token."
fi
