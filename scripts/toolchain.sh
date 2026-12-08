#!/usr/bin/env bash
# Pick the requested toolchain version from the runner's preinstalled tool cache
# (GitHub-hosted runners keep several versions under $RUNNER_TOOL_CACHE).
#
#   toolchain.sh node   <version|"">
#   toolchain.sh python <version|"">
#   toolchain.sh java   <version|"">
#
# Adds the chosen version to PATH (via GITHUB_PATH on Actions). Never downloads
# a toolchain: if the requested version isn't preinstalled it warns and keeps
# the runner default, and the README explains how to add actions/setup-* first.
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/lib.sh
. "$here/lib.sh"

kind="${1:-}"
want="$(zcc_trim "${2:-}")"
dir="$(cat "$(zcc_state_dir)/workdir" 2>/dev/null || pwd)"

tool_cache="${RUNNER_TOOL_CACHE:-/opt/hostedtoolcache}"

read_first_line() {
  local f="$1"
  [ -f "$f" ] || return 1
  local line
  line="$(grep -vE '^\s*(#|$)' "$f" | head -n1 | tr -d '[:space:]')"
  [ -n "$line" ] || return 1
  printf '%s' "$line"
}

# Find newest tool-cache version matching a prefix, e.g. "20" matches 20.11.0
cache_pick() {
  local tool="$1" prefix="$2" best="" v
  local base="$tool_cache/$tool"
  [ -d "$base" ] || return 1
  for v in "$base"/*/; do
    [ -d "$v" ] || continue
    v="$(basename "$v")"
    case "$v" in
      "$prefix"|"$prefix".*)
        if [ -z "$best" ] || [ "$(printf '%s\n%s\n' "$best" "$v" | sort -V | tail -n1)" = "$v" ]; then
          best="$v"
        fi
        ;;
    esac
  done
  [ -n "$best" ] || return 1
  printf '%s\n' "$base/$best"
}

case "$kind" in
  node)
    if [ -z "$want" ]; then
      want="$(read_first_line "$dir/.nvmrc" || read_first_line "$dir/.node-version" || true)"
      want="${want#v}"
    fi
    if [ -z "$want" ] && [ -f "$dir/package.json" ] && zcc_has node; then
      # engines.node: use the lowest major it allows only if it excludes the current major
      current="$(node -p 'process.versions.node.split(".")[0]' 2>/dev/null || echo "")"
      engines="$(node -e 'try{const p=require(process.argv[1]);process.stdout.write(String((p.engines&&p.engines.node)||""))}catch(e){}' "$dir/package.json" 2>/dev/null || true)"
      if [ -n "$engines" ] && zcc_has node; then
        if ! node -e 'const r=process.argv[1];const cur=process.versions.node;const parts=r.split(/\s*\|\|\s*/);const ok=parts.some(p=>{const m=p.match(/(>=|>|\^|~|=)?\s*v?(\d+)(?:\.(\d+))?(?:\.(\d+))?/);if(!m)return true;const maj=+m[2];const c=+cur.split(".")[0];if(m[1]===">")return c>maj;return c>=maj;});process.exit(ok?0:1)' "$engines" 2>/dev/null; then
          want="$(printf '%s' "$engines" | grep -oE '[0-9]+' | head -n1)"
        fi
      fi
      : "$current"
    fi
    if [ -z "$want" ]; then
      echo "node: using runner default ($(node --version 2>/dev/null || echo 'not installed'))"
      exit 0
    fi
    cur="$(node --version 2>/dev/null | sed 's/^v//')"
    case "$cur" in "$want"|"$want".*) echo "node: v$cur already matches requested $want"; exit 0;; esac
    if picked="$(cache_pick node "$want")"; then
      for sub in "$picked/x64" "$picked/arm64" "$picked"; do
        if [ -x "$sub/bin/node" ]; then zcc_add_path "$sub/bin"; break; fi
      done
      echo "node: using preinstalled $("$sub/bin/node" --version) from the tool cache"
    else
      zcc_warning "node $want requested but not preinstalled on this runner; using $(node --version 2>/dev/null || echo none). Add actions/setup-node before zero-config-ci to pin it."
    fi
    ;;
  python)
    if [ -z "$want" ]; then
      want="$(read_first_line "$dir/.python-version" || true)"
    fi
    if [ -z "$want" ]; then
      echo "python: using runner default ($(python3 --version 2>/dev/null || echo 'not installed'))"
      exit 0
    fi
    cur="$(python3 --version 2>/dev/null | awk '{print $2}')"
    case "$cur" in "$want"|"$want".*) echo "python: $cur already matches requested $want"; exit 0;; esac
    if picked="$(cache_pick Python "$want")" || picked="$(cache_pick python "$want")"; then
      for sub in "$picked/x64" "$picked/arm64" "$picked"; do
        if [ -x "$sub/bin/python3" ] || [ -x "$sub/bin/python" ]; then zcc_add_path "$sub/bin"; break; fi
      done
      echo "python: using preinstalled $("$sub/bin/python3" --version 2>/dev/null) from the tool cache"
    elif zcc_has "python$want"; then
      echo "python: python$want is installed on this runner"
      printf '%s\n' "$want" > "$(zcc_state_dir)/python-bin-suffix"
    else
      zcc_warning "python $want requested but not preinstalled on this runner; using ${cur:-none}. Add actions/setup-python before zero-config-ci to pin it."
    fi
    ;;
  java)
    [ -z "$want" ] && want=17
    var="JAVA_HOME_${want}_X64"
    alt="JAVA_HOME_${want}_ARM64"
    jh="${!var:-}"
    [ -z "$jh" ] && jh="${!alt:-}"
    if [ -n "$jh" ] && [ -x "$jh/bin/java" ]; then
      zcc_add_path "$jh/bin"
      if [ -n "${GITHUB_ENV:-}" ]; then echo "JAVA_HOME=$jh" >> "$GITHUB_ENV"; fi
      export JAVA_HOME="$jh"
      echo "java: using Temurin/JDK $want from $jh"
    else
      cur="$(java -version 2>&1 | head -n1 | sed -E 's/.*version "([0-9]+).*/\1/')"
      if [ "$cur" = "$want" ]; then
        echo "java: default java $cur matches requested $want"
      else
        zcc_warning "java $want requested but JAVA_HOME_${want}_X64 isn't set on this runner; using java ${cur:-none}. Add actions/setup-java before zero-config-ci to pin it."
      fi
    fi
    ;;
  *)
    echo "usage: toolchain.sh node|python|java <version>" >&2
    exit 2
    ;;
esac
