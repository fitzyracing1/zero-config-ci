#!/usr/bin/env bash
# Detect languages in the working directory by marker files.
#
# Env:
#   ZCC_LANGS  languages input: "auto" or comma-separated list
#   ZCC_DIR    working-directory input
#
# Writes:
#   <state>/tasks   lines of "<language>\t<build-tool>"  e.g. "java\tmaven"
#   output detected-languages
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/lib.sh
. "$here/lib.sh"

langs_in="${ZCC_LANGS:-auto}"
dir_in="${ZCC_DIR:-.}"

if [ ! -d "$dir_in" ]; then
  zcc_error "working-directory '$dir_in' does not exist."
  exit 1
fi
dir="$(cd "$dir_in" && pwd)"

state="$(zcc_state_dir)"
: > "$state/tasks"
printf '%s\n' "$dir" > "$state/workdir"

KNOWN=(node python java php dotnet go ruby swift)

has_glob() {
  # has_glob <dir> <glob>...  true if any glob matches a file directly in dir
  local d="$1"; shift
  local g
  for g in "$@"; do
    if compgen -G "$d/$g" >/dev/null 2>&1; then
      return 0
    fi
  done
  return 1
}

detect_node=false
detect_python=false
declare -a java_tools=()
detect_php=false
detect_dotnet=false
detect_go=false
detect_ruby=false
detect_swift=false

[ -f "$dir/package.json" ] && detect_node=true
if [ -f "$dir/pyproject.toml" ] || [ -f "$dir/requirements.txt" ] || [ -f "$dir/setup.py" ] || [ -f "$dir/setup.cfg" ]; then
  detect_python=true
fi
[ -f "$dir/pom.xml" ] && java_tools+=(maven)
if [ -f "$dir/build.gradle" ] || [ -f "$dir/build.gradle.kts" ]; then
  java_tools+=(gradle)
fi
[ -f "$dir/build.sbt" ] && java_tools+=(sbt)
[ -f "$dir/composer.json" ] && detect_php=true
if has_glob "$dir" '*.csproj' '*.sln' '*.slnx' '*.fsproj' '*.vbproj'; then
  detect_dotnet=true
fi
[ -f "$dir/go.mod" ] && detect_go=true
[ -f "$dir/Gemfile" ] && detect_ruby=true
[ -f "$dir/Package.swift" ] && detect_swift=true

# Resolve requested languages
langs_norm="$(zcc_lower "$(zcc_trim "$langs_in")")"
declare -a requested=()
if [ -z "$langs_norm" ] || [ "$langs_norm" = "auto" ]; then
  requested=("${KNOWN[@]}")
else
  IFS=',' read -r -a raw <<< "$langs_norm"
  for r in "${raw[@]}"; do
    r="$(zcc_trim "$r")"
    [ -z "$r" ] && continue
    ok=false
    for k in "${KNOWN[@]}"; do [ "$r" = "$k" ] && ok=true; done
    if [ "$ok" = false ]; then
      zcc_error "Unknown language '$r' in languages input. Known: ${KNOWN[*]}."
      exit 1
    fi
    requested+=("$r")
  done
fi

want() {
  local k
  for k in "${requested[@]}"; do [ "$k" = "$1" ] && return 0; done
  return 1
}

declare -a found=()
add_task() {
  printf '%s\t%s\n' "$1" "$2" >> "$state/tasks"
  local f
  for f in "${found[@]:-}"; do [ "$f" = "$1" ] && return 0; done
  found+=("$1")
}

if want node && $detect_node; then add_task node npm; fi
if want python && $detect_python; then add_task python pip; fi
if want java; then
  for t in "${java_tools[@]:-}"; do
    [ -n "$t" ] && add_task java "$t"
  done
fi
if want php && $detect_php; then add_task php composer; fi
if want dotnet && $detect_dotnet; then add_task dotnet dotnet; fi
if want go && $detect_go; then add_task go go; fi
if want ruby && $detect_ruby; then add_task ruby bundler; fi
if want swift && $detect_swift; then add_task swift swift; fi

detected=""
for f in "${found[@]:-}"; do
  [ -z "$f" ] && continue
  if [ -z "$detected" ]; then detected="$f"; else detected="$detected,$f"; fi
done

printf '%s\n' "$detected" > "$state/detected-languages"
zcc_set_output detected-languages "$detected"

if [ -z "$detected" ]; then
  zcc_notice "zero-config-ci: no supported language detected in '$dir_in' (looked for package.json, pyproject.toml/requirements.txt/setup.py, pom.xml/build.gradle/build.sbt, composer.json, *.csproj/*.sln, go.mod, Gemfile, Package.swift)."
else
  echo "zero-config-ci: detected languages: $detected"
  while IFS=$'\t' read -r lang tool; do
    echo "  - $lang ($tool)"
  done < "$state/tasks"
fi
