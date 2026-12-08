"""Tests for the permissions-hardening scanner and fixer.

Fixtures under tests/fixtures/permissions/ include the workflows from Joshua
Almeida's NASA (#377, #78, #268) and PayPal CI pull requests, as before/after
pairs (the "before" files are the upstream base-branch versions).
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOL = os.path.join(ROOT, "scripts", "harden_permissions.py")
FIX = os.path.join(ROOT, "tests", "fixtures", "permissions")

sys.path.insert(0, os.path.join(ROOT, "scripts"))
import harden_permissions as hp  # noqa: E402


def run(*args):
    return subprocess.run([sys.executable, TOOL, *args], capture_output=True, text=True, cwd=ROOT)


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def workflows(root):
    out = {}
    for dirpath, _, files in os.walk(root):
        for f in files:
            if f.endswith((".yml", ".yaml")):
                p = os.path.join(dirpath, f)
                out[os.path.relpath(p, root)] = p
    return out


class UpstreamBeforeAfter(unittest.TestCase):
    """Before versions must be flagged; fixed output must match expectations."""

    UPSTREAM = ["nasa_ncompare", "nasa_meza", "nasa_bplib", "paypal_Payouts-PHP-SDK_28"]

    def test_before_versions_are_flagged_missing(self):
        for name in self.UPSTREAM:
            with self.subTest(name=name):
                r = run("check", os.path.join(FIX, name, "before"))
                self.assertEqual(r.returncode, 1, r.stdout)
                self.assertIn("[missing]", r.stdout)

    def test_after_versions_pass_check(self):
        # `synthetic` is skipped here: it includes files the fixer deliberately leaves alone
        # (manual review), which still have a `missing` finding. It has its own tests.
        for name in os.listdir(FIX):
            after = os.path.join(FIX, name, "after")
            if not os.path.isdir(after) or name == "synthetic":
                continue
            with self.subTest(name=name):
                r = run("check", after)
                self.assertEqual(r.returncode, 0, r.stdout)

    def _fix_copy(self, src):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        dst = os.path.join(tmp, "repo")
        shutil.copytree(src, dst)
        r = run("fix", dst)
        self.assertEqual(r.returncode, 0, r.stderr)
        return dst

    def test_fixer_reproduces_nasa_and_paypal_hardening(self):
        for name in self.UPSTREAM:
            before = os.path.join(FIX, name, "before")
            after = workflows(os.path.join(FIX, name, "after"))
            fixed = workflows(self._fix_copy(before))
            for relf, bpath in workflows(before).items():
                with self.subTest(name=name, file=relf):
                    got = read(fixed[relf])
                    want = read(after[relf])
                    if name == "nasa_meza" and relf.endswith("generate-sbom.yml"):
                        # The PR put `contents: write` at the top level. The fixer keeps the
                        # top level read-only and grants contents: write on the one job that
                        # runs `git push`, which is stricter and equivalent for that job.
                        self.assertIn("permissions:\n  contents: read\n", got)
                        self.assertIn("    permissions:\n      contents: write\n", got)
                        continue
                    self.assertEqual(got, want)

    def test_synthetic_cases(self):
        before = os.path.join(FIX, "synthetic", "before")
        after = workflows(os.path.join(FIX, "synthetic", "after"))
        fixed = workflows(self._fix_copy(before))
        for relf in after:
            with self.subTest(file=relf):
                self.assertEqual(read(fixed[relf]), read(after[relf]))

    def test_fix_is_idempotent(self):
        for name in os.listdir(FIX):
            before = os.path.join(FIX, name, "before")
            if not os.path.isdir(before):
                continue
            fixed = self._fix_copy(before)
            snapshot = {k: read(v) for k, v in workflows(fixed).items()}
            run("fix", fixed)
            again = {k: read(v) for k, v in workflows(fixed).items()}
            with self.subTest(name=name):
                self.assertEqual(snapshot, again)
                r = run("check", fixed)
                if name == "synthetic":
                    # files left for manual review keep their `missing` finding; nothing else may
                    self.assertEqual(sorted(l.split(":")[0].split("/")[-1] for l in r.stdout.splitlines() if "[missing]" in l),
                                     ["remote-reusable.yml", "token-ambiguous.yml"])
                else:
                    self.assertEqual(r.returncode, 0, r.stdout)


REG = os.path.join(ROOT, "tests", "fixtures", "regression")


def removed_lines(before, after):
    import difflib
    out = []
    for l in difflib.unified_diff(before.splitlines(), after.splitlines(), lineterm="", n=0):
        if l.startswith("-") and not l.startswith("---") and l[1:].strip():
            out.append(l)
    return out


class AdditiveOnly(unittest.TestCase):
    """fix/diff may only ADD permissions. Cases come from real upstream workflows scanned in
    cnpm/cnpmcore, moveit/moveit2, prometheus-operator, orwa-mahmoud/adapttable and nightshift."""

    def fixed(self, path):
        text = read(path)
        new, notes = hp.fix(text, path)
        return text, new, notes

    def all_fixture_files(self):
        for base in (REG, FIX):
            for dirpath, _, files in os.walk(base):
                for f in files:
                    if f.endswith((".yml", ".yaml")):
                        yield os.path.join(dirpath, f)

    def test_no_fixture_ever_loses_a_line(self):
        n = 0
        for path in self.all_fixture_files():
            text, new, _ = self.fixed(path)
            with self.subTest(path=os.path.relpath(path, ROOT)):
                self.assertEqual(removed_lines(text, new), [])
            n += 1
        self.assertGreater(n, 40)

    def test_fix_is_noop_when_permissions_already_declared(self):
        cases = [
            "cnpmcore/.github/workflows/release-image.yml",       # job packages: write
            "cnpmcore/.github/workflows/release.yml",             # top-level writes + reusable call
            "prometheus-operator/.github/workflows/publish.yaml" if False else None,
            "prometheus-operator/.github/workflows/automerge-dependabot.yaml",  # contents/pull-requests write
            "adapttable/.github/workflows/release.yml",           # permissions: {} + job write/id-token
            "adapttable/.github/workflows/release-merge-gate.yml",
            "adapttable/.github/workflows/review.yml",
            "nightshift/.github/workflows/ci.yaml",               # extra read scopes
            "nightshift/.github/workflows/release-merge-gate.yaml",
            "nightshift/.github/workflows/hol-plugin-scanner.yml",
            "nightshift/.github/workflows/release-please.yaml",   # permissions: {}
        ]
        for c in filter(None, cases):
            path = os.path.join(REG, c)
            text, new, notes = self.fixed(path)
            with self.subTest(case=c):
                self.assertEqual(new, text)

    def test_cnpmcore_release_keeps_write_scopes_and_id_token(self):
        text, new, _ = self.fixed(os.path.join(REG, "cnpmcore/.github/workflows/release.yml"))
        for scope in ("contents: write", "deployments: write", "issues: write", "pull-requests: write", "id-token: write"):
            self.assertIn(scope, new)
        text, new, _ = self.fixed(os.path.join(REG, "cnpmcore/.github/workflows/release-image.yml"))
        self.assertIn("packages: write", new)
        self.assertIn("id-token: write", new)

    def test_adapttable_empty_permissions_left_alone(self):
        for f in ("release.yml", "review.yml"):
            text, new, _ = self.fixed(os.path.join(REG, "adapttable/.github/workflows", f))
            self.assertIn("permissions: {}", new)
        text, new, _ = self.fixed(os.path.join(REG, "adapttable/.github/workflows/release.yml"))
        self.assertIn("contents: write", new)
        self.assertIn("id-token: write", new)

    def test_nightshift_reports_nothing_and_changes_nothing(self):
        for f in os.listdir(os.path.join(REG, "nightshift/.github/workflows")):
            path = os.path.join(REG, "nightshift/.github/workflows", f)
            text, new, _ = self.fixed(path)
            findings, _, _ = hp.analyze(f, text)
            self.assertEqual([x for x in findings if x.severity == "finding"], [], f)
            self.assertEqual(new, text, f)

    def test_moveit2_docker_gets_only_top_level_read(self):
        text, new, notes = self.fixed(os.path.join(REG, "moveit2/.github/workflows/docker.yaml"))
        self.assertEqual(notes, [])
        self.assertEqual(removed_lines(text, new), [])
        self.assertEqual(new.count("packages: write"), text.count("packages: write"))
        added = [l for l in new.splitlines() if l not in text.splitlines()]
        self.assertEqual([l.strip() for l in added if l.strip()], ["permissions:", "contents: read"])

    def test_prometheus_publish_keeps_id_token_and_packages_write(self):
        text, new, _ = self.fixed(os.path.join(REG, "prometheus-operator/.github/workflows/publish.yaml"))
        self.assertIn("id-token: write", new)
        self.assertIn("packages: write", new)
        self.assertEqual(removed_lines(text, new), [])
        self.assertTrue(new.startswith(text.split("jobs:")[0].rstrip("\n") + "\n\npermissions:\n  contents: read\n") or "permissions:\n  contents: read\n\njobs:" in new)

    def test_prometheus_release_upload_gets_job_level_write(self):
        text, new, _ = self.fixed(os.path.join(REG, "prometheus-operator/.github/workflows/release.yaml"))
        self.assertIn("permissions:\n  contents: read\n\njobs:", new)
        self.assertIn("    permissions:\n      contents: write\n", new)
        self.assertEqual(removed_lines(text, new), [])

    def test_manual_review_instead_of_guessing(self):
        for name, needle in (("remote-reusable.yml", "reusable workflow"), ("token-ambiguous.yml", "GITHUB_TOKEN")):
            path = os.path.join(FIX, "synthetic", "before", name)
            text, new, notes = self.fixed(path)
            self.assertEqual(new, text, name)
            self.assertTrue(notes and needle in notes[0], name)

    def test_cli_reports_skip_and_writes_nothing_for_skipped(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        wf = os.path.join(tmp, ".github", "workflows")
        os.makedirs(wf)
        shutil.copy(os.path.join(FIX, "synthetic", "before", "remote-reusable.yml"), wf)
        r = run("fix", tmp)
        self.assertEqual(r.returncode, 0)
        self.assertIn("skipped", r.stdout)
        self.assertEqual(read(os.path.join(wf, "remote-reusable.yml")), read(os.path.join(FIX, "synthetic", "before", "remote-reusable.yml")))

    def test_local_reusable_callee_with_writes_blocks_top_level_add(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        wf = os.path.join(tmp, ".github", "workflows")
        os.makedirs(wf)
        with open(os.path.join(wf, "callee.yml"), "w") as fh:
            fh.write("on: workflow_call\njobs:\n  c:\n    runs-on: ubuntu-latest\n    permissions:\n      contents: write\n    steps:\n      - run: echo\n")
        caller = os.path.join(wf, "caller.yml")
        with open(caller, "w") as fh:
            fh.write("on: push\njobs:\n  call:\n    uses: ./.github/workflows/callee.yml\n")
        text, new, notes = self.fixed(caller)
        self.assertEqual(new, text)
        self.assertIn("write", notes[0])

    def test_advisories_do_not_fail_check_unless_strict(self):
        path = os.path.join(FIX, "synthetic", "before", "release.yml")  # permissions: write-all
        r = run("check", path)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("[write-all]", r.stdout)
        self.assertEqual(run("check", path, "--strict").returncode, 1)

    def test_missing_top_level_is_still_a_finding(self):
        r = run("check", os.path.join(FIX, "synthetic", "before", "remote-reusable.yml"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("[missing]", r.stdout)


class ScannerRules(unittest.TestCase):
    def codes(self, text):
        findings, _, _ = hp.analyze("wf.yml", text)
        return sorted(f.code for f in findings)

    def test_missing(self):
        self.assertEqual(self.codes("on: push\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo\n"), ["missing"])

    def test_top_level_read_ok(self):
        self.assertEqual(self.codes("on: push\npermissions:\n  contents: read\njobs:\n  a:\n    steps:\n      - run: echo\n"), [])

    def test_write_all(self):
        self.assertIn("write-all", self.codes("on: push\npermissions: write-all\njobs:\n  a:\n    steps:\n      - run: echo\n"))

    def test_read_all(self):
        self.assertIn("read-all", self.codes("on: push\npermissions: read-all\njobs:\n  a:\n    steps:\n      - run: echo\n"))

    def test_unused_write(self):
        text = "on: push\npermissions:\n  contents: write\njobs:\n  a:\n    steps:\n      - uses: actions/checkout@v5\n"
        self.assertEqual(self.codes(text), ["broad-write"])

    def test_justified_write_ok(self):
        text = ("on: push\npermissions:\n  contents: read\njobs:\n  a:\n    permissions:\n      contents: write\n"
                "    steps:\n      - run: git push origin HEAD\n")
        self.assertEqual(self.codes(text), [])

    def test_codeql_job_write_ok(self):
        text = ("on: push\npermissions:\n  contents: read\njobs:\n  analyze:\n    permissions:\n      actions: read\n"
                "      contents: read\n      security-events: write\n    steps:\n      - uses: github/codeql-action/analyze@v3\n")
        self.assertEqual(self.codes(text), [])

    def test_commented_permissions_do_not_count(self):
        text = "on: push\n# permissions:\n#   contents: read\njobs:\n  a:\n    steps:\n      - run: echo\n"
        self.assertEqual(self.codes(text), ["missing"])

    def test_job_level_permissions_cover_all_jobs(self):
        text = "on: push\njobs:\n  a:\n    permissions:\n      contents: read\n    steps:\n      - run: echo\n"
        self.assertEqual(self.codes(text), [])


class CliBehaviour(unittest.TestCase):
    def test_diff_does_not_write(self):
        src = os.path.join(FIX, "paypal_Payouts-PHP-SDK_28", "before")
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        dst = os.path.join(tmp, "repo")
        shutil.copytree(src, dst)
        before = {k: read(v) for k, v in workflows(dst).items()}
        r = run("diff", dst)
        self.assertEqual(r.returncode, 0)
        self.assertIn("+permissions:", r.stdout)
        self.assertIn("+  contents: read", r.stdout)
        self.assertEqual(before, {k: read(v) for k, v in workflows(dst).items()})

    def test_warn_only_exits_zero(self):
        r = run("check", os.path.join(FIX, "paypal_Payouts-PHP-SDK_28", "before"), "--warn-only")
        self.assertEqual(r.returncode, 0)
        self.assertIn("[missing]", r.stdout)

    def test_json_output(self):
        import json
        r = run("check", os.path.join(FIX, "paypal_Payouts-PHP-SDK_28", "before"), "--json")
        data = json.loads(r.stdout)
        self.assertEqual(data[0]["code"], "missing")

    def test_tool_has_no_network_or_process_code(self):
        import ast
        tree = ast.parse(read(TOOL))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        for mod in ("subprocess", "urllib", "http", "requests", "socket"):
            self.assertNotIn(mod, imported)


if __name__ == "__main__":
    unittest.main()
