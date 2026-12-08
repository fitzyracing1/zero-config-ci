#!/usr/bin/env bash
# Unit tests for scripts/detect.sh against fixture folders and samples/.
set -uo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
fails=0
pass=0

check() {
  local desc="$1" dir="$2" want="$3" langs="${4:-auto}"
  local tmp out
  tmp="$(mktemp -d)"
  out="$(RUNNER_TEMP="$tmp" ZCC_DIR="$dir" ZCC_LANGS="$langs" bash "$root/scripts/detect.sh" 2>&1)"
  local rc=$?
  local got
  got="$(cat "$tmp/zero-config-ci/detected-languages" 2>/dev/null || echo "<none>")"
  if [ "$got" = "$want" ]; then
    pass=$((pass + 1)); echo "ok   - $desc"
  else
    fails=$((fails + 1)); echo "FAIL - $desc: want '$want', got '$got' (rc=$rc)"; echo "$out"
  fi
  rm -rf "$tmp"
}

check_tasks() {
  local desc="$1" dir="$2" want="$3"
  local tmp
  tmp="$(mktemp -d)"
  RUNNER_TEMP="$tmp" ZCC_DIR="$dir" ZCC_LANGS=auto bash "$root/scripts/detect.sh" >/dev/null 2>&1
  local got
  got="$(tr '\t' ':' < "$tmp/zero-config-ci/tasks" | paste -sd, -)"
  if [ "$got" = "$want" ]; then
    pass=$((pass + 1)); echo "ok   - $desc"
  else
    fails=$((fails + 1)); echo "FAIL - $desc: want '$want', got '$got'"
  fi
  rm -rf "$tmp"
}

S="$root/samples"
check "node"            "$S/node" node
check "python"          "$S/python" python
check "java maven"      "$S/java-maven" java
check "java gradle"     "$S/java-gradle" java
check "java sbt"        "$S/java-sbt" java
check "php"             "$S/php" php
check "dotnet"          "$S/dotnet" dotnet
check "go"              "$S/go" go
check "ruby"            "$S/ruby" ruby
check "swift"           "$S/swift" swift
check "polyglot"        "$S/polyglot" node,python
check "empty repo"      "$S/empty" ""
check_tasks "maven build tool"  "$S/java-maven" "java:maven"
check_tasks "gradle build tool" "$S/java-gradle" "java:gradle"
check_tasks "sbt build tool"    "$S/java-sbt" "java:sbt"
check_tasks "polyglot tasks"    "$S/polyglot" "node:npm,python:pip"

# languages input filters
check "languages=python on polyglot" "$S/polyglot" python python
check "languages=node on polyglot"   "$S/polyglot" node node
check "languages=go on node sample"  "$S/node" "" go

# unknown language -> error
tmp="$(mktemp -d)"
if RUNNER_TEMP="$tmp" ZCC_DIR="$S/node" ZCC_LANGS=cobol bash "$root/scripts/detect.sh" >/dev/null 2>&1; then
  fails=$((fails + 1)); echo "FAIL - unknown language should fail"
else
  pass=$((pass + 1)); echo "ok   - unknown language fails"
fi
# missing working-directory -> error
if RUNNER_TEMP="$tmp" ZCC_DIR="$S/does-not-exist" bash "$root/scripts/detect.sh" >/dev/null 2>&1; then
  fails=$((fails + 1)); echo "FAIL - missing working-directory should fail"
else
  pass=$((pass + 1)); echo "ok   - missing working-directory fails"
fi
rm -rf "$tmp"

echo
echo "$pass passed, $fails failed"
[ "$fails" -eq 0 ]
