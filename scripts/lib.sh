#!/usr/bin/env bash
# Shared helpers for zero-config-ci scripts.

zcc_state_dir() {
  local base="${RUNNER_TEMP:-${TMPDIR:-/tmp}}"
  local dir="$base/zero-config-ci"
  mkdir -p "$dir"
  printf '%s\n' "$dir"
}

zcc_notice()  { echo "::notice::$*"; }
zcc_warning() { echo "::warning::$*"; }
zcc_error()   { echo "::error::$*"; }

zcc_group()     { echo "::group::$*"; }
zcc_endgroup()  { echo "::endgroup::"; }

zcc_set_output() {
  # zcc_set_output name value
  if [ -n "${GITHUB_OUTPUT:-}" ]; then
    printf '%s=%s\n' "$1" "$2" >> "$GITHUB_OUTPUT"
  fi
}

# Append PATH additions so later composite steps see them.
zcc_add_path() {
  if [ -n "${GITHUB_PATH:-}" ]; then
    printf '%s\n' "$1" >> "$GITHUB_PATH"
  fi
  export PATH="$1:$PATH"
}

zcc_has() { command -v "$1" >/dev/null 2>&1; }

# Trim whitespace
zcc_trim() {
  local s="$1"
  s="${s#"${s%%[![:space:]]*}"}"
  s="${s%"${s##*[![:space:]]}"}"
  printf '%s' "$s"
}

# Lowercase
zcc_lower() { printf '%s' "$1" | tr '[:upper:]' '[:lower:]'; }

# Does a comma-separated list contain an item?
zcc_list_has() {
  local list="$1" item="$2" part
  IFS=',' read -r -a parts <<< "$list"
  for part in "${parts[@]}"; do
    part="$(zcc_lower "$(zcc_trim "$part")")"
    if [ "$part" = "$item" ]; then
      return 0
    fi
  done
  return 1
}

# Record a phase result: language, phase, status, detail
# status: pass | fail | skip | warn
zcc_record() {
  local dir
  dir="$(zcc_state_dir)"
  printf '%s\t%s\t%s\t%s\n' "$1" "$2" "$3" "$4" >> "$dir/results.tsv"
}
