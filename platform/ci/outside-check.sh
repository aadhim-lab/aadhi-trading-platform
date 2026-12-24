#!/usr/bin/env bash
# What can a stranger reach of the server that runs this platform?
#
#   platform/ci/outside-check.sh        needs nmap, and must not run on the server itself
#
# Only for our own server: the address is the domain in packages/brand/brand.json.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
domain="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["domain"])' "$ROOT/packages/brand/brand.json")"
failed=0
bad() { echo "NOT AS IT SHOULD BE: $*"; failed=1; }

echo "== every TCP port of $domain"
open="$(nmap -Pn -n -p- --min-rate 800 --max-retries 2 -oG - "$domain" | grep -oE '[0-9]+/open/tcp' | cut -d/ -f1 | sort -n | xargs)"
echo "open: ${open:-none}"
for port in $open; do
  case "$port" in 22 | 80 | 443) ;; *) bad "port $port is open" ;; esac
done
case " $open " in *" 443 "*) ;; *) bad "port 443 does not answer" ;; esac

answers() { # answers <status> <url>
  local got
  got="$(curl -sS -o /dev/null -w '%{http_code}' -m 20 "$2" || true)"
  echo "$got $2"
  [ "$got" = "$1" ] || bad "$2 answered $got, expected $1"
}
echo "== addresses (curl checks the certificate)"
answers 200 "https://$domain/sign-in"
answers 200 "https://api.$domain/v1/auth/jwks"
answers 401 "https://api.$domain/v1/orders"
answers 404 "https://api.$domain/internal/v1/service-tokens"
answers 308 "http://$domain/sign-in"

echo "== certificates"
for host in "$domain" "api.$domain"; do
  certificate="$(openssl s_client -connect "$host:443" -servername "$host" < /dev/null 2>/dev/null)"
  printf '%s' "$certificate" | openssl x509 -noout -issuer -enddate
  printf '%s' "$certificate" | openssl x509 -noout -checkend $((14 * 86400)) >/dev/null \
    || bad "the certificate of $host ends within 14 days"
  ! openssl s_client -connect "$host:443" -servername "$host" -tls1_1 -cipher 'DEFAULT@SECLEVEL=0' < /dev/null >/dev/null 2>&1 \
    || bad "$host still accepts TLS 1.1"
done
[ "$failed" = 0 ] && echo "Everything is as it should be."
exit "$failed"
