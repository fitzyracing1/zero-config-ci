#!/usr/bin/env bash
# Checks before optional steps: fakegreen needs full git history.
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/lib.sh
. "$here/lib.sh"

if [ "$(zcc_lower "${ZCC_FAKEGREEN:-false}")" = true ]; then
  if ! git rev-parse --git-dir >/dev/null 2>&1; then
    zcc_warning "fakegreen: this directory is not a git repository, so fakegreen cannot diff against a base."
  elif [ "$(git rev-parse --is-shallow-repository 2>/dev/null)" = true ]; then
    zcc_warning "fakegreen: the checkout is shallow. Add 'fetch-depth: 0' to actions/checkout so fakegreen can compare against the base commit."
  fi
fi
