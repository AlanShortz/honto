"""End to end: `python3 -m honto audit` on a copied fixture log tree and a temp git repo, without GitHub."""
import io
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr
from datetime import datetime, timezone
from unittest import mock

from honto import audit
from tests.helpers import CLAUDE_ROOT, make_repo

OLD = datetime(2026, 11, 1, tzinfo=timezone.utc).timestamp()


class AuditCliTest(unittest.TestCase):
    def setUp(self):
        self.repo = make_repo([("feat: add calc (#2)", {"app.py": "a = 1\nb = 2\n", "CLAUDE.md": "Be brief.\n"}, 10),
                               ("fix: b was wrong (#3)", {"app.py": "a = 1\nb = 3\n"}, 9)])
        self.tmp = tempfile.mkdtemp(prefix="honto-test-")
        self.root = os.path.join(self.tmp, "projects")
        shutil.copytree(CLAUDE_ROOT, self.root)
        for d, _, files in os.walk(self.root):
            for f in files:
                p = os.path.join(d, f)
                with open(p) as fh:
                    text = fh.read().replace("/work/repo-a", self.repo)   # session A ran in the temp repo
                with open(p, "w") as fh:
                    fh.write(text)
                os.utime(p, (OLD, OLD))   # as if retention had kept files since mid-November

    def tearDown(self):
        shutil.rmtree(self.repo)
        shutil.rmtree(self.tmp)

    def run_audit(self, *extra):
        out = os.path.join(self.tmp, "report.md")
        with redirect_stderr(io.StringIO()):
            rc = audit.main(["audit", "--repo", self.repo, "--claude-root", self.root, "--no-github",
                             "--days", "3650", "--out", out, *extra])
        self.assertEqual(rc, 0)
        with open(out) as f:
            return f.read()

    def test_report_structure_and_scoping(self):
        md = self.run_audit()
        order = ["## Top findings", "## Session continuity", "## Unneeded supervision", "## Context bloat",
                 "## Safeguard health", "## Regression signal", "## Unfinished work", "## Evidence sources", "## Limits"]
        self.assertEqual(sorted(order, key=md.index), order)
        self.assertIn("4 agent turns were stopped", md)            # session A only: B ran elsewhere
        self.assertIn("| GitHub (gh) | skipped | --no-github |", md)
        self.assertIn("_Skipped: no GitHub data", md)
        self.assertIn("Want me to open the PR?", md)               # excerpts on by default

    def test_no_excerpts(self):
        md = self.run_audit("--no-excerpts")
        self.assertNotIn("Want me to open the PR?", md)
        self.assertNotIn("Waiting on CI", md)
        self.assertNotIn("session limit", md)
        self.assertNotIn("b was wrong", md)

    def test_user_level_claude_md_only_with_sessions_in_scope(self):
        home = os.path.join(self.tmp, "home")
        os.makedirs(os.path.join(home, ".claude"))
        with open(os.path.join(home, ".claude", "CLAUDE.md"), "w") as f:
            f.write("user-level rules\n")
        with mock.patch.dict(os.environ, {"HOME": home}):
            self.assertIn("home/.claude/CLAUDE.md | 17 |", self.run_audit())  # this machine's sessions read it
            empty = os.path.join(self.tmp, "no-sessions")
            os.makedirs(empty)
            md = self.run_audit("--claude-root", empty)                     # someone else's repo: not theirs
        self.assertNotIn("home/.claude/CLAUDE.md", md)


if __name__ == "__main__":
    unittest.main()
