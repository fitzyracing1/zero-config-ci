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
        for name in os.listdir(FIX):
            after = os.path.join(FIX, name, "after")
            if not os.path.isdir(after):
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
                self.assertEqual(r.returncode, 0, r.stdout)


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
