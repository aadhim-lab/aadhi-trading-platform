#!/usr/bin/env bash
# Operator commands, run inside the container of the service they belong to.
#
#   sudo platform/server/operator.sh create-workspace --name "Acme Capital" --kind ORGANIZATION --admin-email a@example.com
#   sudo platform/server/operator.sh invite-testers a@example.com b@example.com
#   sudo platform/server/operator.sh reset-mfa --email a@example.com
#   sudo platform/server/operator.sh make-personal --email a@example.com
#   sudo platform/server/operator.sh allow-own-use-prices --email a@example.com
#   sudo platform/server/operator.sh withdraw-own-use-prices --email a@example.com
#   sudo platform/server/operator.sh permits list
#   sudo platform/server/operator.sh permits suspend --connector SIM --reason "..." --by "your name"
#
# "permits" belongs to the risk service: which connectors and legal rules are in force
# (docs/runbooks/connectors-and-legal-rules.md). It keeps its own history.
#
# The other commands belong to the control service. The beta is by invitation:
# create-workspace prints the one-time invitation for the first person of a workspace. Each
# of them is written to that workspace's audit trail.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=platform/server/lib.sh
. "$HERE/lib.sh"
need_root
load_server_env
case "${1:-}" in
  create-workspace | invite-testers | reset-mfa | make-personal | allow-own-use-prices | withdraw-own-use-prices | permits) ;;
  *) die "usage: operator.sh create-workspace ... | invite-testers <email>... | reset-mfa ... | make-personal ... | allow-own-use-prices ... | withdraw-own-use-prices ... | permits list|suspend|allow ..." ;;
esac
AADHI_DOMAIN="$(brand_domain)"
AADHI_RELEASE="$(tail -n 1 "$AADHI_STATE/releases.log" | cut -d' ' -f2)"
export AADHI_DOMAIN AADHI_RELEASE
if [ "$1" = permits ]; then
  compose exec -T risk python -m aadhi_risk.cli "$@"
  exit 0
fi
if [ "$1" = invite-testers ]; then
  shift
  compose exec -T control python -m aadhi_control.cli invite-testers --web "https://$AADHI_DOMAIN" "$@"
  # The new invitation replaces earlier ones that nobody has used, so only the newest link works.
  for email in "$@"; do
    compose exec -T postgres psql -v ON_ERROR_STOP=1 -q -U aadhi_admin -d aadhi_quant -v email="$email" <<'SQL'
UPDATE control.invitations i SET status = 'REVOKED'
WHERE i.email = lower(:'email') AND i.status = 'PENDING' AND i.notice_required
  AND EXISTS (SELECT 1 FROM control.invitations newer
              WHERE newer.email = i.email AND newer.notice_required AND newer.invitation_id > i.invitation_id);
SQL
  done
  exit 0
fi
compose exec -T control python -m aadhi_control.cli "$@"
