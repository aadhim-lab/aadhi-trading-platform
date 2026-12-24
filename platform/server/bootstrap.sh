#!/usr/bin/env bash
# Prepare a NEW, EMPTY Ubuntu 24.04 server for the beta. Run once, as root:
#
#   sudo bash bootstrap.sh --new-server
#
# It refuses to run on a machine that already hosts something (a web server, a database or
# containers), because this platform lives on its own server and must never be installed
# next to anything else (rule 8). It can be run again safely on the server it prepared.
#
# What it does: updates the system and turns on automatic security updates; closes every
# port except SSH, 80 and 443; makes SSH key-only and bans addresses that guess; installs
# Docker with safe defaults; creates the "aadhi" operator account and the folders the
# other scripts use; installs the backup tools and timers.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=platform/server/lib.sh
. "$HERE/lib.sh"

[ "${1:-}" = "--new-server" ] || die "usage: bootstrap.sh --new-server   (only on the new, empty beta server)"
need_root
# shellcheck disable=SC1091
. /etc/os-release
[ "${ID:-}" = "ubuntu" ] || die "this script supports Ubuntu only"

MARK="$AADHI_STATE/bootstrapped"
if [ ! -f "$MARK" ]; then
  say "Checking that this server is empty"
  for unit in nginx apache2 httpd mysql mariadb postgresql php-fpm lshttpd lsws; do
    if systemctl list-unit-files --type=service 2>/dev/null | grep -q "^${unit}[@.]"; then
      die "found $unit on this machine. This is not an empty server; nothing was changed."
    fi
  done
  if command -v docker >/dev/null 2>&1 && [ -n "$(docker ps -aq 2>/dev/null)" ]; then
    die "found existing containers on this machine. This is not an empty server; nothing was changed."
  fi
  for port in 80 443 3306 5432; do
    if ss -Hltn "sport = :$port" 2>/dev/null | grep -q .; then
      die "something already listens on port $port. This is not an empty server; nothing was changed."
    fi
  done
fi

export DEBIAN_FRONTEND=noninteractive
say "Updating the system"
# A new server is often still updating itself: wait for that instead of failing, and keep
# our own settings files when a package brings a newer one.
APT=(-y -q -o DPkg::Lock::Timeout=900 -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold)
for attempt in 1 2 3 4 5 6 7 8 9 10; do
  if apt-get "${APT[@]}" update; then break; fi
  [ "$attempt" -lt 10 ] || die "the package lists could not be updated"
  sleep 30
done
apt-get "${APT[@]}" dist-upgrade
apt-get "${APT[@]}" install ca-certificates curl gnupg ufw fail2ban unattended-upgrades apt-listchanges \
  chrony git python3 rclone jq postgresql-client
"$HERE/install-age.sh"

say "Turning on automatic security updates"
cat > /etc/apt/apt.conf.d/20auto-upgrades <<'CONF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
APT::Periodic::AutocleanInterval "7";
CONF
cat > /etc/apt/apt.conf.d/52aadhi-unattended <<'CONF'
Unattended-Upgrade::Automatic-Reboot "true";
Unattended-Upgrade::Automatic-Reboot-Time "21:30";
Unattended-Upgrade::Remove-Unused-Dependencies "true";
CONF

say "Creating the operator account"
if ! id aadhi >/dev/null 2>&1; then
  useradd --create-home --shell /bin/bash aadhi
fi
install -d -m 0700 -o aadhi -g aadhi /home/aadhi/.ssh
if [ ! -s /home/aadhi/.ssh/authorized_keys ] && [ -s /root/.ssh/authorized_keys ]; then
  install -m 0600 -o aadhi -g aadhi /root/.ssh/authorized_keys /home/aadhi/.ssh/authorized_keys
fi
# The operator may run the platform's own scripts as root, and nothing else.
cat > /etc/sudoers.d/aadhi <<'CONF'
aadhi ALL=(root) NOPASSWD: /opt/aadhi/repo/platform/server/deploy.sh, /opt/aadhi/repo/platform/server/rollback.sh, /opt/aadhi/repo/platform/server/init-secrets.sh, /opt/aadhi/repo/platform/server/status.sh, /opt/aadhi/repo/platform/server/operator.sh, /opt/aadhi/repo/platform/server/finish-setup.sh, /opt/aadhi/repo/platform/server/product-report.sh, /opt/aadhi/repo/platform/backup/backup.sh, /opt/aadhi/repo/platform/backup/restore-test.sh, /opt/aadhi/repo/platform/backup/ship-log.sh, /opt/aadhi/repo/platform/backup/recover-to-latest.sh, /opt/aadhi/repo/platform/monitoring/write-monitors.sh
CONF
chmod 0440 /etc/sudoers.d/aadhi
visudo -cf /etc/sudoers.d/aadhi >/dev/null

say "Hardening SSH"
if [ -s /home/aadhi/.ssh/authorized_keys ]; then
  cat > /etc/ssh/sshd_config.d/10-aadhi.conf <<'CONF'
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
PubkeyAuthentication yes
AllowUsers aadhi
MaxAuthTries 3
LoginGraceTime 30
X11Forwarding no
AllowAgentForwarding no
ClientAliveInterval 300
ClientAliveCountMax 2
CONF
  # On a new server nobody has signed in yet: SSH is only started by the first connection,
  # so its folder may be missing and there may be nothing to reload.
  install -d -m 0755 /run/sshd
  sshd -t
  systemctl try-reload-or-restart ssh
else
  say "WARNING: no SSH key found for root, so password sign-in was left as it is."
  say "WARNING: add your public key to /home/aadhi/.ssh/authorized_keys and run this again."
fi

say "Closing every port except SSH, 80 and 443"
ufw --force reset >/dev/null
ufw default deny incoming
ufw default allow outgoing
ufw limit 22/tcp
ufw allow 80/tcp
ufw allow 443/tcp
ufw allow 443/udp
ufw --force enable

cat > /etc/fail2ban/jail.d/aadhi.conf <<'CONF'
[sshd]
enabled = true
maxretry = 4
findtime = 10m
bantime = 1h
bantime.increment = true
CONF
systemctl enable --now fail2ban >/dev/null
systemctl restart fail2ban

say "Kernel and network settings"
cat > /etc/sysctl.d/60-aadhi.conf <<'CONF'
net.ipv4.conf.all.rp_filter = 1
net.ipv4.conf.default.rp_filter = 1
net.ipv4.conf.all.accept_redirects = 0
net.ipv4.conf.default.accept_redirects = 0
net.ipv6.conf.all.accept_redirects = 0
net.ipv4.conf.all.send_redirects = 0
net.ipv4.conf.all.accept_source_route = 0
net.ipv4.tcp_syncookies = 1
net.ipv4.icmp_echo_ignore_broadcasts = 1
kernel.kptr_restrict = 2
kernel.dmesg_restrict = 1
kernel.unprivileged_bpf_disabled = 1
fs.protected_hardlinks = 1
fs.protected_symlinks = 1
vm.swappiness = 10
vm.overcommit_memory = 1
CONF
sysctl --system >/dev/null

mkdir -p /etc/systemd/journald.conf.d
cat > /etc/systemd/journald.conf.d/aadhi.conf <<'CONF'
[Journal]
SystemMaxUse=1G
MaxRetentionSec=30day
CONF
systemctl restart systemd-journald
systemctl enable --now chrony >/dev/null

if ! command -v docker >/dev/null 2>&1; then
  say "Installing Docker"
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu ${VERSION_CODENAME} stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get "${APT[@]}" update
  apt-get "${APT[@]}" install docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi
install -d -m 0755 /etc/docker
cat > /etc/docker/daemon.json <<'CONF'
{
  "log-driver": "json-file",
  "log-opts": { "max-size": "20m", "max-file": "5" },
  "live-restore": true,
  "no-new-privileges": true,
  "userland-proxy": false,
  "icc": false
}
CONF
systemctl enable docker >/dev/null
systemctl restart docker

say "Creating folders"
install -d -m 0750 -o root -g root "$AADHI_ETC"
install -d -m 0711 -o root -g root "$AADHI_SECRETS_DIR"
install -d -m 0755 -o root -g root "$AADHI_ETC/alertmanager"
install -d -m 0755 "$AADHI_STATE" "$AADHI_STATE/metrics" "$AADHI_STATE/prometheus-targets"
install -d -m 0700 /var/backups/aadhi
# Owned by root: the operator may run these scripts as root, so must not be able to change them.
install -d -m 0755 -o root -g root /opt/aadhi

say "Installing the timers for backups, monitoring and releases"
install -m 0644 "$HERE/../backup/aadhi-backup.service" "$HERE/../backup/aadhi-backup.timer" \
  "$HERE/../backup/aadhi-restore-test.service" "$HERE/../backup/aadhi-restore-test.timer" \
  "$HERE/../backup/aadhi-log.service" "$HERE/../backup/aadhi-log.timer" \
  "$HERE/../backup/aadhi-log-base.service" "$HERE/../backup/aadhi-log-base.timer" \
  "$HERE/../monitoring/aadhi-monitors.service" "$HERE/../monitoring/aadhi-monitors.timer" \
  "$HERE/aadhi-release.service" "$HERE/aadhi-release.timer" /etc/systemd/system/
systemctl daemon-reload
# Started now too: enabling alone would wait for the next restart.
systemctl enable --now aadhi-backup.timer aadhi-restore-test.timer aadhi-log.timer aadhi-log-base.timer aadhi-monitors.timer aadhi-release.timer >/dev/null

date -u +%Y-%m-%dT%H:%M:%SZ > "$MARK"
say "Done. Next: docs/runbooks/first-deploy.md."
