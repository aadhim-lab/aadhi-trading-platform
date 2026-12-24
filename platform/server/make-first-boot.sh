#!/usr/bin/env bash
# Print the script that a NEW server runs by itself after its system was installed.
#
#   platform/server/make-first-boot.sh --repository <owner>/<name> --commit <full commit> \
#     --ssh-key "<public key>" --notices <address> [--backup-key <public age key>]
#
# Give the result to the server's provider as the script to run after installing Ubuntu
# 24.04 (docs/runbooks/first-deploy.md). It holds no secret. It puts the key of the owner on
# the server, fetches exactly that commit and runs bootstrap.sh, which closes every port
# except SSH, 80 and 443. It deploys nothing.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=platform/server/lib.sh
. "$HERE/lib.sh"

usage() { die "usage: make-first-boot.sh --repository <owner>/<name> --commit <commit> --ssh-key <public key> --notices <address> [--backup-key <public age key>]"; }
repository="" commit="" ssh_key="" notices="" backup_key=""
while [ $# -gt 0 ]; do
  [ $# -ge 2 ] || usage
  case "$1" in
    --repository) repository="$2" ;;
    --commit) commit="$2" ;;
    --ssh-key) ssh_key="$2" ;;
    --notices) notices="$2" ;;
    --backup-key) backup_key="$2" ;;
    *) usage ;;
  esac
  shift 2
done
# Everything below goes into a script that runs as root, so only plain characters pass.
[[ "$repository" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || usage
[[ "$commit" =~ ^[0-9a-f]{40}$ ]] || usage
[[ "$ssh_key" =~ ^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp256)\ [A-Za-z0-9+/=]+(\ [A-Za-z0-9@._-]+)?$ ]] \
  || die "--ssh-key must be one public key: its type, the key and a name"
[[ "$notices" =~ ^[A-Za-z0-9._+-]+@[A-Za-z0-9.-]+$ ]] || usage
if [ -n "$backup_key" ]; then
  # Also catches a key that lost a character on the way: it carries its own checksum.
  if [[ ! "$backup_key" =~ ^age1[a-z0-9]+$ ]] || ! printf 'x' | age -r "$backup_key" -o /dev/null; then
    die "--backup-key must be the whole public key (age1...)"
  fi
fi

cat <<SCRIPT
#!/usr/bin/env bash
# Made by platform/server/make-first-boot.sh. Holds no secret.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive HOME=/root
REPOSITORY='$repository'
COMMIT='$commit'
SSH_KEY='$ssh_key'
NOTICES='$notices'
BACKUP_KEY='$backup_key'
SCRIPT
cat <<'SCRIPT'
REPO=/opt/aadhi/repo
[ ! -e "$REPO" ] || { echo "this server was prepared before"; exit 1; }

install -d -m 0700 /root/.ssh
touch /root/.ssh/authorized_keys
chmod 0600 /root/.ssh/authorized_keys
grep -qxF "$SSH_KEY" /root/.ssh/authorized_keys || printf '%s\n' "$SSH_KEY" >> /root/.ssh/authorized_keys

# The network and the package tools of a new server can take a while.
for attempt in $(seq 1 20); do
  if apt-get -q -o DPkg::Lock::Timeout=900 update \
    && apt-get -y -q -o DPkg::Lock::Timeout=900 install git ca-certificates; then break; fi
  [ "$attempt" -lt 20 ] || { echo "git could not be installed"; exit 1; }
  sleep 30
done

install -d -m 0755 /opt/aadhi
git clone --quiet "https://github.com/$REPOSITORY.git" "$REPO"
git -C "$REPO" merge-base --is-ancestor "$COMMIT" origin/main || { echo "$COMMIT is not on main"; exit 1; }
git -C "$REPO" checkout --quiet --detach "$COMMIT"

install -d -m 0750 /etc/aadhi
printf 'AADHI_REGISTRY=ghcr.io/%s\nAADHI_ACME_EMAIL=%s\n' "${REPOSITORY,,}" "$NOTICES" > /etc/aadhi/server.env
chmod 0640 /etc/aadhi/server.env
if [ -n "$BACKUP_KEY" ]; then
  printf '# the owner\n%s\n' "$BACKUP_KEY" > /etc/aadhi/backup-recipients.txt
  chmod 0644 /etc/aadhi/backup-recipients.txt
fi

"$REPO/platform/server/bootstrap.sh" --new-server
echo "first boot finished"
SCRIPT
