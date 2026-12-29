# Shared by the server scripts. Sourced, never run.
# shellcheck shell=bash

AADHI_ETC="${AADHI_ETC:-/etc/aadhi}"
AADHI_SECRETS_DIR="${AADHI_SECRETS_DIR:-$AADHI_ETC/secrets}"
AADHI_STATE="${AADHI_STATE:-/var/lib/aadhi}"
AADHI_REPO="${AADHI_REPO:-/opt/aadhi/repo}"
# shellcheck disable=SC2034
AADHI_SERVICES="assistant control data ingress ledger oms passport replay research risk tca"
export AADHI_SECRETS_DIR AADHI_STATE

say() { printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"; }
die() { say "ERROR: $*" >&2; exit 1; }

need_root() { [ "$(id -u)" -eq 0 ] || die "run this as root"; }

# The settings of this server that are not secret: the image registry and the contact
# address for certificates. Written once by the operator (docs/runbooks/first-deploy.md).
load_server_env() {
  [ -f "$AADHI_ETC/server.env" ] || die "$AADHI_ETC/server.env is missing (see docs/runbooks/first-deploy.md)"
  set -a
  # shellcheck disable=SC1091
  . "$AADHI_ETC/server.env"
  set +a
  : "${AADHI_REGISTRY:?set AADHI_REGISTRY in $AADHI_ETC/server.env}"
  : "${AADHI_ACME_EMAIL:?set AADHI_ACME_EMAIL in $AADHI_ETC/server.env}"
}

# The domain has one source: the brand file of the commit being deployed.
brand_domain() {
  python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["domain"])' \
    "$AADHI_REPO/packages/brand/brand.json"
}

compose() {
  docker compose --project-directory "$AADHI_REPO/platform/compose" \
    -f "$AADHI_REPO/platform/compose/docker-compose.server.yml" "$@"
}

# Run SQL as the database administrator, from standard input, inside the database
# container. Nothing secret appears on a command line.
admin_sql() {
  compose exec -T postgres psql -v ON_ERROR_STOP=1 -q -U aadhi_admin -d aadhi_quant
}

# When a secret last changed. Docker compose compares the settings of a container, not what its
# secret files hold, and a file that is replaced stays the old one inside a running container.
# So this moment is one of the settings: after a rotation every service starts again. The
# hashes are left out, because they are written anew every time.
secrets_changed() {
  find "$AADHI_SECRETS_DIR" -type f ! -name '*.new' ! -name control_service_secret_hashes -printf '%T@\n' \
    | sort -n | tail -n 1
}

# The containers of the platform, running or (with -a) not.
containers() { docker ps "$@" --filter label=com.docker.compose.project=aadhi-quant; }
# The database as the release that is checked out names it.
database_image() {
  grep -oE 'timescale/timescaledb:[A-Za-z0-9._-]+' "$AADHI_REPO/platform/compose/docker-compose.server.yml" | head -n 1
}
# timers <start|stop|pause>: everything that systemd starts by the clock. A pause ends when
# the server restarts.
timers() {
  local unit
  for unit in /etc/systemd/system/aadhi-*.timer; do
    [ -e "$unit" ] || continue
    case "$1" in
      start) systemctl enable --now "$(basename "$unit")" ;;
      stop) systemctl disable --now "$(basename "$unit")" ;;
      pause) systemctl stop "$(basename "$unit")" ;;
    esac >/dev/null 2>&1
  done
}
# to_panel: standard input goes to the log of the running alertmanager container, where the
# hosting panel shows it to whoever may read there. So nobody has to copy it out of a terminal.
to_panel() {
  local id
  id="$(containers -q --filter label=com.docker.compose.service=alertmanager | head -n 1)"
  if [ -z "$id" ]; then cat >/dev/null; return 1; fi
  timeout 20 docker exec -i "$id" sh -c 'cat > /proc/1/fd/1'
}
