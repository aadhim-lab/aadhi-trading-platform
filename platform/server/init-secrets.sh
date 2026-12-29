#!/usr/bin/env bash
# Make every secret this server needs, on the server, once.
#
#   sudo platform/server/init-secrets.sh
#
# Secrets are files under /etc/aadhi/secrets. They are made here and never leave the server
# except inside an encrypted backup. A file that exists is never replaced, so running this
# again only adds what is missing (for example after a new service is added). To change a
# secret on purpose, follow docs/runbooks/secrets.md.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=platform/server/lib.sh
. "$HERE/lib.sh"
need_root
umask 077

SERVICE_UID=10001   # the user every service image runs as
EXPORTER_UID=65534  # the database exporter

install -d -m 0711 "$AADHI_SECRETS_DIR"
made=0

# put <name> <owner uid>: write standard input to the secret file unless it exists.
put() {
  local file="$AADHI_SECRETS_DIR/$1"
  if [ -s "$file" ]; then cat >/dev/null; return 0; fi
  cat > "$file.new"
  [ -s "$file.new" ] || { rm -f "$file.new"; die "could not make $1"; }
  chown "$2:$2" "$file.new"
  chmod 0400 "$file.new"
  mv "$file.new" "$file"
  made=$((made + 1))
  say "made $1"
}
random() { openssl rand -hex 32; }

random | put postgres_admin_password 0
random | put postgres_monitor_password "$EXPORTER_UID"
random | put redis_password "$SERVICE_UID"

# Sign-in tokens are signed with this key; people's second-factor secrets are encrypted
# with the data key.
openssl genpkey -algorithm ed25519 | put control_signing_key "$SERVICE_UID"
openssl rand -base64 32 | put control_data_key "$SERVICE_UID"
# The risk service signs every halt (kill switch) with its own key.
openssl genpkey -algorithm ed25519 | put risk_signing_key "$SERVICE_UID"

# The password of the mailbox for customers' alerts. Only the owner has it
# (customer-mailbox.sh); until then this word means that there is none, and no email is sent.
printf 'not-set' | put smtp_password "$SERVICE_UID"

for service in $AADHI_SERVICES; do
  # Each service signs in to the database as its own role, with its own password.
  if [ ! -s "$AADHI_SECRETS_DIR/database_url_$service" ]; then
    printf 'postgresql://svc_%s:%s@postgres:5432/aadhi_quant\n' "$service" "$(random)" \
      | put "database_url_$service" "$SERVICE_UID"
  fi
  # Its secret buys a short-lived service token from control (control has one too, for
  # the events it sends itself).
  random | put "service_secret_$service" "$SERVICE_UID"
done

# The control service keeps only the hash of each service's secret. Rebuilt every time so
# that it always matches the secret files.
{
  printf '{'
  first=1
  for service in $AADHI_SERVICES; do
    digest="$(tr -d '\n' < "$AADHI_SECRETS_DIR/service_secret_$service" | sha256sum | cut -d' ' -f1)"
    [ "$first" -eq 1 ] || printf ','
    first=0
    printf '"%s":"%s"' "$service" "$digest"
  done
  printf '}\n'
} > "$AADHI_SECRETS_DIR/control_service_secret_hashes.new"
chown "$SERVICE_UID:$SERVICE_UID" "$AADHI_SECRETS_DIR/control_service_secret_hashes.new"
chmod 0400 "$AADHI_SECRETS_DIR/control_service_secret_hashes.new"
mv "$AADHI_SECRETS_DIR/control_service_secret_hashes.new" "$AADHI_SECRETS_DIR/control_service_secret_hashes"

# The Decision Passport signing keys are made by the passport service's own tool, from the
# image of the release being deployed (deploy.sh passes it).
if [ ! -s "$AADHI_SECRETS_DIR/passport_keys" ]; then
  image="${1:-}"
  [ -n "$image" ] || die "passport keys are missing: run as  init-secrets.sh <registry>/passport:<commit>"
  docker run --rm --network none --read-only "$image" python -m aadhi_passport.keys new \
    | put passport_keys "$SERVICE_UID"
fi

# The key that lets this server prove its own backups can be restored. Backups are also
# encrypted for the owner's key, which is never on the server (docs/runbooks/backups.md).
if [ ! -s "$AADHI_ETC/restore-test.agekey" ]; then
  # A backup cannot be encrypted for a post-quantum key and an ordinary one together, so the
  # server's key is of the owner's kind.
  kind=()
  if grep -q '^age1pq1' "$AADHI_ETC/backup-recipients.txt" 2>/dev/null; then kind=(-pq); fi
  age-keygen "${kind[@]}" -o "$AADHI_ETC/restore-test.agekey" 2>/dev/null || die "could not make the restore-test key"
  chmod 0400 "$AADHI_ETC/restore-test.agekey"
  made=$((made + 1))
  say "made the restore-test key"
fi
# Its public half is a reader of every backup, next to the owner's key.
restore_public="$(age-keygen -y "$AADHI_ETC/restore-test.agekey")"
if ! grep -qxF "$restore_public" "$AADHI_ETC/backup-recipients.txt" 2>/dev/null; then
  ( umask 022; printf '# this server, for the nightly restore test\n%s\n' "$restore_public" >> "$AADHI_ETC/backup-recipients.txt" )
fi

say "Secrets are complete ($made new)."
