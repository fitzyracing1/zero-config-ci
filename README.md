# zero-config-ci

One line of GitHub Actions that finds your project's language and runs **install → lint → test**.

Supports: Node, Python, Java (Maven/Gradle/sbt), PHP, .NET, Go, Ruby, Swift.

It also has an optional [fakegreen](https://github.com/fitzyracing1/fakegreen) check for AI-faked green builds, and an optional **permissions-hardening** check that finds workflows with missing or overly broad `permissions:`.

## Usage

```yaml
name: CI
on: [push, pull_request]

permissions:
  contents: read

jobs:
  ci:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v5
      - uses: fitzyracing1/zero-config-ci@v1
```

Add fakegreen to also catch AI agents faking a green build (give checkout the full history):

```yaml
      - uses: actions/checkout@v5
        with:
          fetch-depth: 0
      - uses: fitzyracing1/zero-config-ci@v1
        with:
          fakegreen: true
```

Check your workflows' `permissions:` at the same time:

```yaml
      - uses: fitzyracing1/zero-config-ci@v1
        with:
          harden: check
```

> Until `v1` exists, pin `@v0.1.0` (see [Releasing](#releasing)).

## Inputs

| Input | Default | What it does |
|---|---|---|
| `languages` | `auto` | Languages to run, or auto-detect |
| `steps` | `install,lint,test` | Which phases to run |
| `working-directory` | `.` | For monorepos |
| `node-version`, `python-version` | `.nvmrc` / `.node-version` / `engines`, `.python-version`, else the runner default | Toolchain versions, picked from the versions preinstalled on the runner |
| `java-version` | `17` | JDK picked from the runner's preinstalled JDKs |
| `install-command`, `lint-command`, `test-command` | auto | Override any phase (`skip` disables it) |
| `fail-on-no-tests` | `false` | Fail when no tests are found |
| `fakegreen` | `false` | Run [fakegreen](https://github.com/fitzyracing1/fakegreen) (`fitzyracing1/fakegreen@v1`) |
| `fakegreen-fail-on` | `high` | fakegreen severity that fails |
| `fakegreen-args` | `` | Extra arguments passed to fakegreen |
| `harden` | `off` | `check` scans `.github/workflows` for missing or overly broad `permissions:` and fails with annotations |

## Outputs

| Output | What it is |
|---|---|
| `detected-languages` | Comma-separated languages detected in `working-directory` |
| `result` | `pass` or `fail` |

Each run also writes a job summary table: language → install / lint / test result.

## What it detects

Marker files are looked for directly in `working-directory`. Polyglot repos run each detected language in this order.

| Language | Marker files | Install | Lint (only if configured) | Test |
|---|---|---|---|---|
| Node | `package.json` | `npm ci` (lockfile) / `npm install`, pnpm or yarn by lockfile | `lint` script, eslint or biome config | `test` script (npm's default placeholder counts as no tests) |
| Python | `pyproject.toml`, `requirements.txt`, `setup.py` | `uv sync --frozen` if `uv.lock`, else pip in a `.zcc-venv` | ruff or flake8 config | pytest |
| Java | `pom.xml`, `build.gradle(.kts)`, `build.sbt` | `mvn test-compile` / `gradle testClasses` / `sbt Test/compile` (wrappers used if present) | checkstyle / spotless / scalafmt if configured | `mvn test` / `gradle test` / `sbt test` |
| PHP | `composer.json` | `composer validate` + `composer install` | `php -l` (built in), phpcs / phpstan if configured | phpunit |
| .NET | `*.csproj`, `*.sln` | `dotnet restore` | `dotnet format --verify-no-changes` if `.editorconfig` has `dotnet_`/`csharp_` rules | `dotnet test` |
| Go | `go.mod` | `go mod download` | `go vet ./...` (built in) | `go test ./...` |
| Ruby | `Gemfile` | `bundle install` | rubocop if `.rubocop.yml` | rspec / rake test / minitest |
| Swift | `Package.swift` | `swift package resolve` | swiftlint if `.swiftlint.yml` and installed | `swift test` |

Lint is skipped with a notice when no linter is configured, so a missing tool never fails your repo. If no tests are found, it warns (or fails with `fail-on-no-tests: true`).

### Toolchains

This is a composite action, so it uses the toolchains preinstalled on GitHub-hosted Linux runners and the runner tool cache (`RUNNER_TOOL_CACHE`). If you ask for a version that isn't preinstalled, it warns and uses the runner default. To pin an exact version, put the official setup action before it:

```yaml
      - uses: actions/setup-node@v6
        with:
          node-version: 22
      - uses: fitzyracing1/zero-config-ci@v1
```

sbt isn't preinstalled; the action downloads the sbt runner (checksum-verified) when it finds `build.sbt`.

Supported runners: Linux (GitHub-hosted `ubuntu-latest`, which includes Swift). macOS/Windows aren't tested.

## Permissions hardening

Joshua's NASA and PayPal CI pull requests added least-privilege `permissions:` blocks by hand. This repo turns that into a tool.

**What it reports**
- Finding (fails the check): `missing`, no top-level `permissions:` (the `GITHUB_TOKEN` falls back to the repo/org default, which may be read/write).
- Advisories (reported, never fail the check unless `--strict`, never rewritten by `fix`):
  - `write-all` / `read-all`: every scope granted.
  - `broad-write`: a `write` scope that no step in that workflow/job is recognised as needing. Recognition is heuristic, so verify by hand before narrowing.

**What the fix does**
`diff` and `fix` only **add** missing permissions. They never remove or narrow anything a workflow already declares:
- Existing `permissions:` blocks are never touched: not `write-all`, not `permissions: {}`, not write scopes (`id-token`, `packages`, `contents`, …), not extra read scopes, at the top level or in a job. Jobs that call a reusable workflow are never touched.
- When the top-level block is missing, it adds `permissions: contents: read`, plus a job-level block for jobs without their own that clearly need write, for example:
  - releases / release asset uploads / `git push` / auto-commit / `gh pr merge` → `contents: write`
  - `actions/deploy-pages` → `pages: write`, `id-token: write`
  - PR comment actions / `gh pr comment` → `pull-requests: write`
  - `github/codeql-action/analyze` → `security-events: write`
- **Skips the file and says so** ("needs manual review, not changed") when a top-level `contents: read` could narrow a job it can't analyse (a job without its own block that calls a remote reusable workflow, or uses `GITHUB_TOKEN` / `gh` in a way it can't classify).
- Edits are text-based, so comments and formatting are kept. It's idempotent: running it twice changes nothing the second time.

**In the action:** `harden: check` reports findings as annotations and fails the job. Default is `off`. The action never edits files.

**Standalone CLI** (writes local files or prints a diff for review; it never pushes and never opens pull requests):

```sh
git clone https://github.com/fitzyracing1/zero-config-ci.git
cd your-repo
../zero-config-ci/bin/harden-permissions check   # report, exit 1 on findings
../zero-config-ci/bin/harden-permissions diff    # show the proposed fix
../zero-config-ci/bin/harden-permissions fix     # write the fix locally, then review with git diff
```

Other CLI flags: `--json`, `--github` (annotations), `--warn-only`, `--strict` (advisories also fail).

The tests use the workflows from the NASA hardening PRs (ncompare #377, meza #78, bplib #268) and PayPal CI PRs as before/after fixtures, plus real-world regression fixtures (`tests/fixtures/regression/`: cnpmcore, moveit2, prometheus-operator, adapttable, nightshift) proving `fix` never removes a scope. One difference: for meza's `generate-sbom.yml`, the PR set `contents: write` at the top level; the fixer keeps the top level at `contents: read` and grants `contents: write` only on the job that runs `git push`.

## Permissions

The action needs only `contents: read`. It does not push, comment, or upload anything, and reads no secrets. Tests that need credentials (like a sandbox API) stay in the caller's workflow.

## Development

```sh
bash tests/test_detect.sh                          # detection unit tests
python3 -m unittest discover -s tests -p 'test_*.py' -v   # permissions hardening tests
shellcheck -x scripts/*.sh bin/* tests/*.sh .github/scripts/*.sh
```

CI (`.github/workflows/ci.yml`) runs actionlint and shellcheck, the unit tests, and the action itself against `samples/<language>` with a pass case and a deliberately failing case for every language, plus the hardening and fakegreen paths.

## Releasing

Joshua does releases himself. See the pull request description for the tag steps (`v0.1.0`, then a moving `v1`).

## Support

This project is free, and its license stays as is. Support it through [GitHub Sponsors](https://github.com/sponsors/fitzyracing1):

- **$5/month Backer**
- **$15/month Insider**
- **$25 one-time**
- **$49/month lit-fixer Pro**
- **$100/month Team**
- **$199/month lit-fixer Team**
- **$400/month Guardrail Partner**

## License

MIT © 2026 Joshua Almeida
