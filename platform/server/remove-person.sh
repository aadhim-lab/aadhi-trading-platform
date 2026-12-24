#!/usr/bin/env bash
# Remove a tester and everything they have in the platform (ADR 0045).
#
#   sudo platform/server/remove-person.sh a@example.com
#   sudo platform/server/remove-person.sh --again
#
# Only for a personal workspace; a member of an organization is removed in the app. It cannot
# be undone, so it asks for the address again. It takes eleven minutes: a sign-in that is open
# now ends within ten, and what it still wrote is deleted then.
#
# --again repeats the removals of the last 60 days. Run it after a backup was restored, because
# an older backup still holds the people removed since.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=platform/server/lib.sh
. "$HERE/lib.sh"
need_root
load_server_env
AADHI_DOMAIN="$(brand_domain)"
AADHI_RELEASE="$(tail -n 1 "$AADHI_STATE/releases.log" | cut -d' ' -f2)"
export AADHI_DOMAIN AADHI_RELEASE
# Which workspaces were removed, by ID only: no name and no address. It stands beside the
# secrets because everything there is in every backup and comes along in a move.
LIST="$AADHI_SECRETS_DIR/removed-people"

sql() { compose exec -T postgres psql -v ON_ERROR_STOP=1 -qAt -U aadhi_admin -d aadhi_quant "$@"; }
# Deletes a workspace and its person. A failure ends the script here, before anything is said
# to be removed.
remove() {
  local count
  count="$(sql -v tenant="$1" < "$HERE/remove-person.sql")" || die "the database refused: $1 is NOT removed"
  say "$1: $count rows deleted"
}

if [ "${1:-}" = --again ]; then
  [ -s "$LIST" ] || { say "Nobody was removed in the last 60 days."; exit 0; }
  while read -r _ tenant <&3; do
    remove "$tenant"
  done 3< "$LIST"
  exit 0
fi

email="$(printf '%s' "${1:-}" | tr '[:upper:]' '[:lower:]')"
case "$email" in
  *@*) ;;
  *) die "usage: remove-person.sh <email> | --again" ;;
esac
# The person's workspace, and any that they were invited to alone and never joined.
found="$(sql -v email="$email" <<'SQL'
SELECT DISTINCT t.kind, t.tenant_id
FROM control.tenants t
LEFT JOIN control.users u ON u.email = :'email'
WHERE EXISTS (SELECT 1 FROM control.memberships m
              WHERE m.tenant_id = t.tenant_id AND m.user_id = u.user_id AND m.status = 'ACTIVE')
   OR (t.kind = 'INDIVIDUAL'
       AND NOT EXISTS (SELECT 1 FROM control.memberships m WHERE m.tenant_id = t.tenant_id)
       AND EXISTS (SELECT 1 FROM control.invitations i WHERE i.tenant_id = t.tenant_id AND i.email = :'email'));
SQL
)"
[ -n "$found" ] || die "nobody with this address has a workspace or an invitation of their own"
if printf '%s\n' "$found" | grep -q '^ORGANIZATION|'; then
  die "this person belongs to an organization: its administrator removes them in the app"
fi

say "This deletes $email and everything they did here. It cannot be undone."
printf 'Type the address again to go on: '
read -r typed
[ "$typed" = "$1" ] || die "the addresses differ, so nothing was removed"

umask 077
touch "$LIST"
oldest="$(date -u -d '60 days ago' +%Y-%m-%d)"
awk -v oldest="$oldest" '$1 >= oldest' "$LIST" > "$LIST.new"
printf '%s\n' "$found" | while IFS='|' read -r _ tenant; do
  printf '%s %s\n' "$(date -u +%Y-%m-%d)" "$tenant"
done >> "$LIST.new"
mv "$LIST.new" "$LIST"

sweep() {
  local tenant
  while IFS='|' read -r _ tenant <&3; do
    remove "$tenant"
  done 3< <(printf '%s\n' "$found")
}
sweep
say "$email can't sign in any more. Waiting until open sessions have ended"
sleep "${AADHI_REMOVE_WAIT:-660}"
sweep
say "$email is removed. Backups made before now are deleted within 35 days."
say "Making a new backup, so that the newest one no longer holds them"
bash "${AADHI_BACKUP:-$HERE/../backup/backup.sh}"
