#!/usr/bin/env bash
# The mailbox that sends customers the alerts they asked for by email (ADR 0087). It must not
# be the one of the server's own alarms (finish-setup.sh): a sending limit reached by customers'
# mail would silence those. From your own computer:
#
#   ssh -t aadhi@<server> sudo /opt/aadhi/repo/platform/server/customer-mailbox.sh \
#     --mailbox <address> --smtp <mail server> [--to <address for the test message>]
#   ssh -t aadhi@<server> sudo /opt/aadhi/repo/platform/server/customer-mailbox.sh --off
#
# It asks for the password (which is not shown), signs in to the mail server on port 465, sends
# one test message, and only then saves the mailbox and starts the running release again with it.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=platform/server/lib.sh
. "$HERE/lib.sh"

usage() { die "usage: customer-mailbox.sh --mailbox <address> --smtp <mail server> [--to <address>] | --off"; }
mailbox="" smtp="" to="" off=""
while [ $# -gt 0 ]; do
  case "$1" in
    --off) off=1; shift; continue ;;
    --mailbox | --smtp | --to) [ $# -ge 2 ] || usage ;;
    *) usage ;;
  esac
  case "$1" in
    --mailbox) mailbox="$2" ;;
    --smtp) smtp="$2" ;;
    --to) to="$2" ;;
  esac
  shift 2
done
need_root
umask 077
settings="$AADHI_ETC/server.env"
file="$AADHI_SECRETS_DIR/smtp_password"
[ -f "$settings" ] || die "$settings is missing"
new="$(mktemp "$AADHI_ETC/.mailbox.XXXXXX")"
trap 'rm -f "$new" "$settings.new"' EXIT

if [ -n "$off" ]; then
  [ -z "$mailbox$smtp$to" ] || usage
  printf 'not-set' > "$new"
else
  to="${to:-$mailbox}"
  address='^[A-Za-z0-9._+-]+@[A-Za-z0-9.-]+$'
  [[ "$mailbox" =~ $address && "$to" =~ $address && "$smtp" =~ ^[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$ ]] || usage
  if grep -qF "auth_username: $mailbox" "$AADHI_ETC/alertmanager/alertmanager.yml" 2>/dev/null; then
    die "this mailbox sends the server's own alarms. Use another one, so that customers' mail can never silence them."
  fi
  printf 'Password of %s (it is not shown while you type): ' "$mailbox"
  IFS= read -rs password
  echo
  [ -n "$password" ] || die "no password given"
  printf '%s' "$password" > "$new"
  unset password
  say "Sending a test message to $to"
  MAILBOX="$mailbox" SMTP="$smtp" MAIL_TO="$to" PASSWORD_FILE="$new" python3 -I - <<'PY' || die "the mail server did not accept this. Nothing was changed; run this again."
import os, smtplib, ssl, sys
from email.message import EmailMessage

message = EmailMessage()
message["From"], message["To"] = os.environ["MAILBOX"], os.environ["MAIL_TO"]
message["Subject"] = "Test: customers' alerts will come from this address"
message.set_content("This is a test. People who switch on alerts by email will get them from here.")
try:
    with smtplib.SMTP_SSL(os.environ["SMTP"], 465, timeout=30, context=ssl.create_default_context()) as server:
        server.login(os.environ["MAILBOX"], open(os.environ["PASSWORD_FILE"]).read())
        server.send_message(message)
except (OSError, smtplib.SMTPException) as error:
    sys.exit(f"{type(error).__name__}: {error}")
PY
fi

chown 10001:10001 "$new" # the user every service image runs as
chmod 0400 "$new"
cp -p "$settings" "$settings.new"
{
  grep -vE '^AADHI_SMTP_(HOST|USERNAME)=' "$settings" || true
  [ -n "$off" ] || printf 'AADHI_SMTP_HOST=%s\nAADHI_SMTP_USERNAME=%s\n' "$smtp" "$mailbox"
} > "$settings.new"
mv "$new" "$file"
mv "$settings.new" "$settings"

if [ -s "$AADHI_STATE/releases.log" ]; then
  say "Saved. Starting the running release again with it"
  "$HERE/deploy.sh" "$(tail -n 1 "$AADHI_STATE/releases.log" | cut -d' ' -f2)"
  # A new password behind the same settings is no change to compose, and a running container
  # keeps the file it was started with.
  control="$(containers -q --filter label=com.docker.compose.service=control)"
  docker restart "$control" > /dev/null
  ready=""
  for _ in $(seq 1 60); do
    if docker exec "$control" python -c \
      "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/readyz', timeout=2).status == 200 else 1)" \
      > /dev/null 2>&1; then ready=1; break; fi
    sleep 2
  done
  [ -n "$ready" ] || die "the control service did not come back. Look at: docker logs $control"
  say "The control service uses the new mailbox settings."
else
  say "Saved. The first release will use it."
fi
