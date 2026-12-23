#!/usr/bin/env bash
# What is running on this server, in one screen.   sudo platform/server/status.sh
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=platform/server/lib.sh
. "$HERE/lib.sh"
need_root
load_server_env
AADHI_DOMAIN="$(brand_domain)"
AADHI_RELEASE="$(tail -n 1 "$AADHI_STATE/releases.log" 2>/dev/null | cut -d' ' -f2 || true)"
[ -n "$AADHI_RELEASE" ] || die "nothing has been deployed yet"
export AADHI_DOMAIN AADHI_RELEASE
say "Release $AADHI_RELEASE for $AADHI_DOMAIN"
compose ps --format 'table {{.Service}}\t{{.Status}}'
echo
cat "$AADHI_STATE/metrics/"*.prom 2>/dev/null | grep -v '^#' || say "no backup has run yet"
