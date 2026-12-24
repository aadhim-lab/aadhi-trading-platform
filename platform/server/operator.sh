#!/usr/bin/env bash
# Operator commands of the control service, run inside its container.
#
#   sudo platform/server/operator.sh create-workspace --name "Acme Capital" --kind ORGANIZATION --admin-email a@example.com
#   sudo platform/server/operator.sh invite-testers a@example.com b@example.com
#   sudo platform/server/operator.sh reset-mfa --email a@example.com
#   sudo platform/server/operator.sh make-personal --email a@example.com
#   sudo platform/server/operator.sh allow-own-use-prices --email a@example.com
#   sudo platform/server/operator.sh withdraw-own-use-prices --email a@example.com
#
# The beta is by invitation: create-workspace prints the one-time invitation for the first
# person of a workspace. Every command is written to that workspace's audit trail.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=platform/server/lib.sh
. "$HERE/lib.sh"
need_root
load_server_env
case "${1:-}" in
  create-workspace | invite-testers | reset-mfa | make-personal | allow-own-use-prices | withdraw-own-use-prices) ;;
  *) die "usage: operator.sh create-workspace ... | invite-testers <email>... | reset-mfa ... | make-personal ... | allow-own-use-prices ... | withdraw-own-use-prices ..." ;;
esac
AADHI_DOMAIN="$(brand_domain)"
AADHI_RELEASE="$(tail -n 1 "$AADHI_STATE/releases.log" | cut -d' ' -f2)"
export AADHI_DOMAIN AADHI_RELEASE
if [ "$1" = invite-testers ]; then
  shift
  # A new invitation replaces an earlier one that nobody has used, so only the newest link works.
  for email in "$@"; do
    compose exec -T postgres psql -v ON_ERROR_STOP=1 -q -U aadhi_admin -d aadhi_quant -v email="$email" <<'SQL'
UPDATE control.invitations SET status = 'REVOKED'
WHERE email = lower(:'email') AND status = 'PENDING' AND notice_required;
SQL
  done
  set -- invite-testers --web "https://$AADHI_DOMAIN" "$@"
fi
compose exec -T control python -m aadhi_control.cli "$@"
