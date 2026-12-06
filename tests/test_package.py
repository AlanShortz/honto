"""The external package: access disclosure, confidence on every finding, generalized context bloat, cost, packaging."""
import io
import os
import re
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr
from datetime import datetime, timedelta, timezone
from unittest import mock

from honto import audit, diagnostics as dx
from honto.adapters import claude_code as cc, git_repo, github
from honto.report import render
from tests.helpers import CLAUDE_ROOT, NEVER, NOW, SINCE, FakeGH, assert_mutation_kills, gh_responses, make_repo

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO_SINCE = __import__("time").time() - 90 * 86400


def boom(*a, **kw):
    raise AssertionError("read something during --dry-run-access")


class DryRunAccessTest(unittest.TestCase):
    def test_lists_sources_and_reads_nothing(self):
        out = os.path.join(tempfile.mkdtemp(prefix="honto-test-"), "r.md")
        err = io.StringIO()
        with mock.patch("subprocess.run", boom), mock.patch.object(git_repo, "identity", boom), \
                mock.patch.object(cc, "load", boom), mock.patch.object(github, "available", boom), \
                mock.patch.object(github, "rate_limit", boom), redirect_stderr(err):
            rc = audit.main(["audit", "--dry-run-access", "--repo", "/some/clone", "--out", out])
        self.assertEqual(rc, 0)
        self.assertFalse(os.path.exists(out))
        plan = err.getvalue()
        for needle in ["/some/clone", "git log, diff, blame", "/*/*.jsonl", "AGENTS.md", "GEMINI.md", ".cursor/rules",
                       "GET /repos/{owner}/{repo}/actions/jobs/{id}/logs", "Sent anywhere: nothing",
                       "no LLM call", "Excerpts are on by default", "--no-excerpts"]:
            self.assertIn(needle, plan)
        shutil.rmtree(os.path.dirname(out))

    def test_plan_reflects_opt_outs(self):
        err = io.StringIO()
        with mock.patch("subprocess.run", boom), redirect_stderr(err):
            audit.main(["audit", "--dry-run-access", "--no-github", "--no-sessions", "--no-excerpts"])
        plan = err.getvalue()
        self.assertIn("skipped (--no-github): no network calls at all", plan)
        self.assertIn("Claude Code session logs: skipped (--no-sessions)", plan)
        self.assertIn("Excerpts: off", plan)
        self.assertNotIn("GET /repos", plan)


class ConfidenceTest(unittest.TestCase):
    """Every finding says confirmed/suspected/unknown; every consequential one says how to re-check it."""

    @classmethod
    def setUpClass(cls):
        cls.repo = make_repo([("feat: add calc (#2)", {"app.py": "a = 1\nb = 2\n"}, 10),
                              ("fix: b was wrong (#3)", {"app.py": "a = 1\nb = 3\n"}, 9)])
        cls.prose = make_repo([("Add calc", {"app.py": "a = 1\n"}, 10)])

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.repo)
        shutil.rmtree(cls.prose)

    def sections(self):
        s, stops = cc.parse_session(os.path.join(CLAUDE_ROOT, "-work-repo-a", "s-a.jsonl"), now=NOW)
        s.repo = "a"
        for x in stops:
            x.repo = "a"
        d = github.fetch("acme/widget", SINCE, now=NOW, client=FakeGH(gh_responses()))
        hs = [git_repo.history(self.repo, REPO_SINCE, "local/fix"), git_repo.history(self.prose, REPO_SINCE, "local/prose")]
        return [dx.continuity(stops, NOW - timedelta(days=30), NOW), dx.supervision(stops, NOW - timedelta(days=30), NOW),
                dx.context([s], []), dx.safeguards([d], NOW), dx.regressions(hs), dx.unfinished([d], NOW, SINCE)]

    def test_every_finding_has_a_confidence_and_a_verification(self):
        fs = [f for sec in self.sections() for f in sec.findings]
        self.assertEqual({f.diagnostic for f in fs},
                         {"continuity", "supervision", "context", "safeguards", "regressions", "unfinished"})
        for f in fs:
            self.assertIn(f.confidence, (dx.CONFIRMED, dx.SUSPECTED, dx.UNKNOWN), f.title)
            self.assertTrue(f.basis and f.intervention, f.title)
            if f.severity in ("high", "medium"):
                self.assertTrue(f.verify, f"no way to verify: {f.title}")
        by = {f.title: f.confidence for f in fs}
        self.assertEqual(by["acme/widget: `audit` has failed every run for 45 days"], dx.CONFIRMED)
        self.assertEqual(by["acme/widget: `templates / mailer` may pass while skipping its work"], dx.SUSPECTED)
        self.assertEqual(by['local/prose: regression signal unavailable (no commit is titled "fix…")'], dx.UNKNOWN)
        szz = [f for f in fs if f.diagnostic == "regressions" and f.confidence != dx.UNKNOWN]
        self.assertEqual([f.confidence for f in szz], [dx.SUSPECTED])
        self.assertIn("upper-bound heuristic", szz[0].basis)
        self.assertIn("gh run list -R acme/widget -w \"audit\" -b main", "\n".join(f.verify for f in fs))

    def test_a_failed_pr_read_is_unknown_not_zero(self):
        resp = [(r"pr list -R acme/widget --state closed", RuntimeError("HTTP 502: 502 Bad Gateway"))] + gh_responses()
        gh = FakeGH(resp)
        d = github.fetch("acme/widget", SINCE, now=NOW, client=gh)
        self.assertEqual(sum("--state closed" in k for k in gh.seen), 2)          # retried once
        fs = [f for f in dx.unfinished([d], NOW, SINCE).findings if f.confidence == dx.UNKNOWN]
        self.assertEqual([f.title for f in fs],
                         ["acme/widget: closed PRs could not be read, so their count below is not zero but unknown"])

    def test_unavailable_github_is_unknown_not_silent(self):
        sec = dx.safeguards([], NOW, gh_missing="gh not authenticated (gh auth login)")
        self.assertEqual([(f.confidence, f.severity) for f in sec.findings], [(dx.UNKNOWN, "low")])
        self.assertIsNone(sec.skipped)

    def test_report_shows_confidence_verification_and_cost(self):
        meta = {"date": "2026-12-01", "repos": ["acme/widget"], "days": 90, "since": SINCE, "seconds": 12.0,
                "timings": {"git": 2.0, "github": 9.5}, "excerpts": True, "api_calls": {"acme/widget": 41},
                "rate_before": {"core": {"remaining": 4990, "limit": 5000}, "graphql": {"remaining": 5000, "limit": 5000}},
                "rate_after": {"core": {"remaining": 4950, "limit": 5000}, "graphql": {"remaining": 4998, "limit": 5000}}}
        md = render(meta, self.sections(), [])
        self.assertIn("**[high, confirmed] acme/widget: `audit` has failed every run for 45 days**", md)
        self.assertIn("  - How to verify it yourself: `gh run list", md)
        self.assertIn("  - Recommended intervention: Triage it this week", md)
        self.assertIn("GitHub API calls: 41 (acme/widget 41)", md)
        self.assertIn("core 40 of 5,000 per hour", md)
        self.assertIn("graphql 2 of 5,000", md)
        self.assertIn("LLM calls: none", md)
        self.assertIn("Excerpts are on by default", md)


class InstructionDiscoveryTest(unittest.TestCase):
    """Every agent's instruction files, not only a README imported by CLAUDE.md."""

    @classmethod
    def setUpClass(cls):
        cls.repo = make_repo([("docs (#1)", {
            "CLAUDE.md": "Rules.\nSee @docs/handbook.md\n",
            "docs/handbook.md": "h" * 60_000,
            "AGENTS.md": "Be brief.\n",
            "GEMINI.md": "Gemini rules\n",
            ".github/copilot-instructions.md": "Copilot rules\n",
            ".cursor/rules/always.mdc": "---\nalwaysApply: true\n---\nAlways.\n",
            ".cursor/rules/sometimes.mdc": "---\nalwaysApply: false\nglobs: *.ts\n---\nTS only.\n",
            "pkg/AGENTS.md": "Package rules\n",
        }, 5)])
        cls.fat = make_repo([("docs (#1)", {"AGENTS.md": "rule\n" * 12_000}, 5)])

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.repo)
        shutil.rmtree(cls.fat)

    def files(self):
        return {f.path.split("/", 1)[1]: f for f in git_repo.instruction_files(self.repo, "local/r")}

    def check_discovery(self):
        fs = self.files()
        self.assertEqual(sorted(fs), [".cursor/rules/always.mdc", ".cursor/rules/sometimes.mdc",
                                      ".github/copilot-instructions.md", "AGENTS.md", "CLAUDE.md", "GEMINI.md",
                                      "pkg/AGENTS.md"])
        self.assertEqual({k for k, f in fs.items() if not f.startup}, {".cursor/rules/sometimes.mdc", "pkg/AGENTS.md"})
        self.assertEqual(fs["GEMINI.md"].agent, "Gemini CLI")
        self.assertEqual(fs[".github/copilot-instructions.md"].agent, "GitHub Copilot")
        self.assertEqual(fs["CLAUDE.md"].import_bytes, 60_000)

    def test_discovery(self):
        self.check_discovery()

    def test_mutation_always_apply_ignored(self):
        assert_mutation_kills(self, self.check_discovery, ("honto.adapters.git_repo.ALWAYS_APPLY", NEVER))

    def test_mutation_root_files_not_scanned(self):
        assert_mutation_kills(self, self.check_discovery, ("honto.adapters.git_repo.ROOT_INSTRUCTIONS", []))

    def test_static_finding_recommends_a_trial_not_a_borrowed_number(self):
        sec = dx.context([], list(self.files().values()))
        self.assertEqual([f.title for f in sec.findings], ["local/r: CLAUDE.md @imports 60,000 bytes into every session"])
        f = sec.findings[0]
        self.assertEqual(f.confidence, dx.SUSPECTED)
        self.assertIn("replace `@handbook.md` with a one-line pointer", f.intervention)
        self.assertIn("controlled trial on your own tasks", f.intervention)
        self.assertNotIn("57%", f.intervention)   # no private-experiment figure in the public tool
        self.assertIn("/pkg/AGENTS.md | 14 | AGENTS.md readers (Codex, …) | in that directory |", "\n".join(sec.body))

    def test_a_large_file_without_imports_is_flagged_too(self):
        sec = dx.context([], git_repo.instruction_files(self.fat, "local/fat"))
        self.assertEqual([f.title for f in sec.findings],
                         ["local/fat: AGENTS.md readers (Codex, …) loads 60,000 bytes of instructions at every session start"])
        self.assertIn("Cut AGENTS.md to the rules every task needs", sec.findings[0].intervention)

    def test_measured_sessions_relate_startup_to_the_work(self):
        s, _ = cc.parse_session(os.path.join(CLAUDE_ROOT, "-work-repo-a", "s-a.jsonl"), now=NOW)
        s.repo = "local/r"
        sec = dx.context([s], list(self.files().values()))
        self.assertEqual(len(sec.findings), 1)
        f = sec.findings[0]
        self.assertEqual((f.confidence, f.severity), (dx.CONFIRMED, "high"))
        self.assertIn("a median session then adds 11,000 tokens of work, so the startup load is 94% of its peak",
                      "\n".join(f.evidence))
        self.assertIn("grep -m1 -o '\"usage\":{[^}]*'", f.verify)

    def test_small_files_are_not_flagged(self):
        small = make_repo([("docs (#1)", {"GEMINI.md": "short\n", ".github/copilot-instructions.md": "short\n"}, 5)])
        try:
            self.assertEqual(dx.context([], git_repo.instruction_files(small, "local/s")).findings, [])
        finally:
            shutil.rmtree(small)


class PackagingTest(unittest.TestCase):
    def test_console_script_and_no_llm_module(self):
        try:
            import tomllib
        except ImportError:
            self.skipTest("tomllib needs Python 3.11+")
        with open(os.path.join(HERE, "pyproject.toml"), "rb") as f:
            p = tomllib.load(f)
        self.assertEqual(p["project"]["scripts"], {"honto": "honto.audit:main"})
        self.assertEqual(p["project"]["dependencies"], [])
        self.assertEqual(p["project"]["license"], "Apache-2.0")
        self.assertEqual(p["project"]["version"], "0.1.0")

    def test_gh_login_check_never_reads_the_token(self):
        seen = []

        def fake_run(cmd, **kw):
            seen.append(kw)
            return mock.Mock(returncode=0)
        with mock.patch.object(github.shutil, "which", return_value="/usr/bin/gh"), \
                mock.patch.object(github.subprocess, "run", fake_run):
            self.assertEqual(github.available(), (True, ""))
        self.assertEqual(seen[0].get("stdout"), github.subprocess.DEVNULL)
        self.assertNotIn("capture_output", seen[0])

    def test_audit_imports_no_network_client(self):
        for name in os.listdir(os.path.join(HERE, "honto")) + ["adapters/" + n for n in os.listdir(os.path.join(HERE, "honto", "adapters"))]:
            if not name.endswith(".py"):
                continue
            with open(os.path.join(HERE, "honto", name)) as f:
                src = f.read()
            self.assertIsNone(re.search(r"^\s*(import|from)\s+(urllib\.request|urllib3|http|socket|ssl|requests)\b", src, re.M), name)


if __name__ == "__main__":
    unittest.main()
