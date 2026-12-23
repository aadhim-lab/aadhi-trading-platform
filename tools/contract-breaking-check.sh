#!/usr/bin/env bash
# Compare the bundled contract with the one on a base ref and fail on a breaking change.
#
#   tools/contract-breaking-check.sh origin/main
#
# A breaking change to /v1 is not allowed (packages/contracts/README.md, "Versioning").
# Needs Go; the comparison tool version is pinned here.
set -euo pipefail

BASE_REF="${1:?usage: contract-breaking-check.sh <base-ref>}"
OASDIFF_VERSION="v1.46.0"
ROOT="$(git rev-parse --show-toplevel)"
HEAD_SPEC="$ROOT/packages/contracts/dist/openapi.yaml"
WORK="$(mktemp -d)"
trap 'git -C "$ROOT" worktree remove --force "$WORK/base" >/dev/null 2>&1 || true; rm -rf "$WORK"' EXIT

[ -f "$HEAD_SPEC" ] || { echo "Run 'make contracts-check' first" >&2; exit 2; }

git -C "$ROOT" worktree add --detach "$WORK/base" "$BASE_REF" >/dev/null 2>&1
if [ ! -f "$WORK/base/packages/contracts/scripts/bundle.py" ]; then
  echo "Base $BASE_REF has no contract yet. Nothing to compare."
  exit 0
fi
# Bundle the base contract with the base's own bundler, using this checkout's Python environment.
(cd "$ROOT" && uv run python "$WORK/base/packages/contracts/scripts/bundle.py" >/dev/null)
BASE_SPEC="$WORK/base/packages/contracts/dist/openapi.yaml"

echo "Comparing contract: $BASE_REF -> working tree"
GOFLAGS=-mod=mod go run "github.com/oasdiff/oasdiff@${OASDIFF_VERSION}" breaking "$BASE_SPEC" "$HEAD_SPEC" --fail-on ERR
