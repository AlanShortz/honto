"""Git adapter + regression signal (SZZ) and the static CLAUDE.md scan (context)."""
import os
import re
import shutil
import unittest

from honto import diagnostics as dx
from honto.adapters import git_repo
from tests.helpers import NEVER, assert_mutation_kills, make_repo

CALC = "def calc(xs):\n    total = 0\n    for x in xs[1:]:\n        total += x\n    return total\n"
CALC_FIXED = CALC.replace("xs[1:]", "xs")
SINCE = __import__("time").time() - 90 * 86400


class RegressionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bad = make_repo([
            ("chore: start (#1)", {"README.md": "calc\n"}, 200),                 # before the window
            ("feat: add calc (#2)", {"app.py": CALC}, 10),
            ("fix: calc skipped the first item (#3)", {"app.py": CALC_FIXED, "tests/test_app.py": "x = 1\n"}, 9),
        ])
        cls.clean = make_repo([
            ("feat: add calc (#2)", {"app.py": CALC}, 10),
            ("fix: document calc (#3)", {"app.py": CALC + "\n\ndef doc():\n    return 'sums'\n"}, 9),  # additions only
            ("fix: flaky test (#4)", {"tests/test_app.py": "x = 2\n"}, 8),                             # tests only
        ])

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.bad)
        shutil.rmtree(cls.clean)

    def check_positive(self):
        h = git_repo.history(self.bad, SINCE, "local/bad")
        self.assertEqual((h.commits_in_window, h.fix_commits), (2, 1))
        sec = dx.regressions([h])
        self.assertEqual(len(sec.findings), 1)
        self.assertEqual(h.links[0].pr, "3")
        self.assertEqual([c["pr"] for c in h.links[0].causes], ["2"])

    def test_positive(self):
        self.check_positive()

    def test_negative_control(self):
        h = git_repo.history(self.clean, SINCE, "local/clean")
        self.assertEqual(h.fix_commits, 2)
        self.assertEqual(dx.regressions([h]).findings, [])

    def test_mutation_fix_detector_broken(self):
        assert_mutation_kills(self, self.check_positive, ("honto.adapters.git_repo.FIX", NEVER))

    def test_mutation_every_path_skipped(self):
        assert_mutation_kills(self, self.check_positive, ("honto.adapters.git_repo.SKIP_PATH", re.compile(".")))


class InstructionScanTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        claude = ("# Rules\nSee @README.md for everything.\nMail me@example.com, use `@types/node`.\n"
                  "```\n@ignored-in-fence.md\n```\nAlso @docs/missing.md\n")
        cls.big = make_repo([("docs (#1)", {"CLAUDE.md": claude, "README.md": "x" * 40_000 + "\n@docs/deep.md\n",
                                            "docs/deep.md": "y" * 1000}, 5)])
        with open(os.path.join(cls.big, "README.md"), "w") as f:   # a stale/edited working tree must not matter
            f.write("tiny")
        cls.small = make_repo([("docs (#1)", {"CLAUDE.md": "# Rules\nRun the tests.\n", "AGENTS.md": "Be brief.\n"}, 5)])

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.big)
        shutil.rmtree(cls.small)

    def check_positive(self):
        files = git_repo.instruction_files(self.big, "local/big")
        self.assertEqual(len(files), 1)
        f = files[0]
        self.assertEqual([i.path.split("/", 1)[1] for i in f.imports], ["README.md"])
        self.assertEqual(f.import_bytes, 40_000 + len("\n@docs/deep.md\n") + 1000)
        self.assertEqual(f.missing_imports, ["docs/missing.md"])
        sec = dx.context([], files)
        self.assertEqual(len(sec.findings), 1)
        self.assertIn("@imports 41,015 bytes", sec.findings[0].title)

    def test_positive(self):
        self.check_positive()

    def test_negative_control(self):
        files = git_repo.instruction_files(self.small, "local/small")
        self.assertEqual(len(files), 2)
        self.assertEqual(dx.context([], files).findings, [])

    def test_mutation_import_parser_broken(self):
        assert_mutation_kills(self, self.check_positive, ("honto.adapters.git_repo.IMPORT", NEVER))


class FixSubjectTest(unittest.TestCase):
    def test_fix_conventions(self):
        for subj in ["fix: x", "fix(menu): x", "Fix the loop", "Cloud capture: fix the restart loop", "hotfix: y"]:
            self.assertTrue(git_repo.FIX.match(subj), subj)
        for subj in ["feat: prefix handling", "Prefix the fixture", "docs: how we fix things later on in the guide x"]:
            self.assertFalse(git_repo.FIX.match(subj), subj)


class IdentityTest(unittest.TestCase):
    def test_remote_normalization(self):
        for url in ["git@github.com:Acme/Widget.git", "https://github.com/acme/widget", "ssh://git@github.com/acme/widget.git"]:
            self.assertEqual(git_repo.normalize_remote(url), "github.com/acme/widget")
        self.assertEqual(git_repo.github_slug("github.com/acme/widget"), "acme/widget")


if __name__ == "__main__":
    unittest.main()
