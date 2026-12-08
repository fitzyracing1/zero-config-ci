#!/usr/bin/env python3
"""Scan GitHub Actions workflows for missing or overly broad `permissions:`.

Generalizes the "Harden GitHub Actions permissions" changes from Joshua
Almeida's NASA and PayPal CI pull requests: a top-level `permissions:
contents: read`, plus per-job write scopes only where a job's steps clearly
need them (releases, Pages deploys, PR comments, CodeQL uploads, commits).

Modes
  check  report findings (exit 1 if any), with GitHub annotations when run in Actions
  diff   print a unified diff of the proposed least-privilege fix
  fix    write the proposed fix to the local workflow files

This tool only reads and (in fix mode) edits local files. It never runs git,
never pushes and never opens pull requests.

Stdlib only; no PyYAML needed. Edits are text-based so comments, quoting and
key order in the workflow are preserved.
"""
from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import sys
from dataclasses import dataclass, field

SCOPES = {
    "actions", "artifact-metadata", "attestations", "checks", "contents",
    "deployments", "discussions", "id-token", "issues", "models", "packages",
    "pages", "pull-requests", "repository-projects", "security-events", "statuses",
}
LEVELS = {"none": 0, "read": 1, "write": 2}

# (regex, {scope: level}, why). Matched against each step's `uses:` and `run:` text.
SIGNALS: list[tuple[re.Pattern, dict[str, str], str]] = [
    (re.compile(r"^\s*(-\s*)?(run:\s*[|>]?\s*)?git\s+push\b", re.M), {"contents": "write"}, "pushes commits (git push)"),
    (re.compile(r"(softprops/action-gh-release|ncipollo/release-action|actions/create-release|release-drafter/release-drafter|goreleaser/goreleaser-action|softprops/action-gh-release)", re.I),
     {"contents": "write"}, "creates a GitHub release"),
    (re.compile(r"\bgh\s+release\s+(create|upload|edit|delete)\b"), {"contents": "write"}, "creates a GitHub release (gh release)"),
    (re.compile(r"(stefanzweifel/git-auto-commit-action|EndBug/add-and-commit|planetscale/ghcommit-action)", re.I),
     {"contents": "write"}, "commits changes back to the repo"),
    (re.compile(r"peter-evans/create-pull-request", re.I),
     {"contents": "write", "pull-requests": "write"}, "opens a pull request"),
    (re.compile(r"actions/deploy-pages", re.I), {"pages": "write", "id-token": "write"}, "deploys GitHub Pages"),
    (re.compile(r"github/codeql-action/(analyze|upload-sarif)", re.I), {"security-events": "write"}, "uploads code scanning results"),
    (re.compile(r"(peter-evans/create-or-update-comment|marocchino/sticky-pull-request-comment|thollander/actions-comment-pull-request)", re.I),
     {"pull-requests": "write"}, "comments on pull requests"),
    (re.compile(r"\bgh\s+pr\s+(comment|review|edit|close|merge)\b"), {"pull-requests": "write"}, "comments on or edits pull requests (gh pr)"),
    (re.compile(r"actions/github-script[\s\S]*(pulls\.createReview|issues\.createComment|pulls\.createReviewComment)", re.I),
     {"pull-requests": "write"}, "posts PR comments with github-script"),
    (re.compile(r"\bgh\s+issue\s+(create|comment|edit|close)\b"), {"issues": "write"}, "creates or comments on issues (gh issue)"),
    (re.compile(r"actions/stale", re.I), {"issues": "write", "pull-requests": "write"}, "marks stale issues and PRs"),
    (re.compile(r"(actions/labeler|.*?/label-action)", re.I), {"pull-requests": "write"}, "labels pull requests"),
    (re.compile(r"docker/login-action[\s\S]*ghcr\.io", re.I), {"packages": "write"}, "pushes images to GHCR"),
    (re.compile(r"docker/build-push-action[\s\S]*ghcr\.io[\s\S]*push:\s*true", re.I), {"packages": "write"}, "pushes images to GHCR"),
    (re.compile(r"(aws-actions/configure-aws-credentials|google-github-actions/auth|azure/login)", re.I),
     {"id-token": "write"}, "may use OIDC federation to a cloud provider"),
    (re.compile(r"actions/attest(-build-provenance)?\b", re.I),
     {"attestations": "write", "id-token": "write"}, "creates artifact attestations"),
]


@dataclass
class Perms:
    present: bool = False
    kind: str = "none"          # none | read-all | write-all | map | expr | empty
    scopes: dict[str, str] = field(default_factory=dict)
    line: int = 0               # 0-based index of the `permissions:` line
    end: int = 0                # 0-based index after the last line of the block


@dataclass
class Job:
    name: str
    start: int                  # 0-based line of job key
    end: int                    # 0-based line after job block
    indent: int
    perms: Perms
    text: str
    uses_reusable: bool = False


@dataclass
class Finding:
    file: str
    line: int                   # 1-based
    code: str
    message: str
    job: str | None = None

    def as_dict(self) -> dict:
        return {"file": self.file, "line": self.line, "code": self.code, "job": self.job, "message": self.message}


def indent_of(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def is_blank_or_comment(line: str) -> bool:
    s = line.strip()
    return s == "" or s.startswith("#")


def strip_comment(value: str) -> str:
    # remove trailing comment not inside quotes (simple)
    out = []
    q = None
    for i, ch in enumerate(value):
        if q:
            out.append(ch)
            if ch == q:
                q = None
        elif ch in "'\"":
            q = ch
            out.append(ch)
        elif ch == "#" and (i == 0 or value[i - 1].isspace()):
            break
        else:
            out.append(ch)
    return "".join(out).strip()


TOP_KEY = re.compile(r"""^(?P<key>[A-Za-z_][\w-]*|"[^"]+"|'[^']+')\s*:(?P<rest>.*)$""")


def parse_permissions_at(lines: list[str], idx: int, key_indent: int) -> Perms:
    """Parse a permissions block whose `permissions:` key is on line idx."""
    p = Perms(present=True, line=idx)
    m = TOP_KEY.match(lines[idx].strip())
    rest = strip_comment(m.group("rest")) if m else ""
    if rest:
        val = rest.strip().strip("'\"")
        if val in ("read-all", "write-all"):
            p.kind = val
        elif val.startswith("${{"):
            p.kind = "expr"
        elif val.startswith("{"):
            p.kind = "map"
            for k, v in re.findall(r"([\w-]+)\s*:\s*([\w-]+)", val):
                p.scopes[k] = v
        else:
            p.kind = "expr"
        p.end = idx + 1
        return p
    # block mapping on following more-indented lines
    j = idx + 1
    child_indent = None
    while j < len(lines):
        line = lines[j]
        if is_blank_or_comment(line):
            j += 1
            continue
        ind = indent_of(line)
        if ind <= key_indent:
            break
        if child_indent is None:
            child_indent = ind
        mm = TOP_KEY.match(line.strip())
        if mm and ind == child_indent:
            k = mm.group("key").strip("'\"")
            v = strip_comment(mm.group("rest")).strip("'\"")
            p.scopes[k] = v
        j += 1
    # trim trailing blank/comment lines that belong after the block
    end = j
    while end - 1 > idx and is_blank_or_comment(lines[end - 1]):
        end -= 1
    p.end = end
    p.kind = "map" if p.scopes else "empty"
    return p


def find_top_level(lines: list[str]) -> tuple[Perms, int | None, int | None]:
    """Return (top-level perms, index of jobs: line, index of on: line)."""
    perms = Perms()
    jobs_idx = None
    on_idx = None
    for i, line in enumerate(lines):
        if is_blank_or_comment(line) or indent_of(line) != 0:
            continue
        m = TOP_KEY.match(line.rstrip("\n"))
        if not m:
            continue
        key = m.group("key").strip("'\"")
        if key == "permissions":
            perms = parse_permissions_at(lines, i, 0)
        elif key == "jobs":
            jobs_idx = i
        elif key == "on":
            on_idx = i
    return perms, jobs_idx, on_idx


def find_jobs(lines: list[str], jobs_idx: int | None) -> list[Job]:
    if jobs_idx is None:
        return []
    jobs: list[Job] = []
    job_indent = None
    i = jobs_idx + 1
    starts: list[tuple[int, str, int]] = []
    block_end = len(lines)
    while i < len(lines):
        line = lines[i]
        if is_blank_or_comment(line):
            i += 1
            continue
        ind = indent_of(line)
        if ind == 0:
            block_end = i
            break
        if job_indent is None:
            job_indent = ind
        if ind == job_indent:
            m = TOP_KEY.match(line.strip())
            if m:
                starts.append((i, m.group("key").strip("'\""), ind))
        i += 1
    for n, (start, name, ind) in enumerate(starts):
        end = starts[n + 1][0] if n + 1 < len(starts) else block_end
        # children
        child_indent = None
        perms = Perms()
        uses_reusable = False
        for j in range(start + 1, end):
            line = lines[j]
            if is_blank_or_comment(line):
                continue
            ci = indent_of(line)
            if ci <= ind:
                continue
            if child_indent is None:
                child_indent = ci
            if ci == child_indent:
                m = TOP_KEY.match(line.strip())
                if m:
                    key = m.group("key").strip("'\"")
                    if key == "permissions":
                        perms = parse_permissions_at(lines, j, ci)
                    elif key == "uses":
                        uses_reusable = True
        jobs.append(Job(name=name, start=start, end=end, indent=ind,
                        perms=perms, text="".join(lines[start:end]),
                        uses_reusable=uses_reusable))
    return jobs


def detect_needs(text: str) -> tuple[dict[str, str], list[str]]:
    needs: dict[str, str] = {}
    reasons: list[str] = []
    # ignore fully commented lines
    live = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
    for rx, scopes, why in SIGNALS:
        if rx.search(live):
            for s, lvl in scopes.items():
                if LEVELS.get(lvl, 0) > LEVELS.get(needs.get(s, "none"), 0):
                    needs[s] = lvl
            if why not in reasons:
                reasons.append(why)
    return needs, reasons


def effective(top: Perms, job: Job) -> Perms:
    return job.perms if job.perms.present else top


def granted_level(p: Perms, scope: str) -> str:
    if not p.present:
        return "default"       # repo/org default: could be write
    if p.kind == "write-all":
        return "write"
    if p.kind == "read-all":
        return "read"
    if p.kind == "empty":
        return "none"
    if p.kind == "expr":
        return "expr"
    return p.scopes.get(scope, "none")


def analyze(path: str, text: str) -> tuple[list[Finding], Perms, list[Job]]:
    lines = text.splitlines(keepends=True)
    top, jobs_idx, _ = find_top_level(lines)
    jobs = find_jobs(lines, jobs_idx)
    findings: list[Finding] = []
    active_jobs = [j for j in jobs]

    if not top.present:
        uncovered = [j for j in jobs if not j.perms.present]
        if jobs and not uncovered:
            pass  # every job declares its own permissions
        else:
            where = ""
            if jobs and len(uncovered) != len(jobs):
                where = " (jobs without their own permissions: " + ", ".join(j.name for j in uncovered) + ")"
            findings.append(Finding(path, (jobs_idx + 1) if jobs_idx is not None else 1, "missing",
                                    "no top-level `permissions:`; the GITHUB_TOKEN gets the repo/org default, "
                                    "which may be read/write. Add `permissions: contents: read`." + where))

    def check_block(p: Perms, job: Job | None, needs: dict[str, str]):
        name = job.name if job else None
        if not p.present:
            return
        if p.kind == "write-all":
            findings.append(Finding(path, p.line + 1, "write-all",
                                    "`permissions: write-all` grants write on every scope; use least privilege.", name))
            return
        if p.kind == "read-all":
            findings.append(Finding(path, p.line + 1, "read-all",
                                    "`permissions: read-all` grants read on every scope; `contents: read` is enough for checkout.", name))
            return
        if p.kind == "expr":
            return
        for scope, lvl in p.scopes.items():
            if scope not in SCOPES:
                continue
            if lvl == "write":
                if needs.get(scope) == "write":
                    continue
                findings.append(Finding(path, p.line + 1, "broad-write",
                                        f"`{scope}: write` is granted but no step here clearly needs it.", name))

    if top.present:
        # needs across all jobs (top-level applies to jobs without their own block)
        all_needs: dict[str, str] = {}
        for j in active_jobs:
            if j.perms.present:
                continue
            n, _ = detect_needs(j.text)
            for s, l in n.items():
                if LEVELS[l] > LEVELS.get(all_needs.get(s, "none"), 0):
                    all_needs[s] = l
        check_block(top, None, all_needs)
    for j in active_jobs:
        n, _ = detect_needs(j.text)
        if j.perms.present:
            check_block(j.perms, j, n)
    return findings, top, jobs


def fmt_block(indent: int, scopes: dict[str, str]) -> list[str]:
    pad = " " * indent
    out = [f"{pad}permissions:\n"]
    for s in sorted(scopes, key=lambda k: (k != "contents", k)):
        out.append(f"{pad}  {s}: {scopes[s]}\n")
    return out


def least_privilege_top(jobs: list[Job]) -> dict[str, str]:
    return {"contents": "read"}


def job_target(job: Job) -> dict[str, str]:
    needs, _ = detect_needs(job.text)
    target = {"contents": needs.get("contents", "read")}
    for s, l in needs.items():
        target[s] = l
    return target


def fix(text: str) -> str:
    lines = text.splitlines(keepends=True)
    top, jobs_idx, _ = find_top_level(lines)
    jobs = find_jobs(lines, jobs_idx)

    # Work bottom-up so earlier line indices stay valid: job blocks (later) first.
    edits: list[tuple[int, int, list[str]]] = []  # (start, end, replacement)

    # Determine job-level changes
    for j in jobs:
        target = job_target(j)
        needs_extra = {k: v for k, v in target.items() if not (k == "contents" and v == "read")}
        eff = effective(top, j)
        if j.perms.present:
            # Narrow or adjust the job block to target
            if j.perms.kind in ("write-all", "read-all") or _differs(j.perms, target):
                if j.perms.kind == "expr":
                    continue
                edits.append((j.perms.line, j.perms.end, fmt_block(_perm_indent(lines, j.perms), target)))
        else:
            if needs_extra:
                # job needs write scopes not granted by top-level read
                child_indent = _job_child_indent(lines, j)
                insert_at = _job_insert_point(lines, j)
                edits.append((insert_at, insert_at, fmt_block(child_indent, target)))

    # Top-level
    desired_top = {"contents": "read"}
    if top.present:
        if top.kind != "expr" and (top.kind in ("write-all", "read-all") or _differs(top, desired_top)):
            # keep nothing broader than read at top-level; writes move to jobs
            edits.append((top.line, top.end, fmt_block(0, desired_top)))
    else:
        if jobs_idx is None:
            # No active `jobs:` (e.g. a fully commented-out workflow, like
            # nasa/bplib static-analysis.yml before #268). Append at the end.
            block = []
            if lines and lines[-1].strip() != "":
                block.append("\n")
            block += fmt_block(0, desired_top)
            edits.append((len(lines), len(lines), block))
        else:
            # Insert directly above `jobs:` (before any comment lines attached to it).
            # Keep exactly one blank line on each side.
            insert_at = jobs_idx
            while insert_at - 1 >= 0 and lines[insert_at - 1].strip().startswith("#"):
                insert_at -= 1
            # Swallow a run of blank lines just above the insertion point so the
            # result has exactly one blank line before the permissions block.
            run_start = insert_at
            while run_start - 1 >= 0 and lines[run_start - 1].strip() == "":
                run_start -= 1
            block: list[str] = []
            if run_start > 0:
                block.append("\n")
            block += fmt_block(0, desired_top)
            if lines[insert_at].strip() != "":
                block.append("\n")
            edits.append((run_start, insert_at, block))

    # apply bottom-up; for equal starts, later-added first doesn't matter for non-overlapping
    edits.sort(key=lambda e: (e[0], e[1]), reverse=True)
    for start, end, repl in edits:
        lines[start:end] = repl
    return "".join(lines)


def _differs(p: Perms, target: dict[str, str]) -> bool:
    if p.kind == "empty":
        return bool(target)
    if p.kind == "map":
        return dict(p.scopes) != dict(target)
    return True


def _perm_indent(lines: list[str], p: Perms) -> int:
    return indent_of(lines[p.line])


def _job_child_indent(lines: list[str], j: Job) -> int:
    for k in range(j.start + 1, j.end):
        if not is_blank_or_comment(lines[k]) and indent_of(lines[k]) > j.indent:
            return indent_of(lines[k])
    return j.indent + 2


def _job_insert_point(lines: list[str], j: Job) -> int:
    # after the job key line (and any blank lines right after it)
    return j.start + 1


def workflow_files(root: str) -> list[str]:
    wf = os.path.join(root, ".github", "workflows")
    if os.path.isfile(root) and root.endswith((".yml", ".yaml")):
        return [root]
    if not os.path.isdir(wf):
        # A directory of workflow files (e.g. a fixtures folder) is scanned directly.
        if os.path.isdir(root) and not os.path.isdir(os.path.join(root, ".github")):
            wf = root
        else:
            return []
    out = []
    for name in sorted(os.listdir(wf)):
        if name.endswith((".yml", ".yaml")):
            out.append(os.path.join(wf, name))
    return out


def rel(path: str) -> str:
    try:
        return os.path.relpath(path)
    except ValueError:
        return path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="harden-permissions",
        description="Report or fix missing/overly broad GitHub Actions `permissions:` in .github/workflows. "
                    "Edits local files only; never pushes or opens pull requests.")
    ap.add_argument("mode", choices=["check", "diff", "fix"],
                    help="check: report (exit 1 on findings); diff: print proposed fix; fix: write proposed fix locally")
    ap.add_argument("paths", nargs="*", default=["."],
                    help="repo root(s) or workflow file(s) (default: current directory)")
    ap.add_argument("--json", action="store_true", help="machine-readable findings (check mode)")
    ap.add_argument("--github", action="store_true",
                    help="emit GitHub Actions ::error annotations (automatic when GITHUB_ACTIONS=true)")
    ap.add_argument("--warn-only", action="store_true", help="check mode: annotate as warnings and exit 0")
    args = ap.parse_args(argv)

    in_actions = os.environ.get("GITHUB_ACTIONS") == "true"
    annotate = args.github or in_actions

    files: list[str] = []
    for p in args.paths or ["."]:
        files.extend(workflow_files(p))
    files = list(dict.fromkeys(files))

    if not files:
        print("harden-permissions: no workflow files found under .github/workflows/")
        return 0

    all_findings: list[Finding] = []
    changed: list[str] = []
    for f in files:
        with open(f, encoding="utf-8") as fh:
            text = fh.read()
        findings, _, _ = analyze(rel(f), text)
        all_findings.extend(findings)
        if args.mode in ("diff", "fix"):
            new = fix(text)
            # Re-run until stable (one pass should do it, but guard)
            for _ in range(3):
                again = fix(new)
                if again == new:
                    break
                new = again
            if new != text:
                changed.append(f)
                if args.mode == "diff":
                    sys.stdout.writelines(difflib.unified_diff(
                        text.splitlines(keepends=True), new.splitlines(keepends=True),
                        fromfile=f"a/{rel(f)}", tofile=f"b/{rel(f)}"))
                else:
                    with open(f, "w", encoding="utf-8") as fh:
                        fh.write(new)

    if args.mode == "check":
        if args.json:
            print(json.dumps([x.as_dict() for x in all_findings], indent=2))
        else:
            for x in all_findings:
                loc = f"{x.file}:{x.line}" + (f" (job {x.job})" if x.job else "")
                print(f"{loc}: [{x.code}] {x.message}")
                if annotate:
                    level = "warning" if args.warn_only else "error"
                    job = f" (job {x.job})" if x.job else ""
                    print(f"::{level} file={x.file},line={x.line},title=permissions {x.code}::{x.message}{job}")
            if not all_findings:
                print(f"harden-permissions: {len(files)} workflow file(s) checked, permissions look least-privilege.")
            else:
                print(f"harden-permissions: {len(all_findings)} finding(s) in {len(files)} workflow file(s). "
                      "Run `harden-permissions diff` to see the proposed fix.")
        return 1 if all_findings and not args.warn_only else 0

    if args.mode == "diff":
        if not changed:
            print("harden-permissions: nothing to change.", file=sys.stderr)
        return 0

    # fix
    for f in changed:
        print(f"harden-permissions: updated {rel(f)} (local file only; review with git diff)")
    if not changed:
        print("harden-permissions: nothing to change.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
