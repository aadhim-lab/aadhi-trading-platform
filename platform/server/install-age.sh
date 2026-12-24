#!/usr/bin/env bash
# Install the encryption tool of the backups, one exact version, checked before it is used.
#
#   sudo platform/server/install-age.sh
#
# Ubuntu 24.04 brings an older age that does not know post-quantum keys (age1pq1...), which
# newer versions make. The owner may use either kind.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=platform/server/lib.sh
. "$HERE/lib.sh"
need_root

VERSION=v1.3.2
case "$(uname -m)" in
  x86_64) arch=amd64 sum=cbe24006683f8eb669266162894b9a522a1af52f2665fbc63a4bb032ed26ac10 ;;
  aarch64) arch=arm64 sum=6b8dc4333c53a5a57c9e5834e3a48f92605d7154014cd07269ff3327db5d37f4 ;;
  *) die "no age for $(uname -m)" ;;
esac

if [ "$(/usr/local/bin/age --version 2>/dev/null)" = "$VERSION" ] && [ -x /usr/local/bin/age-keygen ]; then exit 0; fi
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
curl -fsSL --retry 5 --retry-delay 5 -o "$work/age.tar.gz" \
  "https://github.com/FiloSottile/age/releases/download/$VERSION/age-$VERSION-linux-$arch.tar.gz"
echo "$sum  $work/age.tar.gz" | sha256sum --check --quiet || die "the download of age is not the expected file"
tar -xzf "$work/age.tar.gz" -C "$work"
install -m 0755 "$work/age/age" "$work/age/age-keygen" /usr/local/bin/
say "installed age $VERSION"
