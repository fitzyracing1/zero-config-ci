#!/usr/bin/env python3
"""Scan GitHub Actions workflows for missing or overly broad `permissions:`.

Generalizes the "Harden GitHub Actions permissions" changes from Joshua
Almeida's NASA and PayPal CI pull requests: a top-level `permissions:
contents: read`, plus per-job write scopes only where a job's steps clearly
need them (releases, Pages deploys, PR comments, CodeQL uploads, commits).

Modes
  check  report findings (exit 1 if any), with GitHub annotations when run in Actions
  diff   print a unified diff of the proposed fix
  fix    write the proposed fix to the local workflow files

The fix is additive only: it adds a missing top-level `permissions: contents: read`
(and per-job write scopes where a job clearly needs them). It never removes or narrows
anything a workflow already declares (write scopes, id-token, `permissions: {}`,
read scopes, write-all) and never touches jobs that call reusable workflows. When
adding the block could narrow a job it cannot analyse, the file is skipped and reported
as needing manual review. Over-broad existing scopes are reported as advisories.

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
ADVISORY_CODES = {"write-all", "read-all", "broad-write"}
TOKEN_RE = re.compile(r"GITHUB_TOKEN|github\.token|\bGH_TOKEN\b|\bgh\s+(api|pr|issue|release|run|workflow)\b")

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
    (re.compile(r"svenstaro/upload-release-action|actions/upload-release-asset|AButler/upload-release-assets|shogo82148/actions-upload-release-asset", re.I),
     {"contents": "write"}, "uploads release assets"),
    (re.compile(r"\bgh\s+pr\s+merge\b"), {"contents": "write", "pull-requests": "write"}, "merges pull requests (gh pr merge)"),
    (re.compile(r"sigstore/cosign-installer|\bcosign\s+sign\b|pypa/gh-action-pypi-publish", re.I), {"id-token": "write"}, "signs or publishes with OIDC"),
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
    uses_value: str = ""


@dataclass
class Finding:
    file: str
    line: int                   # 1-based
    code: str
    message: str
    job: str | None = None

    @property
    def severity(self) -> str:
        # `missing` is a real finding. Existing broad scopes are advisories: reported, never rewritten.
        return "advisory" if self.code in ADVISORY_CODES else "finding"

    def as_dict(self) -> dict:
        return {"file": self.file, "line": self.line, "code": self.code, "severity": self.severity,
                "job": self.job, "message": self.message}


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
            if not p.scopes:
                p.kind = "empty"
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
        uses_value = ""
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
                        uses_value = strip_comment(m.group("rest")).strip("'\"")
        jobs.append(Job(name=name, start=start, end=end, indent=ind,
                        perms=perms, text="".join(lines[start:end]),
                        uses_reusable=uses_reusable, uses_value=uses_value))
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
                                    "advisory: `permissions: write-all` grants write on every scope. Consider listing only the scopes needed (not changed by `fix`).", name))
            return
        if p.kind == "read-all":
            findings.append(Finding(path, p.line + 1, "read-all",
                                    "advisory: `permissions: read-all` grants read on every scope; `contents: read` is usually enough (not changed by `fix`).", name))
            return
        if p.kind == "expr":
            return
        if job is not None and job.uses_reusable:
            return  # the called workflow may need what is declared; we cannot see inside it
        for scope, lvl in p.scopes.items():
            if scope not in SCOPES:
                continue
            if lvl == "write":
                if needs.get(scope) == "write":
                    continue
                findings.append(Finding(path, p.line + 1, "broad-write",
                                        f"advisory: `{scope}: write` is declared but no step here is recognised as needing it. Verify before narrowing by hand (not changed by `fix`).", name))

    if top.present:
        # needs across all jobs (top-level applies to jobs without their own block)
        all_needs: dict[str, str] = {}
        for j in active_jobs:
            if j.perms.present:
                continue
            if j.uses_reusable:
                all_needs = {sc: "write" for sc in SCOPES}  # cannot see inside the called workflow
                break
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


def job_target(job: Job) -> dict[str, str]:
    needs, _ = detect_needs(job.text)
    target = {"contents": needs.get("contents", "read")}
    for sc, lvl in needs.items():
        target[sc] = lvl
    return target


def _live_text(text: str) -> str:
    return "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))


def _job_unsafe_reason(job: Job, root: str | None, depth: int = 0) -> str | None:
    """Why adding a top-level `contents: read` could narrow this job, or None if safe."""
    if job.perms.present:
        return None  # its own block always wins; we never touch it
    if job.uses_reusable:
        return _callee_unsafe_reason(job, root, depth)
    needs, _ = detect_needs(job.text)
    if any(l == "write" for l in needs.values()):
        return None  # we will give this job an explicit block with the inferred scopes
    if TOKEN_RE.search(_live_text(job.text)):
        return (f"job `{job.name}` uses the GITHUB_TOKEN or `gh`, and I can't tell whether it needs more than "
                "read access")
    return None


def _callee_unsafe_reason(job: Job, root: str | None, depth: int) -> str | None:
    uses = job.uses_value
    if not uses.startswith("./") or root is None or depth >= 3:
        return (f"job `{job.name}` calls reusable workflow `{uses or '?'}`, whose permissions can't be "
                "inspected, so a top-level `contents: read` could narrow it")
    path = os.path.join(root, uses.split("@")[0][2:])
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return f"job `{job.name}` calls `{uses}`, which could not be read"
    lines = text.splitlines(keepends=True)
    top, jobs_idx, _ = find_top_level(lines)
    if top.present and (top.kind in ("write-all", "expr") or any(v == "write" for v in top.scopes.values())):
        return f"job `{job.name}` calls `{uses}`, which declares write permissions"
    for cj in find_jobs(lines, jobs_idx):
        if cj.perms.present and (cj.perms.kind in ("write-all", "expr") or any(v == "write" for v in cj.perms.scopes.values())):
            return f"job `{job.name}` calls `{uses}`, whose job `{cj.name}` declares write permissions"
        if cj.uses_reusable:
            r = _callee_unsafe_reason(cj, root, depth + 1)
            if r:
                return f"job `{job.name}` calls `{uses}`: {r}"
            continue
        needs, _ = detect_needs(cj.text)
        if any(l == "write" for l in needs.values()):
            return f"job `{job.name}` calls `{uses}`, whose job `{cj.name}` needs write access"
        if TOKEN_RE.search(_live_text(cj.text)):
            return f"job `{job.name}` calls `{uses}`, whose job `{cj.name}` uses the GITHUB_TOKEN or `gh`"
    return None


def fix(text: str, path: str | None = None) -> tuple[str, list[str]]:
    """Return (new_text, notes). Additive only: never removes or narrows declared permissions."""
    lines = text.splitlines(keepends=True)
    top, jobs_idx, _ = find_top_level(lines)
    jobs = find_jobs(lines, jobs_idx)
    notes: list[str] = []
    if top.present:
        return text, notes  # nothing to add; whatever is declared stays exactly as written

    root = None
    if path:
        d = os.path.dirname(os.path.abspath(path))
        if os.path.basename(d) == "workflows" and os.path.basename(os.path.dirname(d)) == ".github":
            root = os.path.dirname(os.path.dirname(d))

    desired_top = {"contents": "read"}
    edits: list[tuple[int, int, list[str]]] = []

    if jobs_idx is None:
        # No active `jobs:` (for example a fully commented-out workflow): append the block at the end.
        block: list[str] = []
        if lines and lines[-1].strip() != "":
            block.append("\n")
        block += fmt_block(0, desired_top)
        edits.append((len(lines), len(lines), block))
    else:
        reasons = [r for r in (_job_unsafe_reason(j, root) for j in jobs) if r]
        if reasons:
            notes.append("needs manual review, not changed: " + "; ".join(reasons))
            return text, notes
        for j in jobs:
            if j.perms.present or j.uses_reusable:
                continue
            target = job_target(j)
            if any(v == "write" for v in target.values()):
                edits.append((j.start + 1, j.start + 1, fmt_block(_job_child_indent(lines, j), target)))
        # Insert directly above `jobs:` (before comment lines attached to it), one blank line each side.
        insert_at = jobs_idx
        while insert_at - 1 >= 0 and lines[insert_at - 1].strip().startswith("#"):
            insert_at -= 1
        run_start = insert_at
        while run_start - 1 >= 0 and lines[run_start - 1].strip() == "":
            run_start -= 1
        block = []
        if run_start > 0:
            block.append("\n")
        block += fmt_block(0, desired_top)
        if lines[insert_at].strip() != "":
            block.append("\n")
        edits.append((run_start, insert_at, block))

    edits.sort(key=lambda e: (e[0], e[1]), reverse=True)
    for start, end, repl in edits:
        lines[start:end] = repl
    return "".join(lines), notes


def _job_child_indent(lines: list[str], j: Job) -> int:
    for k in range(j.start + 1, j.end):
        if not is_blank_or_comment(lines[k]) and indent_of(lines[k]) > j.indent:
            return indent_of(lines[k])
    return j.indent + 2


def workflow_files(root: str) -> list[str]:
    wf = os.path.join(root, ".github", "workflows")
    if os.path.isfile(root) and root.endswith((".yml", ".yaml")):
        return [root]
    if os.path.isdir(root) and os.path.basename(os.path.normpath(root)) == "workflows":
        # The workflows directory itself (e.g. the sub-action's default path .github/workflows).
        wf = root
    elif not os.path.isdir(wf):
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
                    help="check: report (exit 1 on findings); diff: print proposed additions; fix: write them locally (additive only)")
    ap.add_argument("paths", nargs="*", default=["."],
                    help="repo root(s) or workflow file(s) (default: current directory)")
    ap.add_argument("--json", action="store_true", help="machine-readable findings (check mode)")
    ap.add_argument("--github", action="store_true",
                    help="emit GitHub Actions ::error annotations (automatic when GITHUB_ACTIONS=true)")
    ap.add_argument("--warn-only", action="store_true", help="check mode: annotate as warnings and exit 0")
    ap.add_argument("--strict", action="store_true", help="check mode: advisories (broad existing scopes) also fail")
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
    skipped: list[tuple[str, str]] = []
    for f in files:
        with open(f, encoding="utf-8") as fh:
            text = fh.read()
        findings, _, _ = analyze(rel(f), text)
        all_findings.extend(findings)
        if args.mode in ("diff", "fix"):
            new, notes = fix(text, f)
            for n in notes:
                skipped.append((f, n))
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
        real = [x for x in all_findings if x.severity == "finding"]
        advisories = [x for x in all_findings if x.severity == "advisory"]
        if args.json:
            print(json.dumps([x.as_dict() for x in all_findings], indent=2))
        else:
            for x in all_findings:
                loc = f"{x.file}:{x.line}" + (f" (job {x.job})" if x.job else "")
                print(f"{loc}: [{x.code}] {x.message}")
                if annotate:
                    if x.severity == "advisory":
                        level = "warning"
                    else:
                        level = "warning" if args.warn_only else "error"
                    job = f" (job {x.job})" if x.job else ""
                    print(f"::{level} file={x.file},line={x.line},title=permissions {x.code}::{x.message}{job}")
            if not all_findings:
                print(f"harden-permissions: {len(files)} workflow file(s) checked, permissions look least-privilege.")
            else:
                print(f"harden-permissions: {len(real)} finding(s) and {len(advisories)} advisory note(s) in {len(files)} workflow file(s). "
                      "Run `harden-permissions diff` to see the proposed additions (it never removes anything).")
        failing = real + (advisories if args.strict else [])
        return 1 if failing and not args.warn_only else 0

    out = sys.stderr if args.mode == "diff" else sys.stdout
    for f, n in skipped:
        print(f"harden-permissions: skipped {rel(f)}: {n}", file=out)
    if args.mode == "diff":
        if not changed:
            print("harden-permissions: nothing to add.", file=sys.stderr)
        return 0

    for f in changed:
        print(f"harden-permissions: updated {rel(f)} (additions only; local file; review with git diff)")
    if not changed:
        print("harden-permissions: nothing to add.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
