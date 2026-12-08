#!/usr/bin/env bash
# Write the job summary table and set the result output.
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/lib.sh
. "$here/lib.sh"

state="$(zcc_state_dir)"
detected="$(cat "$state/detected-languages" 2>/dev/null || true)"
results="$state/results.tsv"
touch "$results"

icon() {
  case "$1" in
    pass) printf '✅ pass' ;;
    fail) printf '❌ fail' ;;
    skip) printf '⏭️ skipped' ;;
    warn) printf '⚠️ no tests' ;;
    "")   printf '–' ;;
    *)    printf '%s' "$1" ;;
  esac
}

# Ordered unique labels
declare -a labels=()
while IFS=$'\t' read -r label _ _ _; do
  [ -z "$label" ] && continue
  seen=false
  for l in "${labels[@]:-}"; do [ "$l" = "$label" ] && seen=true; done
  $seen || labels+=("$label")
done < "$results"

cell() {
  local label="$1" phase="$2" st detail
  st="$(awk -F'\t' -v l="$label" -v p="$phase" '$1==l && $2==p {s=$3; d=$4} END {print s}' "$results")"
  detail="$(awk -F'\t' -v l="$label" -v p="$phase" '$1==l && $2==p {d=$4} END {print d}' "$results")"
  local out
  out="$(icon "$st")"
  if [ -n "$detail" ] && [ "$st" != pass ]; then out="$out ($detail)"; fi
  printf '%s' "$out"
}

overall=pass
if awk -F'\t' '$3=="fail"' "$results" | grep -q .; then overall=fail; fi
extra="${ZCC_EXTRA_RESULT:-}"
if [ "$extra" = fail ]; then overall=fail; fi

{
  echo "## zero-config-ci"
  echo
  if [ -z "$detected" ]; then
    echo "Detected languages: **none**"
  else
    echo "Detected languages: **${detected}**"
  fi
  echo
  echo "| Language | Install | Lint | Test |"
  echo "|---|---|---|---|"
  for l in "${labels[@]:-}"; do
    [ -z "$l" ] && continue
    echo "| $l | $(cell "$l" install) | $(cell "$l" lint) | $(cell "$l" test) |"
  done
  if [ -n "${ZCC_HARDEN_RESULT:-}" ]; then
    echo
    echo "Permissions hardening (\`harden: check\`): **${ZCC_HARDEN_RESULT}**"
  fi
  if [ -n "${ZCC_FAKEGREEN:-}" ] && [ "${ZCC_FAKEGREEN}" = true ]; then
    echo
    echo "fakegreen: **${ZCC_FAKEGREEN_RESULT:-ran}**"
  fi
  echo
  echo "Result: **${overall}**"
} > "$state/summary.md"

cat "$state/summary.md"
if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
  cat "$state/summary.md" >> "$GITHUB_STEP_SUMMARY"
fi
zcc_set_output result "$overall"
