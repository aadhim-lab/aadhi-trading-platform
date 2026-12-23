#!/usr/bin/env bash
# Put the pinned generator jar where openapi-generator-cli looks for it.
#
#   fetch.sh <version> <cache folder>
#
# Takes it from the cache folder when it is there. Otherwise asks the command-line package to
# download it, up to six times with growing pauses, and copies it to the cache folder. Fails
# if there is still no usable jar, so the job stops here with a clear message.
set -euo pipefail
version="${1:?usage: fetch.sh <version> <cache folder>}"
cache="${2:?usage: fetch.sh <version> <cache folder>}"
first_pause="${GENERATOR_RETRY_SECONDS:-10}"

package="$(dirname "$(node -p 'require.resolve("@openapitools/openapi-generator-cli/package.json")')")"
jar="$package/versions/$version.jar"
kept="$cache/$version.jar"

# A jar is a zip with an index at its end, so a cut-off download does not pass.
usable() { [ -s "$1" ] && python3 -m zipfile -l "$1" >/dev/null 2>&1; }

mkdir -p "$package/versions" "$cache"
if usable "$kept"; then
  cp "$kept" "$jar"
  echo "Generator $version came from the cache."
  exit 0
fi

pause="$first_pause"
for attempt in 1 2 3 4 5 6; do
  usable "$jar" || rm -f "$jar"
  # The package reports a failed download but may still exit 0, so the file decides.
  pnpm exec openapi-generator-cli version-manager set "$version" || true
  if usable "$jar"; then
    cp "$jar" "$kept"
    echo "Generator $version downloaded on attempt $attempt."
    exit 0
  fi
  [ "$attempt" -eq 6 ] && break
  echo "Attempt $attempt failed. Trying again in $pause seconds."
  sleep "$pause"
  pause=$((pause * 2))
done
echo "::error::The OpenAPI generator $version could not be downloaded from Maven Central after 6 attempts."
exit 1
