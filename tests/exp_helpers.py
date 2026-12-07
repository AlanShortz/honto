"""A small repository of merged PRs (squash and merge-commit), with a Python package and unittest tests."""
import os
import shlex
import subprocess
import sys
import tempfile

ENV = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="t",
           GIT_COMMITTER_EMAIL="t@example.com", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
TEST_COMMAND = f"{shlex.quote(sys.executable)} -m unittest {{tests}}"

CALC = "def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return b - a\n"
CALC_FIXED = CALC.replace("return b - a", "return a - b")
TEST_CALC = ("import unittest\n\nfrom calc import add, sub\n\n\nclass T(unittest.TestCase):\n"
             "    def test_add(self):\n        self.assertEqual(add(1, 2), 3)\n")
TEST_CALC_SUB = TEST_CALC + "\n    def test_sub(self):\n        self.assertEqual(sub(5, 3), 2)\n"
MUL = "\n\ndef mul(a, b):\n    return a * b\n"
TEST_MUL = ("import unittest\n\nfrom calc import mul\n\n\nclass M(unittest.TestCase):\n"
            "    def test_mul(self):\n        self.assertEqual(mul(2, 3), 6)\n")


def git(repo, *args, env=None):
    return subprocess.run(["git", "-C", repo, "-c", "core.hooksPath=" + os.devnull, *args], check=True,
                          capture_output=True, text=True, env=env or ENV).stdout.strip()


def write(repo, files):
    for f, content in files.items():
        p = os.path.join(repo, f)
        if content is None:
            os.remove(p)
            continue
        os.makedirs(os.path.dirname(p) or repo, exist_ok=True)
        with open(p, "w") as fh:
            fh.write(content)


def commit(repo, msg, files, days_ago=5):
    write(repo, files)
    git(repo, "add", "-A")
    when = f"@{int(__import__('time').time()) - days_ago * 86400} +0000"
    git(repo, "commit", "-q", "-m", msg, env=dict(ENV, GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when))
    return git(repo, "rev-parse", "HEAD")


def merge_pr(repo, number, title, files, days_ago=4):
    """A GitHub-style merge commit: a branch with one commit, merged with --no-ff."""
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "-b", f"pr{number}")
    commit(repo, title, files, days_ago)
    git(repo, "checkout", "-q", "main")
    when = f"@{int(__import__('time').time()) - days_ago * 86400} +0000"
    git(repo, "merge", "-q", "--no-ff", f"pr{number}", "-m", f"Merge pull request #{number} from someone/pr{number}",
        "-m", title, env=dict(ENV, GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when))
    git(repo, "branch", "-q", "-D", f"pr{number}")
    return base, git(repo, "rev-parse", "HEAD")


def build_repo():
    """Returns (path, shas): main with a fix PR (squash), a feature PR (merge commit) and PRs every filter drops."""
    repo = tempfile.mkdtemp(prefix="honto-exp-repo-")
    git(repo, "init", "-q", "-b", "main")
    s = {}
    s["root"] = commit(repo, "initial", {"calc.py": CALC, "tests/__init__.py": "", "tests/test_calc.py": TEST_CALC,
                                         "README.md": "calc\n"}, 30)
    s["fix_base"] = s["root"]
    s["fix"] = commit(repo, "fix: sub returns the wrong sign (#2)", {"calc.py": CALC_FIXED,
                                                                     "tests/test_calc.py": TEST_CALC_SUB}, 20)
    s["feat_base"], s["feat"] = merge_pr(repo, 3, "Add multiplication to the calculator",
                                         {"calc.py": CALC_FIXED + MUL, "tests/test_mul.py": TEST_MUL}, 15)
    commit(repo, "docs: mention sub (#4)", {"README.md": "calc: add and sub\n"}, 12)
    commit(repo, "Fix login token refresh (#5)", {"auth.py": "X = 1\n", "tests/test_auth.py": TEST_CALC}, 11)
    commit(repo, "test: more add cases (#6)", {"tests/test_calc.py": TEST_CALC_SUB + "\n"}, 10)
    commit(repo, "tweak readme directly", {"README.md": "calc!\n"}, 9)
    commit(repo, "feat: store results (#7)", {"migrations/001.sql": "create table r (x int);\n",
                                               "store.py": "Y = 2\n", "tests/test_store.py": TEST_CALC}, 8)
    commit(repo, "Revert \"feat: store results\" (#8)", {"store.py": None, "tests/test_store.py": None,
                                                           "migrations/001.sql": None}, 7)
    return repo, s
