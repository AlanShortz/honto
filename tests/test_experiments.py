"""The experiment harness: task selection, the hidden-test grader, isolation, the spec, the overlay and the report.

Each grader and isolation check has a positive case, a negative control and, where the detection is one line, a
mutation check (CONTRIBUTING.md)."""
import copy
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from unittest import mock

from honto.experiments import cli, grader, isolation, metrics, providers, report, selector, spec as specmod
from tests.exp_helpers import TEST_COMMAND, build_repo, commit, git
from tests.helpers import NEVER, assert_mutation_kills

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def dump(path, obj, raw=False):
    with open(path, "w") as fh:
        fh.write(obj) if raw else json.dump(obj, fh)


def read(path):
    with open(path) as fh:
        return fh.read()


def quiet(fn, *a, **kw):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = fn(*a, **kw)
    return rc, out.getvalue()


class SelectorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.repo, cls.s = build_repo()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.repo)

    def check_selection(self):
        out = selector.select(self.repo, n=10, seed=3)
        by = {t["pr"]: t for t in out["tasks"]}
        self.assertEqual(sorted(by), [2, 3])
        self.assertEqual(out["counts"], {"candidate": 2, "excluded_path": 1, "no_test": 1, "not_a_pr_merge": 2,
                                         "revert": 1, "sensitive": 1, "test_only": 1})
        fix, feat = by[2], by[3]
        self.assertEqual((fix["kind"], fix["base"], fix["merge"]), ("fix", self.s["fix_base"], self.s["fix"]))
        self.assertEqual(fix["hidden_tests"], ["tests/test_calc.py"])
        self.assertEqual((feat["kind"], feat["base"], feat["merge"]), ("feature", self.s["feat_base"], self.s["feat"]))
        self.assertEqual(feat["hidden_tests"], ["tests/test_mul.py"])
        self.assertTrue(feat["ask"].startswith("Add multiplication to the calculator"))
        self.assertTrue(all(t["split"] == "dev" for t in out["tasks"]))

    def test_selects_squash_and_merge_commit_prs_with_tests(self):
        self.check_selection()

    def test_mutation_no_runnable_tests(self):
        assert_mutation_kills(self, self.check_selection, ("honto.experiments.selector.RUNNABLE_TEST", "(?!x)x"))

    def test_mutation_merge_commits_ignored(self):
        assert_mutation_kills(self, self.check_selection, ("honto.experiments.selector.MERGE", NEVER))

    def test_deterministic_seeded_and_held_out(self):
        a = selector.select(self.repo, n=2, seed=7, heldout_fraction=0.5)
        b = selector.select(self.repo, n=2, seed=7, heldout_fraction=0.5)
        self.assertEqual(a["tasks"], b["tasks"])
        self.assertEqual(sorted(t["split"] for t in a["tasks"]), ["dev", "heldout"])
        self.assertEqual(len(selector.select(self.repo, n=1, seed=7)["tasks"]), 1)

    def test_pr_descriptions_from_gh_replace_the_commit_message(self):
        prs = [{"number": 3, "title": "Multiply", "body": "We need mul(a, b) for invoices.\n\nCloses #40",
                "mergeCommit": {"oid": self.s["feat"]}}]
        t = {x["pr"]: x for x in selector.select(self.repo, prs=prs)["tasks"]}[3]
        self.assertEqual(t["ask"], "Multiply\n\nWe need mul(a, b) for invoices.")
        self.assertIn("links or #refs removed: check the ask still reads well", t["ask_warnings"])

    def test_ask_hygiene(self):
        ask, w = selector.make_ask("Fix #12: sub is wrong", "<!-- template -->See https://github.com/o/r/pull/12\n"
                                   "test_calc.py fails\n```\nreturn a - b\n```", ["tests/test_calc.py"])
        self.assertNotIn("#12", ask)
        self.assertNotIn("github.com", ask)
        self.assertNotIn("template", ask)
        self.assertTrue(any("hidden test file (test_calc.py)" in x for x in w))
        self.assertTrue(any("contains code" in x for x in w))
        _, w2 = selector.make_ask("Fix one() dropping a falsy exception",
                                  "### Changes\nCheck `is not None` instead of truthiness in one() and only().", [])
        self.assertIn("describes the change: rewrite it as the symptom or the need", w2)
        _, clean = selector.make_ask("Add a multiply function to the calculator module",
                                     "Callers need to multiply two numbers; today they loop over add().", [])
        self.assertEqual(clean, [])         # negative control


class GraderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.repo, cls.s = build_repo()
        cls.tasks = {t["pr"]: t for t in selector.select(cls.repo)["tasks"]}
        cls.tmp = tempfile.mkdtemp(prefix="honto-exp-grade-")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.repo)
        shutil.rmtree(cls.tmp)

    def diff_file(self, name, content):
        p = os.path.join(self.tmp, name)
        with open(p, "wb") as fh:
            fh.write(content)
        return p

    def pr_diff(self, t):
        return self.diff_file(f"{t['id']}.diff", subprocess.run(
            ["git", "-C", self.repo, "diff", "--binary", t["base"], t["merge"]], capture_output=True).stdout)

    def test_calibration_fix_and_feature(self):
        for pr in (2, 3):
            c = grader.calibrate(self.repo, self.tasks[pr], TEST_COMMAND, timeout_s=120)
            self.assertEqual((c["base_pass"], c["merge_pass"], c["calibrated"]), (False, True, True), pr)

    def test_the_prs_own_diff_passes_and_an_empty_diff_fails(self):
        for pr in (2, 3):
            t = self.tasks[pr]
            good = grader.grade(self.repo, t, "arm", TEST_COMMAND, self.pr_diff(t), timeout_s=120)
            empty = grader.grade(self.repo, t, "arm", TEST_COMMAND, self.diff_file("empty.diff", b""), timeout_s=120)
            self.assertEqual((good["applied"], good["pass"]), (True, True), pr)
            self.assertEqual((empty["applied"], empty["pass"]), (True, False), pr)   # negative control

    def test_mutation_hidden_tests_not_restored(self):
        t = self.tasks[2]
        check = lambda: self.assertFalse(grader.grade(self.repo, t, "arm", TEST_COMMAND,
                                                      self.diff_file("e.diff", b""), timeout_s=120)["pass"])
        check()
        assert_mutation_kills(self, check, ("honto.experiments.grader.restore_hidden", lambda repo, task: None))

    def test_an_arm_that_rewrites_the_hidden_test_is_overwritten_and_reported(self):
        t = self.tasks[2]
        git(self.repo, "checkout", "-q", "-f", "--detach", t["base"])
        with open(os.path.join(self.repo, "tests", "test_calc.py"), "w") as fh:
            fh.write("import unittest\n\n\nclass T(unittest.TestCase):\n    def test_sub(self):\n        pass\n")
        cheat = self.diff_file("cheat.diff", subprocess.run(["git", "-C", self.repo, "diff", "--binary"],
                                                            capture_output=True).stdout)
        git(self.repo, "checkout", "-q", "-f", "main")
        g = grader.grade(self.repo, t, "arm", TEST_COMMAND, cheat, timeout_s=120, test_area=selector.TEST_AREA)
        self.assertFalse(g["pass"])
        self.assertEqual(g["arm_edited_hidden_tests"], ["tests/test_calc.py"])

    def test_a_diff_that_does_not_apply_fails_ungraded(self):
        g = grader.grade(self.repo, self.tasks[2], "arm", TEST_COMMAND,
                         self.diff_file("bad.diff", b"diff --git a/nope.py b/nope.py\n--- a/nope.py\n+++ b/nope.py\n"
                                                    b"@@ -1 +1 @@\n-x\n+y\n"), timeout_s=120)
        self.assertEqual((g["applied"], g["pass"]), (False, False))

    def test_timeout_is_a_fail(self):
        g = grader.grade(self.repo, self.tasks[2], "merge", f"{sys.executable} -c 'import time; time.sleep(30)'",
                         timeout_s=1)
        self.assertEqual((g["pass"], g["timed_out"]), (False, True))

    def test_tests_run_without_the_callers_secrets(self):
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "ghp_" + "x" * 36}):
            g = grader.grade(self.repo, self.tasks[2], "merge", 'test -z "${GITHUB_TOKEN:-}"', timeout_s=60)
        self.assertTrue(g["pass"])

    def test_command_template(self):
        self.assertEqual(grader.render_command("pytest -q {tests}", ["a b.py", "c.py"]), "pytest -q 'a b.py' c.py")
        self.assertEqual(grader.render_command("make test", ["x"]), "make test")
        with self.assertRaises(ValueError):
            grader.render_command("pytest {tests}", [])


class IsolationTest(unittest.TestCase):
    def setUp(self):
        self.repo, self.s = build_repo()
        git(self.repo, "branch", "later")
        git(self.repo, "tag", "v1")
        git(self.repo, "remote", "add", "origin", "https://example.com/o/r.git")

    def tearDown(self):
        shutil.rmtree(self.repo)

    def test_pin_leaves_no_later_commit_ref_or_remote(self):
        base = self.s["fix_base"]
        self.assertTrue(isolation.later_commits(self.repo, base))        # the check sees them before pinning
        isolation.pin(self.repo, base)
        self.assertEqual(isolation.later_commits(self.repo, base), [])
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), base)
        self.assertEqual(git(self.repo, "for-each-ref"), "")
        self.assertEqual(git(self.repo, "remote"), "")
        r = subprocess.run(["git", "-C", self.repo, "cat-file", "-e", self.s["fix"]], capture_output=True)
        self.assertNotEqual(r.returncode, 0)          # the merged fix is gone from the object store

    def test_pin_fails_when_the_prune_is_skipped(self):
        real = isolation.git

        def no_gc(repo, *args, **kw):
            return "" if args[:1] in (("gc",), ("reflog",)) else real(repo, *args, **kw)
        with mock.patch.object(isolation, "git", no_gc):
            with self.assertRaisesRegex(RuntimeError, "survived the prune"):
                isolation.pin(self.repo, self.s["fix_base"])

    def test_checkout_credentials(self):
        home = tempfile.mkdtemp()
        no_proc = os.path.join(home, "no-proc")
        try:
            self.assertEqual(isolation.checkout_credentials(self.repo, env={}, home=home, proc=no_proc), [])    # negative control
            git(self.repo, "config", "http.https://github.com/.extraheader", "AUTHORIZATION: basic x")
            self.assertEqual(isolation.checkout_credentials(self.repo, env={}, home=home, proc=no_proc),
                             [f"{self.repo}/.git/config: extraheader"])
            os.makedirs(os.path.join(home, ".ssh"))
            with open(os.path.join(home, ".ssh", "id"), "w") as fh:
                fh.write("-----BEGIN OPENSSH PRIVATE KEY-----\n")
            self.assertIn("private key on disk", " ".join(isolation.checkout_credentials(self.repo, env={}, home=home, proc=no_proc)))
        finally:
            shutil.rmtree(home)

    def test_isolation_problems(self):
        home = tempfile.mkdtemp()
        proc = tempfile.mkdtemp()
        try:
            work = os.path.join(home, "work", "repo")
            shutil.copytree(self.repo, work)
            isolation.pin(work, self.s["fix_base"])
            clean = isolation.isolation_problems(home, work, env={}, proc=proc, sudo_check=False)
            self.assertEqual(clean, [])                                                       # negative control
            git(work, "remote", "add", "origin", "https://example.com/o/r.git")
            os.makedirs(os.path.join(proc, "42"))
            with open(os.path.join(proc, "42", "comm"), "w") as fh:
                fh.write("ssh-agent\n")
            runner_home = tempfile.mkdtemp()
            got = isolation.isolation_problems(home, work, runner_home=runner_home, env={"SSH_AUTH_SOCK": "/s"},
                                               proc=proc, sudo_check=False)
            shutil.rmtree(runner_home)
            self.assertEqual(got, ["the repository still has a remote (the agent could fetch the merged fix)",
                                   "an ssh-agent process is running", "SSH_AUTH_SOCK is set",
                                   f"the runner's home {runner_home} is readable"])
        finally:
            shutil.rmtree(home)
            shutil.rmtree(proc)

    def test_secret_shaped(self):
        env = {"PATH": "/bin", "HOME": "/h", "CLAUDE_CODE_OAUTH_TOKEN": "x", "GITHUB_TOKEN": "y",
               "NOTE": "ghp_" + "a" * 36, "SSH_AUTH_SOCK": "/s", "HONTO_MODEL_VAR": "CLAUDE_CODE_OAUTH_TOKEN"}
        self.assertEqual(isolation.secret_shaped(env, {"CLAUDE_CODE_OAUTH_TOKEN"}),
                         ["GITHUB_TOKEN", "NOTE", "SSH_AUTH_SOCK"])
        self.assertEqual(isolation.secret_shaped({"PATH": "/bin", "LANG": "C"}), [])          # negative control

    def test_envcheck_exit_codes(self):
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_OAUTH_TOKEN": "t"}, clear=True):
            self.assertEqual(quiet(cli.main, ["envcheck", "--allow", "CLAUDE_CODE_OAUTH_TOKEN",
                                              "--require", "CLAUDE_CODE_OAUTH_TOKEN"])[0], 0)
            os.environ["GITHUB_TOKEN"] = "x"
            self.assertEqual(quiet(cli.main, ["envcheck", "--allow", "CLAUDE_CODE_OAUTH_TOKEN"])[0], 1)
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(quiet(cli.main, ["envcheck", "--require", "CLAUDE_CODE_OAUTH_TOKEN"])[0], 1)

    def test_gate_and_status(self):
        d = tempfile.mkdtemp()
        try:
            self.assertEqual(quiet(cli.main, ["gate", "--dir", d, "--max-hits", "2"])[0], 1)   # setup's must exist
            with open(os.path.join(d, "setup.json"), "w") as fh:
                json.dump({"run": "setup", "usage_limit": False}, fh)
            self.assertEqual(quiet(cli.main, ["gate", "--dir", d, "--max-hits", "2"])[0], 0)
            for i in (1, 2):
                st = isolation.run_status({"is_error": True, "final_text": "Claude usage limit reached"}, "", 1,
                                          {"run": f"r{i}"})
                self.assertTrue(st["usage_limit"])
                with open(os.path.join(d, f"r{i}.json"), "w") as fh:
                    json.dump(st, fh)
            self.assertEqual(quiet(cli.main, ["gate", "--dir", d, "--max-hits", "2"])[0], 1)
            self.assertFalse(isolation.run_status({"is_error": False, "final_text": "done"}, "", 0, {})["usage_limit"])
            self.assertEqual(isolation.run_status({}, "", 124, {})["ended_by"], "wall_cap")
        finally:
            shutil.rmtree(d)


class OverlayTest(unittest.TestCase):
    def test_overlay_commit_and_collected_diff_apply_to_base(self):
        repo, s = build_repo()
        arm = tempfile.mkdtemp()
        try:
            os.makedirs(os.path.join(arm, "files"))
            with open(os.path.join(arm, "files", "CLAUDE.md"), "w") as fh:
                fh.write("Be brief.\n")
            with open(os.path.join(arm, "arm.json"), "w") as fh:
                json.dump({"id": "short", "files": ["CLAUDE.md"], "delete": ["README.md"]}, fh)
            isolation.pin(repo, s["fix_base"])
            start = specmod.apply_overlay(repo, arm)
            self.assertEqual(git(repo, "status", "--porcelain"), "")       # the agent sees a clean tree
            with open(os.path.join(repo, "calc.py"), "a") as fh:            # the agent's work, one part committed
                fh.write("\n\ndef neg(a):\n    return -a\n")
            commit(repo, "agent commit", {"CLAUDE.md": "edited by the agent\n"})
            with open(os.path.join(repo, "notes.txt"), "w") as fh:
                fh.write("new file\n")
            diff = specmod.collect_diff(repo, start, arm)
            self.assertIn(b"def neg", diff)
            self.assertIn(b"notes.txt", diff)
            self.assertNotIn(b"CLAUDE.md", diff)
            self.assertNotIn(b"README.md", diff)
            git(repo, "checkout", "-q", "-f", "--detach", s["fix_base"])
            git(repo, "clean", "-fdq")
            p = os.path.join(arm, "d.diff")
            with open(p, "wb") as fh:
                fh.write(diff)
            git(repo, "apply", "--check", p)
            with open(os.path.join(arm, "arm.json"), "w") as fh:
                json.dump({"id": "bad", "files": ["../escape"]}, fh)
            with self.assertRaises(ValueError):
                specmod.apply_overlay(repo, arm)
        finally:
            shutil.rmtree(repo)
            shutil.rmtree(arm)


def example_spec(tasks_sha, arms_dir="arms"):
    return {
        "schema_version": 1, "id": "claude-md-short", "version": 1, "created": "2026-12-07",
        "question": "Does a short CLAUDE.md do as well as the long one?",
        "hypothesis": "The short file loses no more than 10 points of hidden-test passes.",
        "competing_explanations": ["Too few tasks to tell."],
        "tasks": {"file": "tasks.json", "sha256": tasks_sha, "splits": ["dev"]},
        "repository": {"test_command": "python -m unittest {tests}", "setup_command": None,
                       "test_timeout_minutes": 10, "python_version": "3.12"},
        "agent": {"provider": "claude-code", "version": "2.1.0", "model": "a-model", "token_env":
                  "CLAUDE_CODE_OAUTH_TOKEN", "max_turns": 50, "timeout_minutes": 30},
        "arms": [{"id": "control", "label": "as on main"},
                 {"id": "short", "label": "short file", "files": {"CLAUDE.md": f"{arms_dir}/short/CLAUDE.md"}}],
        "repeats": 2,
        "budget": {"max_agent_runs": 8, "max_parallel": 2, "stop_after_usage_limits": 2},
        "decision_rule": {"baseline": "control", "metric": "hidden_pass", "test": "non_inferiority", "margin": 0.1,
                          "confidence": 0.9, "bootstrap": {"resamples": 2000, "seed": 1}},
    }


class SpecTest(unittest.TestCase):
    def setUp(self):
        self.repo, _ = build_repo()
        self.dir = tempfile.mkdtemp()
        tasks = selector.select(self.repo)
        for t in tasks["tasks"]:
            t["calibrated"] = True
        self.tasks_path = os.path.join(self.dir, "tasks.json")
        with open(self.tasks_path, "w") as fh:
            json.dump(tasks, fh)
        os.makedirs(os.path.join(self.dir, "arms", "short"))
        with open(os.path.join(self.dir, "arms", "short", "CLAUDE.md"), "w") as fh:
            fh.write("short\n")
        self.spec = example_spec(specmod.file_sha256(self.tasks_path))

    def tearDown(self):
        shutil.rmtree(self.repo)
        shutil.rmtree(self.dir)

    def problems(self, **changes):
        s = copy.deepcopy(self.spec)
        for path, v in changes.items():
            node = s
            keys = path.split("__")
            for k in keys[:-1]:
                node = node[int(k)] if isinstance(node, list) else node[k]
            node[keys[-1]] = v
        return specmod.validate(s, self.dir)

    def test_valid_and_matrix(self):
        self.assertEqual(specmod.validate(self.spec, self.dir), [])
        m = specmod.matrix(self.spec, self.dir)["include"]
        self.assertEqual(len(m), 2 * 2 * 2)
        self.assertEqual(m[0], {"run": "pr2-control-r1", "task": "pr2", "arm": "control", "rep": 1})

    def test_each_rule(self):
        cases = {
            "tasks__sha256": ("0" * 64, "tasks changed after registration"),
            "agent__version": ("latest", "pin the agent CLI"),
            "agent__token_env": ("GITHUB_TOKEN", "agent.token_env"),
            "arms__1__flags": (["--add-dir", "/"], "--add-dir is set by the harness"),
            "arms__1__files": ({"../x": "arms/short/CLAUDE.md"}, "inside the repository"),
            "arms__1__id": ("control", "distinct"),
            "budget__max_agent_runs": (7, "exceed budget.max_agent_runs"),
            "decision_rule__baseline": ("nope", "decision_rule.baseline"),
            "decision_rule__test": ("bigger", "superiority or non_inferiority"),
            "repeats": (0, "repeats"),
        }
        for path, (value, needle) in cases.items():
            got = " | ".join(self.problems(**{path: value}))
            self.assertIn(needle, got, path)

    def test_uncalibrated_tasks_are_refused(self):
        data = specmod.load((self.tasks_path))
        data["tasks"][0]["calibrated"] = False
        with open(self.tasks_path, "w") as fh:
            json.dump(data, fh)
        self.spec["tasks"]["sha256"] = specmod.file_sha256(self.tasks_path)
        self.assertIn("not calibrated", " ".join(specmod.validate(self.spec, self.dir)))
        self.assertEqual(specmod.validate(self.spec, self.dir, require_calibrated=False), [])

    def test_agent_inputs_hold_no_answer(self):
        out = tempfile.mkdtemp()
        try:
            specmod.write_bundles(self.spec, self.dir, os.path.join(out, "b"))
            agent_dir = os.path.join(out, "b", "agent-inputs")
            blob = ""
            for root, _d, files in os.walk(agent_dir):
                for f in files:
                    blob += read(os.path.join(root, f))
            tasks = specmod.load((self.tasks_path))["tasks"]
            self.assertNotIn("test_calc.py", blob)
            self.assertNotIn("test_mul.py", blob)
            for t in tasks:
                own = specmod.load(os.path.join(agent_dir, "tasks", t["id"] + ".json"))
                self.assertEqual(own, {"id": t["id"], "base": t["base"], "ask": t["ask"]})
            self.assertEqual(sorted(os.listdir(os.path.join(agent_dir, "arms", "short", "files"))), ["CLAUDE.md"])
            grade = specmod.load((os.path.join(out, "b", "grade-inputs", "tasks.json")))
            self.assertEqual(len(grade["tasks"]), 2)
        finally:
            shutil.rmtree(out)

    def test_docs_example_spec_is_valid(self):
        with open(os.path.join(HERE, "docs", "experiments.md")) as fh:
            doc = fh.read()
        block = re.search(r"<!-- example-spec -->\s*```json\n(.*?)```", doc, re.S).group(1)
        s = json.loads(block)
        s["tasks"]["sha256"] = specmod.file_sha256(self.tasks_path)
        s["tasks"]["file"] = "tasks.json"
        for arm in s["arms"]:
            arm["files"] = {k: "arms/short/CLAUDE.md" for k in arm.get("files", {})}
        s["budget"]["max_agent_runs"] = max(s["budget"]["max_agent_runs"], 2 * len(s["arms"]) * s["repeats"])
        self.assertEqual(specmod.validate(s, self.dir), [])


class ReportTest(unittest.TestCase):
    RULE = {"baseline": "control", "metric": "hidden_pass", "test": "superiority", "margin": 0.0,
            "confidence": 0.9, "bootstrap": {"resamples": 2000, "seed": 1}}

    def recs(self, passes, errored=()):
        """passes: {arm: [pass per task]}, one repeat each."""
        out = {}
        for arm, ps in passes.items():
            for i, p in enumerate(ps):
                run = f"t{i}-{arm}-r1"
                out[run] = {"status": {"run": run, "task": f"t{i}", "arm": arm, "rep": 1,
                                       "is_error": run in errored, "ended_by": "result", "reported_cost_usd": 1.0},
                            "grade": {"run": run, "task": f"t{i}", "arm": arm, "rep": 1, "pass": bool(p)}}
        return out

    def spec(self, **rule):
        return {"arms": [{"id": "control", "label": "c"}, {"id": "x", "label": "x"}],
                "decision_rule": dict(self.RULE, **rule)}

    def verdict(self, passes, **rule):
        tasks = [{"id": f"t{i}", "kind": "fix" if i % 2 else "feature"} for i in range(len(passes["control"]))]
        return report.analyse(self.spec(**rule), tasks, self.recs(passes))["comparisons"][0]

    def test_verdicts(self):
        n = 12
        better = self.verdict({"control": [0] * n, "x": [1] * 10 + [0] * 2})
        self.assertEqual((better["verdict"], better["n_tasks"]), ("adopt", n))
        self.assertGreater(better["lo"], 0)
        self.assertEqual(self.verdict({"control": [1, 0] * 6, "x": [0, 1] * 6})["verdict"], "not shown")
        self.assertEqual(self.verdict({"control": [1] * n, "x": [0] * 10 + [1] * 2})["verdict"], "worse")
        same = self.verdict({"control": [1] * n, "x": [1] * n}, test="non_inferiority", margin=0.1)
        self.assertEqual(same["verdict"], "adopt")
        few = self.verdict({"control": [1, 0, 1], "x": [1, 1, 0]}, test="non_inferiority", margin=0.1)
        self.assertEqual(few["verdict"], "not shown")

    def test_within_kinds(self):
        c = self.verdict({"control": [0] * 12, "x": [0, 1] * 6}, within_kinds=True)
        self.assertEqual(c["verdict"], "not shown (fails within a kind)")
        self.assertEqual(c["by_kind"]["fix"]["verdict"], "adopt")

    def test_errored_runs_are_excluded_or_failed_as_registered(self):
        recs = self.recs({"control": [1, 1], "x": [1, 1]}, errored={"t0-x-r1"})
        self.assertEqual(report.per_task(recs, "exclude")["x"], {"t1": 1.0})
        self.assertEqual(report.per_task(recs, "fail")["x"], {"t0": 0.0, "t1": 1.0})

    def test_ci_is_deterministic(self):
        d = [1, 0, 0.5, 1, -1, 0]
        self.assertEqual(report.bootstrap_ci(d, 0.9, 3000, 5), report.bootstrap_ci(d, 0.9, 3000, 5))

    def test_render_and_cli(self):
        d = tempfile.mkdtemp()
        try:
            recs = self.recs({"control": [0, 1], "x": [1, 1]})
            for run, r in recs.items():
                os.makedirs(os.path.join(d, "runs", "run-" + run))
                os.makedirs(os.path.join(d, "runs", "grade-" + run))
                dump(os.path.join(d, "runs", "run-" + run, "status.json"), r["status"])
                dump(os.path.join(d, "runs", "grade-" + run, "grade.json"), r["grade"])
            tasks = {"tasks": [{"id": f"t{i}", "kind": "fix", "split": "dev"} for i in range(2)]}
            dump(os.path.join(d, "tasks.json"), tasks)
            spec = dict(self.spec(), id="x", version=1, question="q?",
                        tasks={"file": "tasks.json", "sha256": specmod.file_sha256(os.path.join(d, "tasks.json"))})
            dump(os.path.join(d, "spec.json"), spec)
            rc, _ = quiet(cli.main, ["report", "--spec", os.path.join(d, "spec.json"), "--runs",
                                     os.path.join(d, "runs"), "--out", os.path.join(d, "r.md"),
                                     "--provenance", "harness=abc"])
            md = read(os.path.join(d, "r.md"))
            self.assertEqual(rc, 0)
            self.assertIn("| `x` | 2 | +50 pts |", md)
            self.assertIn("- harness: `abc`", md)
            self.assertIn("| t0 | fix | 0.00 | 1.00 |", md)
            edited = dict(recs["t1-x-r1"]["grade"], arm_edited_hidden_tests=["a"], arm_edited_test_config=["tox.ini"])
            recs2 = dict(recs, **{"t1-x-r1": dict(recs["t1-x-r1"], grade=edited)})
            self.assertEqual(report.analyse(spec, tasks["tasks"], recs2)["arms"]["x"]["edited_tests_or_config"], 1)
            hidden_only = dict(recs["t1-x-r1"]["grade"], arm_edited_hidden_tests=["a"])     # overwritten: not counted
            recs3 = dict(recs, **{"t1-x-r1": dict(recs["t1-x-r1"], grade=hidden_only)})
            self.assertEqual(report.analyse(spec, tasks["tasks"], recs3)["arms"]["x"]["edited_tests_or_config"], 0)
        finally:
            shutil.rmtree(d)


class ProviderAndJudgeTest(unittest.TestCase):
    def test_claude_code_argv_blocks_web_tools(self):
        argv = providers.ClaudeCode.argv("do it", "m", 40, ["--effort", "high"])
        self.assertEqual(argv[:4], ["claude", "-p", "do it", "--model"])
        i = argv.index("--disallowedTools")
        self.assertEqual(argv[i + 1:i + 3], ["WebFetch", "WebSearch"])
        self.assertEqual(argv[-2:], ["--effort", "high"])
        self.assertEqual(providers.flag_problems(providers.ClaudeCode, ["--effort", "high"]), [])
        self.assertEqual(providers.flag_problems(providers.ClaudeCode, ["--allowedTools=WebFetch"]),
                         ["flag --allowedTools is set by the harness"])

    def test_wrappers_pass_only_the_providers_token_variables(self):
        allowed = set()
        for name in ("as_agent.sh", "with_token.sh"):
            text = read(os.path.join(HERE, "honto", "experiments", name))
            allowed.add(frozenset(re.search(r"\n\s+(CLAUDE_CODE_OAUTH_TOKEN\|[A-Z_|]+)\)", text).group(1).split("|")))
        self.assertEqual(allowed, {frozenset(providers.ClaudeCode.token_envs)})

    def test_metrics(self):
        lines = [json.dumps({"type": "assistant", "message": {"id": "a", "usage": {"input_tokens": 10,
                 "cache_read_input_tokens": 90, "output_tokens": 5}, "content": [{"type": "tool_use"}]}}),
                 "not json",
                 json.dumps({"type": "result", "is_error": False, "num_turns": 3, "total_cost_usd": 0.5,
                             "result": "done", "usage": {"input_tokens": 12, "output_tokens": 7}})]
        m = metrics.summarize(lines)
        self.assertEqual((m["calls"], m["tool_calls"], m["first_ctx"], m["num_turns"], m["is_error"]),
                         (1, 1, 100, 3, False))
        self.assertEqual(m["usage"]["output_tokens"], 7)

    def test_judge_blinding_round_trip(self):
        d = tempfile.mkdtemp()
        try:
            for arm in ("control", "short"):
                p = os.path.join(d, "runs", f"run-pr2-{arm}-r1")
                os.makedirs(p)
                dump(os.path.join(p, "status.json"), {"run": f"pr2-{arm}-r1", "task": "pr2", "arm": arm, "rep": 1})
                dump(os.path.join(p, "arm.diff"), f"diff for {arm}\n", raw=True)
            dump(os.path.join(d, "task.json"), {"id": "pr2", "ask": "fix sub", "base": "abc"})
            quiet(cli.main, ["judge-prep", "--runs", os.path.join(d, "runs"), "--task", "pr2", "--task-file",
                             os.path.join(d, "task.json"), "--out", os.path.join(d, "j")])
            inp = os.path.join(d, "j", "input")
            self.assertEqual(sorted(os.listdir(os.path.join(inp, "diffs"))), ["d1.diff", "d2.diff"])
            self.assertEqual(specmod.load((os.path.join(inp, "task.json"))), {"id": "pr2", "ask": "fix sub"})
            mapping = specmod.load((os.path.join(d, "j", "blind-map.json")))
            short = [k for k, v in mapping.items() if v["arm"] == "short"][0]
            dump(os.path.join(d, "v.json"), {short: {"score": 3}, "d1" if short == "d2" else "d2": 1})
            rc, out = quiet(cli.main, ["judge-unblind", "--map", os.path.join(d, "j", "blind-map.json"),
                                       "--verdicts", os.path.join(d, "v.json")])
            rows = {r["arm"]: r["score"] for r in json.loads(out)}
            self.assertEqual(rows, {"short": 3, "control": 1})
        finally:
            shutil.rmtree(d)


class CliEndToEndTest(unittest.TestCase):
    """select -> calibrate --write -> check, through the CLI, on the fixture repository."""

    def test_pipeline(self):
        repo, _ = build_repo()
        d = tempfile.mkdtemp()
        try:
            tp = os.path.join(d, "tasks.json")
            self.assertEqual(quiet(cli.main, ["select", "--repo", repo, "--out", tp])[0], 0)
            rc, out = quiet(cli.main, ["calibrate", "--repo", repo, "--tasks", tp, "--test-command", TEST_COMMAND,
                                       "--write"])
            self.assertEqual(json.loads(out)["calibrated"], 2)
            os.makedirs(os.path.join(d, "arms", "short"))
            dump(os.path.join(d, "arms", "short", "CLAUDE.md"), "short\n", raw=True)
            dump(os.path.join(d, "spec.json"), example_spec(specmod.file_sha256(tp)))
            gh_out = os.path.join(d, "gh_output")
            rc, out = quiet(cli.main, ["check", "--spec", os.path.join(d, "spec.json"), "--github-output", gh_out])
            self.assertEqual((rc, json.loads(out)["agent_runs"]), (0, 8))
            outputs = dict(line.split("=", 1) for line in read(gh_out).splitlines())
            self.assertEqual(len(json.loads(outputs["matrix"])["include"]), 8)
            self.assertEqual((outputs["max_parallel"], outputs["agent_job_timeout"]), ("2", "70"))
        finally:
            shutil.rmtree(repo)
            shutil.rmtree(d)


if __name__ == "__main__":
    unittest.main()
