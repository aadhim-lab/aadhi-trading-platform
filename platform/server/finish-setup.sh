#!/usr/bin/env bash
# The two things only the owner can give a new server: the public half of the backup key, and
# the mailbox that sends alerts. Run once, from your own computer:
#
#   ssh -t aadhi@<server> sudo /opt/aadhi/repo/platform/server/finish-setup.sh \
#     --mailbox <address> --smtp <mail server>:587 [--to <address>]
#
# It asks for the backup key and the mailbox password (which is not shown), signs in to the
# mail server and sends one test message, and only then saves them. Within a few minutes the
# server starts the approved release. Run it again to change the mailbox or its password.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=platform/server/lib.sh
. "$HERE/lib.sh"

usage() { die "usage: finish-setup.sh --mailbox <address> --smtp <mail server>:<port> [--to <address>]"; }
mailbox="" smtp="" to=""
while [ $# -gt 0 ]; do
  [ $# -ge 2 ] || usage
  case "$1" in
    --mailbox) mailbox="$2" ;;
    --smtp) smtp="$2" ;;
    --to) to="$2" ;;
    *) usage ;;
  esac
  shift 2
done
to="${to:-$mailbox}"
address='^[A-Za-z0-9._+-]+@[A-Za-z0-9.-]+$'
[[ "$mailbox" =~ $address && "$to" =~ $address && "$smtp" =~ ^[A-Za-z0-9.-]+:[0-9]+$ ]] || usage
need_root
[ -d "$AADHI_ETC/alertmanager" ] || die "this server was not prepared with bootstrap.sh"
umask 077

RECIPIENTS="$AADHI_ETC/backup-recipients.txt"
server_key=""
[ ! -s "$AADHI_ETC/restore-test.agekey" ] || server_key="$(age-keygen -y "$AADHI_ETC/restore-test.agekey")"
if grep '^age1' "$RECIPIENTS" 2>/dev/null | grep -qvxF "${server_key:-none}"; then
  say "The backup key is already here."
else
  printf 'Paste the PUBLIC backup key (it starts with age1) and press Enter: '
  IFS= read -r key
  key="${key//[[:space:]]/}"
  case "$key" in AGE-SECRET-KEY-*) die "that is the PRIVATE half. Keep it on your computer. Nothing was saved." ;; esac
  # age itself says whether it is a whole key, and whether the server's own key, if there is
  # one already, can stand next to it (two ordinary or two post-quantum keys).
  if [[ ! "$key" =~ ^age1[a-z0-9]+$ ]] || ! printf 'x' | age -r "$key" -o /dev/null 2>/dev/null; then
    die "that is not a public backup key. Nothing was saved."
  fi
  if [ -n "$server_key" ] && ! printf 'x' | age -r "$key" -r "$server_key" -o /dev/null 2>/dev/null; then
    die "this key is of another kind than the server's own (age1pq1... or age1...). Nothing was saved."
  fi
  (umask 022; printf '# the owner\n%s\n' "$key" >> "$RECIPIENTS")
  say "Saved the backup key."
fi

printf 'Password of %s (it is not shown while you type): ' "$mailbox"
IFS= read -rs password
echo
[ -n "$password" ] || die "no password given"
new="$AADHI_ETC/alertmanager/smtp-password.new"
trap 'rm -f "$new"' EXIT
printf '%s' "$password" > "$new"
unset password

say "Sending a test message to $to"
MAILBOX="$mailbox" SMTP="$smtp" MAIL_TO="$to" PASSWORD_FILE="$new" python3 -I - <<'PY' || die "the mail server did not accept this. The mailbox was not saved; run this again."
import os, smtplib, ssl, sys
from email.message import EmailMessage

host, port = os.environ["SMTP"].rsplit(":", 1)
message = EmailMessage()
message["From"], message["To"] = os.environ["MAILBOX"], os.environ["MAIL_TO"]
message["Subject"] = "Test: alerts from your server will arrive here"
message.set_content("This is a test. Alerts from your new server will come from this address.")
try:
    with smtplib.SMTP(host, int(port), timeout=30) as server:
        server.starttls(context=ssl.create_default_context())
        server.login(os.environ["MAILBOX"], open(os.environ["PASSWORD_FILE"]).read())
        server.send_message(message)
except (OSError, smtplib.SMTPException) as error:
    sys.exit(f"{type(error).__name__}: {error}")
PY

chown 65534:65534 "$new"
chmod 0400 "$new"
mv "$new" "$AADHI_ETC/alertmanager/smtp-password"
config="$AADHI_ETC/alertmanager/alertmanager.yml"
sed -e "s/owner@example\.com/$to/" -e "s/alerts@example\.com/$mailbox/" -e "s/smtp\.example\.com:587/$smtp/" \
  "$HERE/../monitoring/alertmanager.example.yml" > "$config.new"
chmod 0644 "$config.new"
mv "$config.new" "$config"
if [ -s "$AADHI_STATE/releases.log" ]; then
  docker ps -q --filter label=com.docker.compose.project=aadhi-quant \
    --filter label=com.docker.compose.service=alertmanager | xargs -r docker restart >/dev/null
  say "Done. Alerts use this mailbox from now on."
else
  say "Done. The server now starts the approved release by itself. That takes about 15 minutes."
fi
