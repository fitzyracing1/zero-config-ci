#!/usr/bin/env bash
# Run one phase (install | lint | test) for every detected language/build-tool.
#
# Env (set by action.yml from inputs):
#   ZCC_INSTALL / ZCC_LINT / ZCC_TEST   override commands ('skip' disables)
#   ZCC_FAIL_NO_TESTS                  true/false
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/lib.sh
. "$here/lib.sh"

phase="${1:-}"
case "$phase" in install|lint|test) ;; *) echo "usage: run-phase.sh install|lint|test" >&2; exit 2;; esac

state="$(zcc_state_dir)"
dir="$(cat "$state/workdir" 2>/dev/null || pwd)"
cd "$dir" || exit 1

overall=0

# Python interpreter chosen by toolchain.sh
PY=python3
if [ -f "$state/python-bin-suffix" ] && zcc_has "python$(cat "$state/python-bin-suffix")"; then
  PY="python$(cat "$state/python-bin-suffix")"
fi

join_and() {
  local out="" a
  for a in "$@"; do
    if [ -z "$out" ]; then out="$a"; else out="$out && $a"; fi
  done
  printf '%s' "$out"
}

json_get() {
  # json_get <file> <js-expression on p>  -> prints result using node, or python fallback
  local file="$1" expr="$2"
  if zcc_has node; then
    node -e 'const fs=require("fs");let p={};try{p=JSON.parse(fs.readFileSync(process.argv[1],"utf8"))}catch(e){process.exit(3)};const v=(function(p){return eval(process.argv[2])})(p);if(v===undefined||v===null||v===false||v==="")process.exit(4);process.stdout.write(typeof v==="string"?v:JSON.stringify(v))' "$file" "$expr" 2>/dev/null
  else
    "$PY" - "$file" "$expr" <<'PYEOF' 2>/dev/null
import json,sys
try:
    p=json.load(open(sys.argv[1]))
except Exception:
    sys.exit(3)
expr=sys.argv[2]
# supports p.get('a',{}).get('b') and "k in p.get('a',{})"
try:
    v=eval(expr, {"p":p})
except Exception:
    sys.exit(4)
if v is None or v is False or v == "":
    sys.exit(4)
print(v if isinstance(v,str) else json.dumps(v), end="")
PYEOF
  fi
}

run_cmd() {
  # run_cmd <description> <command string>
  echo "+ $2"
  bash -o pipefail -c "$2"
}

# ---------- package manager helpers ----------
node_pm() {
  if [ -f pnpm-lock.yaml ]; then echo pnpm
  elif [ -f yarn.lock ]; then echo yarn
  elif [ -f bun.lock ] || [ -f bun.lockb ]; then echo bun
  else echo npm
  fi
}

ensure_node_pm() {
  local pm="$1"
  if zcc_has "$pm"; then return 0; fi
  if [ "$pm" = pnpm ] || [ "$pm" = yarn ]; then
    if zcc_has corepack; then
      corepack enable "$pm" >/dev/null 2>&1 || true
    fi
    if ! zcc_has "$pm"; then
      npm install -g "$pm" >/dev/null 2>&1 || true
    fi
  fi
  zcc_has "$pm"
}

python_uses_uv() { [ -f uv.lock ]; }

ensure_uv() {
  if zcc_has uv; then return 0; fi
  echo "uv.lock found but uv is not installed; installing uv"
  "$PY" -m pip install --quiet --disable-pip-version-check uv >/dev/null 2>&1 || curl -LsSf https://astral.sh/uv/install.sh | sh >/dev/null 2>&1 || true
  export PATH="$HOME/.local/bin:$PATH"
  zcc_has uv
}

venv_dir="$dir/.zcc-venv"
py_run_prefix=""   # prefix for running tools inside the project env
py_pip=""          # pip install command for the project env

python_env_setup() {
  if python_uses_uv && ensure_uv; then
    py_run_prefix="uv run --frozen"
    py_pip="uv pip install"
  else
    if [ -x "$venv_dir/bin/python" ]; then
      py_run_prefix="$venv_dir/bin/python -m"
      py_pip="$venv_dir/bin/python -m pip install"
    else
      py_run_prefix="$PY -m"
      py_pip="$PY -m pip install"
    fi
  fi
}

mvn_bin() { if [ -x ./mvnw ]; then echo ./mvnw; else echo mvn; fi; }
gradle_bin() { if [ -x ./gradlew ]; then echo ./gradlew; else echo gradle; fi; }

SBT_RUNNER_VERSION="1.13.2"
ensure_sbt() {
  if zcc_has sbt; then return 0; fi
  local dest="${RUNNER_TEMP:-${TMPDIR:-/tmp}}/zero-config-ci/sbt"
  if [ ! -x "$dest/sbt/bin/sbt" ]; then
    echo "sbt not installed; downloading sbt runner $SBT_RUNNER_VERSION"
    mkdir -p "$dest"
    local tgz="$dest/sbt.tgz"
    curl -fsSL "https://github.com/sbt/sbt/releases/download/v$SBT_RUNNER_VERSION/sbt-$SBT_RUNNER_VERSION.tgz" -o "$tgz" || return 1
    if curl -fsSL "https://github.com/sbt/sbt/releases/download/v$SBT_RUNNER_VERSION/sbt-$SBT_RUNNER_VERSION.tgz.sha256" -o "$tgz.sha256"; then
      local expected actual
      expected="$(grep -oE '[0-9a-f]{64}' "$tgz.sha256" | head -n1)"
      actual="$(sha256sum "$tgz" | awk '{print $1}')"
      if [ -n "$expected" ] && [ "$expected" != "$actual" ]; then
        zcc_error "sbt download checksum mismatch"
        return 1
      fi
    fi
    tar -xzf "$tgz" -C "$dest" || return 1
  fi
  zcc_add_path "$dest/sbt/bin"
  zcc_has sbt
}

# ---------- INSTALL ----------
phase_install() {
  local lang="$1" tool="$2"
  local cmd=""
  case "$lang:$tool" in
    node:*)
      local pm; pm="$(node_pm)"
      if ! ensure_node_pm "$pm"; then zcc_error "node: $pm is required but not available"; return 1; fi
      case "$pm" in
        pnpm) cmd="pnpm install --frozen-lockfile" ;;
        yarn)
          if [ -f .yarnrc.yml ]; then cmd="yarn install --immutable"; else cmd="yarn install --frozen-lockfile"; fi ;;
        bun) cmd="bun install --frozen-lockfile" ;;
        npm)
          if [ -f package-lock.json ] || [ -f npm-shrinkwrap.json ]; then cmd="npm ci --no-audit --no-fund"
          else cmd="npm install --no-audit --no-fund"; fi ;;
      esac
      ;;
    python:*)
      if python_uses_uv; then
        if ! ensure_uv; then zcc_error "python: uv.lock present but uv could not be installed"; return 1; fi
        cmd="uv sync --frozen"
      else
        if "$PY" -m venv "$venv_dir" >/dev/null 2>&1 && [ -x "$venv_dir/bin/python" ]; then
          py_pip="$venv_dir/bin/python -m pip install"
        else
          zcc_warning "python: could not create a virtualenv; installing into the user environment"
          py_pip="$PY -m pip install --user"
        fi
        local parts=()
        parts+=("$py_pip --disable-pip-version-check --quiet --upgrade pip")
        if [ -f requirements.txt ]; then parts+=("$py_pip --disable-pip-version-check -r requirements.txt"); fi
        if [ -f pyproject.toml ] || [ -f setup.py ] || [ -f setup.cfg ]; then parts+=("$py_pip --disable-pip-version-check -e ."); fi
        cmd="$(join_and "${parts[@]}")"
      fi
      ;;
    java:maven)  cmd="$(mvn_bin) -B -ntp -DskipTests test-compile" ;;
    java:gradle) cmd="$(gradle_bin) --no-daemon testClasses" ;;
    java:sbt)
      if ! ensure_sbt; then zcc_error "java/sbt: sbt could not be installed"; return 1; fi
      cmd="sbt -batch Test/compile" ;;
    php:*)
      if ! zcc_has composer; then zcc_error "php: composer is not installed"; return 1; fi
      cmd="composer validate --no-check-publish --no-check-all --quiet && composer install --no-interaction --prefer-dist --no-progress" ;;
    dotnet:*) cmd="dotnet restore" ;;
    go:*)     cmd="go mod download" ;;
    ruby:*)
      if ! zcc_has bundle; then
        gem install --user-install bundler --no-document >/dev/null 2>&1 || true
        gem_bin="$(ruby -e 'print Gem.user_dir' 2>/dev/null)/bin"
        [ -d "$gem_bin" ] && zcc_add_path "$gem_bin"
      fi
      if ! zcc_has bundle; then zcc_error "ruby: bundler is not available"; return 1; fi
      cmd="bundle config set --local path vendor/bundle && bundle install" ;;
    swift:*)  cmd="swift package resolve" ;;
  esac
  run_cmd "$lang install" "$cmd"
}

# ---------- LINT ----------
# Returns via globals: lint_cmd (command) ; empty means no linter configured.
lint_cmd=""
lint_reason=""
find_lint() {
  local lang="$1" tool="$2"
  lint_cmd=""; lint_reason="no linter configured"
  case "$lang:$tool" in
    node:*)
      local script
      script="$(json_get package.json "p.scripts && p.scripts.lint" || true)"
      local pm; pm="$(node_pm)"
      if [ -n "$script" ]; then
        lint_cmd="$pm run lint"
      elif compgen -G "eslint.config.*" >/dev/null || compgen -G ".eslintrc*" >/dev/null || json_get package.json "'eslintConfig' in p" >/dev/null; then
        lint_cmd="npx --no-install eslint . || { echo 'eslint is configured but not installed as a dependency'; exit 1; }"
      elif [ -f biome.json ] || [ -f biome.jsonc ]; then
        lint_cmd="npx --no-install biome check . || { echo 'biome is configured but not installed as a dependency'; exit 1; }"
      fi
      ;;
    python:*)
      python_env_setup
      local linter=""
      if [ -f ruff.toml ] || [ -f .ruff.toml ] || grep -qsE '^\s*\[tool\.ruff' pyproject.toml; then
        linter=ruff
      elif [ -f .flake8 ] || grep -qsE '^\s*\[flake8\]' setup.cfg tox.ini; then
        linter=flake8
      fi
      if [ -n "$linter" ]; then
        if $py_run_prefix "$linter" --version >/dev/null 2>&1; then
          if [ "$linter" = ruff ]; then lint_cmd="$py_run_prefix ruff check ."; else lint_cmd="$py_run_prefix flake8"; fi
        elif python_uses_uv && uv run --frozen --with "$linter" "$linter" --version >/dev/null 2>&1; then
          if [ "$linter" = ruff ]; then lint_cmd="uv run --frozen --with ruff ruff check ."; else lint_cmd="uv run --frozen --with flake8 flake8"; fi
        elif $py_pip --disable-pip-version-check --quiet "$linter" >/dev/null 2>&1; then
          echo "$linter is configured but wasn't installed by the install phase; installed it for this run"
          if [ "$linter" = ruff ]; then lint_cmd="$py_run_prefix ruff check ."; else lint_cmd="$py_run_prefix flake8"; fi
        else
          lint_reason="$linter is configured but could not be installed"
        fi
      fi
      ;;
    java:maven)
      if grep -qs 'maven-checkstyle-plugin' pom.xml || [ -f checkstyle.xml ]; then lint_cmd="$(mvn_bin) -B -ntp checkstyle:check"
      elif grep -qs 'spotless-maven-plugin' pom.xml; then lint_cmd="$(mvn_bin) -B -ntp spotless:check"; fi
      ;;
    java:gradle)
      local f
      for f in build.gradle build.gradle.kts; do
        [ -f "$f" ] || continue
        if grep -qsE "spotless" "$f"; then lint_cmd="$(gradle_bin) --no-daemon spotlessCheck"; break; fi
        if grep -qsE "checkstyle" "$f"; then lint_cmd="$(gradle_bin) --no-daemon checkstyleMain checkstyleTest"; break; fi
      done
      ;;
    java:sbt)
      if grep -rqsE 'scalafmt' build.sbt project/*.sbt project/plugins.sbt 2>/dev/null; then
        ensure_sbt >/dev/null || true
        lint_cmd="sbt -batch scalafmtCheckAll"
      fi
      ;;
    php:*)
      local parts=()
      # php -l is built in to PHP; a syntax check for every PHP source file.
      parts+=("files=\$(git ls-files '*.php' 2>/dev/null); if [ -z \"\$files\" ]; then files=\$(find . -name '*.php' -not -path './vendor/*'); fi; if [ -n \"\$files\" ]; then echo \"\$files\" | xargs -n1 -P4 php -l > /dev/null && echo 'php -l: no syntax errors'; fi")
      if compgen -G "phpcs.xml*" >/dev/null || compgen -G ".phpcs.xml*" >/dev/null; then
        parts+=("./vendor/bin/phpcs")
      fi
      if compgen -G "phpstan.neon*" >/dev/null; then
        parts+=("./vendor/bin/phpstan analyse --no-progress")
      fi
      lint_cmd="$(join_and "${parts[@]}")"
      ;;
    dotnet:*)
      if [ -f .editorconfig ] && grep -qsE '^\s*(dotnet_|csharp_)' .editorconfig; then
        lint_cmd="dotnet format --verify-no-changes"
      else
        lint_reason="no .editorconfig with dotnet_/csharp_ style rules"
      fi
      ;;
    go:*)
      lint_cmd="go vet ./..."
      ;;
    ruby:*)
      if [ -f .rubocop.yml ] || [ -f .rubocop.yaml ]; then
        lint_cmd="bundle exec rubocop"
      fi
      ;;
    swift:*)
      if [ -f .swiftlint.yml ]; then
        if zcc_has swiftlint; then lint_cmd="swiftlint lint --strict"
        else lint_reason="swiftlint is configured (.swiftlint.yml) but not installed on this runner"; fi
      fi
      ;;
  esac
}

# ---------- TEST ----------
test_cmd=""
no_tests_reason=""
find_test() {
  local lang="$1" tool="$2"
  test_cmd=""; no_tests_reason=""
  case "$lang:$tool" in
    node:*)
      local script pm; pm="$(node_pm)"
      script="$(json_get package.json "p.scripts && p.scripts.test" || true)"
      if [ -z "$script" ] || printf '%s' "$script" | grep -q 'no test specified'; then
        no_tests_reason="package.json has no test script"
      else
        test_cmd="$pm test"
      fi
      ;;
    python:*)
      python_env_setup
      local has_tests=false
      if compgen -G "tests" >/dev/null || compgen -G "test" >/dev/null; then has_tests=true; fi
      if [ -n "$(find . -path ./.zcc-venv -prune -o -path ./.venv -prune -o \( -name 'test_*.py' -o -name '*_test.py' \) -print 2>/dev/null | head -n1)" ]; then has_tests=true; fi
      if $has_tests; then
        test_cmd="$py_run_prefix pytest -q"
      else
        no_tests_reason="no test files (tests/, test_*.py, *_test.py)"
      fi
      ;;
    java:maven)
      if [ -d src/test ]; then test_cmd="$(mvn_bin) -B -ntp test"; else no_tests_reason="no src/test directory"; fi
      ;;
    java:gradle)
      if [ -d src/test ]; then test_cmd="$(gradle_bin) --no-daemon test"; else no_tests_reason="no src/test directory"; fi
      ;;
    java:sbt)
      if [ -d src/test ]; then ensure_sbt >/dev/null || true; test_cmd="sbt -batch test"; else no_tests_reason="no src/test directory"; fi
      ;;
    php:*)
      if [ -x vendor/bin/phpunit ]; then
        if [ -f phpunit.xml ] || [ -f phpunit.xml.dist ] || [ -f phpunit.dist.xml ]; then test_cmd="vendor/bin/phpunit"
        elif [ -d tests ]; then test_cmd="vendor/bin/phpunit tests"
        elif [ -d test ]; then test_cmd="vendor/bin/phpunit test"
        else test_cmd="vendor/bin/phpunit"; fi
      elif json_get composer.json "p.scripts && p.scripts.test" >/dev/null; then
        test_cmd="composer test"
      else
        no_tests_reason="phpunit is not installed and composer.json has no test script"
      fi
      ;;
    dotnet:*)
      if [ -n "$(find . \( -name '*.cs' -o -name '*.fs' \) -print0 2>/dev/null | xargs -0 grep -lsE '\[(Fact|Theory|Test|TestMethod)\]?' 2>/dev/null | head -n1)" ]; then
        test_cmd="dotnet test"
      else
        no_tests_reason="no test projects found (no [Fact]/[Theory]/[Test]/[TestMethod])"
      fi
      ;;
    go:*)
      if [ -n "$(find . -name '*_test.go' -not -path './vendor/*' 2>/dev/null | head -n1)" ]; then
        test_cmd="go test ./..."
      else
        no_tests_reason="no *_test.go files"
      fi
      ;;
    ruby:*)
      if [ -d spec ] && { [ -f .rspec ] || grep -qs rspec Gemfile; }; then
        test_cmd="bundle exec rspec"
      elif [ -d test ]; then
        if [ -f Rakefile ] && grep -qsE 'Rake::TestTask|rake/testtask' Rakefile; then test_cmd="bundle exec rake test"
        else test_cmd='bundle exec ruby -Ilib -Itest -e "gem %q{minitest}; (Dir.glob(%q{test/**/*_test.rb}) + Dir.glob(%q{test/**/test_*.rb})).uniq.each { |f| require File.expand_path(f) }"'; fi
      elif [ -d spec ]; then
        test_cmd="bundle exec rspec"
      else
        no_tests_reason="no test/ or spec/ directory"
      fi
      ;;
    swift:*)
      if [ -d Tests ] && [ -n "$(find Tests -name '*.swift' 2>/dev/null | head -n1)" ]; then
        test_cmd="swift test"
      else
        no_tests_reason="no Tests/ directory"
      fi
      ;;
  esac
}

# ---------- dispatch ----------
override=""
case "$phase" in
  install) override="${ZCC_INSTALL:-}" ;;
  lint)    override="${ZCC_LINT:-}" ;;
  test)    override="${ZCC_TEST:-}" ;;
esac
fail_no_tests="$(zcc_lower "${ZCC_FAIL_NO_TESTS:-false}")"

if [ ! -s "$state/tasks" ]; then
  if [ -n "$override" ] && [ "$(zcc_lower "$override")" != skip ]; then
    zcc_group "$phase (override)"
    if run_cmd override "$override"; then zcc_record "-" "$phase" pass "override"; else zcc_record "-" "$phase" fail "override"; overall=1; fi
    zcc_endgroup
  else
    echo "zero-config-ci: $phase skipped (no language detected)"
    zcc_record "-" "$phase" skip "no language detected"
  fi
  exit "$overall"
fi

override_used=false
while IFS=$'\t' read -r lang tool; do
  [ -z "$lang" ] && continue
  label="$lang"
  case "$tool" in maven|gradle|sbt) label="java ($tool)";; esac
  zcc_group "$phase: $label"

  if [ "$(zcc_lower "$override")" = skip ]; then
    echo "$phase disabled by ${phase}-command: skip"
    zcc_record "$label" "$phase" skip "disabled by ${phase}-command: skip"
    zcc_endgroup
    continue
  fi

  if [ -n "$override" ]; then
    if $override_used && [ "$(wc -l < "$state/tasks")" -gt 1 ]; then
      echo "override ${phase}-command already ran once; not repeating it for $label"
      zcc_record "$label" "$phase" skip "override ran once"
      zcc_endgroup
      continue
    fi
    override_used=true
    if run_cmd override "$override"; then zcc_record "$label" "$phase" pass "override command"; else zcc_record "$label" "$phase" fail "override command"; overall=1; fi
    zcc_endgroup
    continue
  fi

  case "$phase" in
    install)
      if phase_install "$lang" "$tool"; then zcc_record "$label" install pass ""
      else zcc_record "$label" install fail ""; overall=1; fi
      ;;
    lint)
      find_lint "$lang" "$tool"
      if [ -z "$lint_cmd" ]; then
        zcc_notice "$label: lint skipped ($lint_reason)"
        zcc_record "$label" lint skip "$lint_reason"
      elif run_cmd lint "$lint_cmd"; then zcc_record "$label" lint pass ""
      else zcc_record "$label" lint fail ""; overall=1; fi
      ;;
    test)
      find_test "$lang" "$tool"
      if [ -z "$test_cmd" ]; then
        if [ "$fail_no_tests" = true ]; then
          zcc_error "$label: no tests found ($no_tests_reason) and fail-on-no-tests is true"
          zcc_record "$label" test fail "no tests ($no_tests_reason)"
          overall=1
        else
          zcc_warning "$label: no tests found ($no_tests_reason)"
          zcc_record "$label" test warn "no tests ($no_tests_reason)"
        fi
      else
        if [ "$lang" = python ] && ! python_uses_uv; then
          # make sure pytest is importable inside the project env
          if ! $py_run_prefix pytest --version >/dev/null 2>&1; then
            echo "pytest not installed in the project environment; installing pytest"
            $py_pip --disable-pip-version-check --quiet pytest || true
          fi
        fi
        if [ "$lang" = python ] && python_uses_uv; then
          if ! uv run --frozen pytest --version >/dev/null 2>&1; then
            echo "pytest not in uv environment; adding it for this run"
            uv run --frozen --with pytest pytest --version >/dev/null 2>&1 && test_cmd="uv run --frozen --with pytest pytest -q"
          fi
        fi
        if run_cmd test "$test_cmd"; then zcc_record "$label" test pass ""
        else zcc_record "$label" test fail ""; overall=1; fi
      fi
      ;;
  esac
  zcc_endgroup
done < "$state/tasks"

exit "$overall"
