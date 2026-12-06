"""GitHub adapter (canned gh JSON) + safeguard health and unfinished work."""
import unittest

from honto import diagnostics as dx
from honto.adapters import github
from tests.helpers import NEVER, NOW, SINCE, FakeGH, assert_mutation_kills, gh_responses


def fetch(healthy):
    return github.fetch("acme/widget", SINCE, now=NOW, client=FakeGH(gh_responses(healthy)))


class SafeguardTest(unittest.TestCase):
    def check_positive(self):
        d = fetch(healthy=False)
        titles = [f.title for f in dx.safeguards([d], NOW).findings]
        self.assertIn("acme/widget: `audit` has failed every run for 45 days", titles)
        self.assertIn("acme/widget: `templates / mailer` may pass while skipping its work", titles)
        self.assertIn("acme/widget: required check `revert-guard` is red on main", titles)
        self.assertEqual(len(titles), 3)

    def test_positive(self):
        self.check_positive()

    def test_adapter_reads_everything_without_errors(self):
        d = fetch(healthy=False)
        self.assertEqual(d.errors, [])
        self.assertEqual(d.failing_jobs["audit"], ["revert-audit"])
        mailer = [j for j in d.jobs if j.name == "mailer"][0]
        self.assertEqual((mailer.skip_samples, mailer.skip_hits), (3, 3))
        self.assertTrue(d.required_known)
        self.assertNotIn("old", {r.workflow for r in d.runs})      # disabled workflows are not read

    def test_negative_control(self):
        d = fetch(healthy=True)
        self.assertEqual(dx.safeguards([d], NOW).findings, [])

    def test_script_source_is_not_a_skip_signal(self):
        log = '2026-11-30T10:00:00Z \x1b[36;1mecho "::warning::key not configured"\x1b[0m\n'
        self.assertEqual(github._skip_lines(log), [])
        self.assertEqual(len(github._skip_lines("2026-11-30T10:00:00Z ##[warning]key not configured\n")), 1)

    def test_red_streaks(self):
        from honto.records import WorkflowRun
        from datetime import timedelta
        mk = lambda d, c: WorkflowRun("r", "w", d, "main", "push", c, NOW - timedelta(days=d))
        runs = [mk(30, "success"), mk(20, "failure"), mk(10, "failure"), mk(5, "success"), mk(2, "failure")]
        s = dx.red_streaks(runs)
        self.assertEqual([(n, rec is None) for _, _, n, rec in s], [(2, False), (1, True)])

    def test_mutation_red_not_recognized(self):
        assert_mutation_kills(self, self.check_positive, ("honto.diagnostics.RED", ("nope",)))

    def test_mutation_skip_detector_broken(self):
        assert_mutation_kills(self, self.check_positive, ("honto.adapters.github.SKIP_LOG", NEVER))


class UnfinishedTest(unittest.TestCase):
    def check_positive(self):
        d = fetch(healthy=False)
        fs = dx.unfinished([d], NOW, SINCE).findings
        self.assertEqual([f.title for f in fs], [
            "acme/widget: 3 open PRs older than 14 days hold 6,050 changed lines",
            "acme/widget: 5 PRs closed without merging in the window (6,600 lines)"])
        self.assertEqual(fs[0].severity, "low")      # a backlog is the maintainers' own list: low unless it blocks a fix

    def test_positive(self):
        self.check_positive()

    def test_negative_control(self):
        d = fetch(healthy=True)
        self.assertEqual(dx.unfinished([d], NOW, SINCE).findings, [])

    def test_mutation_pr_dates_misread(self):
        assert_mutation_kills(self, self.check_positive, ("honto.adapters.github.iso", lambda s: NOW if s else None))


class DefaultBranchOnlyTest(unittest.TestCase):
    """Only default-branch runs decide "failed every run": seen on anomalyco/opencode, where 8 of 9 such findings
    were contributors' red pull requests, a fork PR whose head branch was also called `dev`, or a stale branch."""

    def data(self):
        from datetime import timedelta
        from honto.records import GitHubData, WorkflowRun
        d = GitHubData(repo="acme/widget", default_branch="main")
        mk = lambda wf, day, c, branch="main", event="push": WorkflowRun("acme/widget", wf, day, branch, event, c,
                                                                       NOW - timedelta(days=day))
        d.runs += [mk("nightly", day, "failure", event="schedule") for day in range(1, 40)]          # real
        d.runs += [mk("nightly", 45, "success", event="schedule")]
        d.runs += [mk("test", day, "failure", "feature-x", "pull_request") for day in range(1, 40)]  # contributors
        d.runs += [mk("test", day, "success") for day in range(2, 40, 5)]                            # main is fine
        d.runs += [mk("webpack", day, "failure", "main", "pull_request") for day in (20, 30)]       # fork PR "main"
        d.runs += [mk("generate", day, "failure", "v1") for day in range(1, 30)]                    # other branch
        d.runs += [mk("generate", day, "success") for day in range(30, 60)]
        d.runs += [mk("queue", day, "failure", "gh-readonly-queue/main/pr-1", "merge_group") for day in range(1, 30)]
        d.runs += [mk("publish", day, "failure") for day in range(40, 50)]                         # deleted on main
        d.runs += [mk("publish", 55, "success")]
        return d

    def check(self):
        from datetime import timedelta
        sec = dx.safeguards([self.data()], NOW)
        titles = sorted(f.title for f in sec.findings)
        self.assertEqual(titles, ["acme/widget: `nightly` has failed every run for 45 days",
                                  "acme/widget: `queue` has failed every run for at least 29 days"])
        self.assertIn("Not judged, no main runs in the window (pull-request, comment or other-branch runs only): "
                      "webpack.", sec.body)
        self.assertIn("Stopped running on main while red (deleted or replaced?), not judged: publish (last run "
                      f"{(NOW - timedelta(days=40)):%Y-%m-%d}, 10 red in a row).", sec.body)

    def test_only_default_branch_runs_are_judged(self):
        self.check()

    def test_mutation_every_run_judged(self):
        assert_mutation_kills(self, self.check, ("honto.diagnostics.judged", lambda r, b: True))


class SkipNoiseTest(unittest.TestCase):
    """Log lines from cline/cline and anomalyco/opencode that are not skipped work."""

    def hits(self, *lines):
        return github._skip_lines("".join(f"2026-11-26T08:52:02.9340094Z {l}\n" for l in lines))

    def test_masked_secret_one(self):
        # A secret whose value is "1" is masked everywhere: "(10 tests)" and the script-source colour code.
        self.assertEqual(self.hits("\x1b[32m✓\x1b[39m src/tools/create.test.ts \x1b[2m(\x1b[22m\x1b[2m***0 tests\x1b[22m"), [])
        self.assertEqual(self.hits('\x1b[36;***m  echo "APPLE_API_KEY_CONTENT secret is not configured"\x1b[0m'), [])

    def test_cargo_binaries_without_tests(self):
        self.assertEqual(self.hits("running 214 tests", "test result: ok. 214 passed", "running 0 tests"), [])
        self.assertEqual(len(self.hits("running 0 tests", "test result: ok. 0 passed")), 1)   # nothing ran at all

    def test_tool_chatter(self):
        self.assertEqual(self.hits("  Skipping validation of types"), [])

    def test_real_skip_still_found(self):
        self.assertEqual(len(self.hits("##[warning]mailer-template-read-key not configured, template audit skipped")), 1)
        self.assertEqual(len(self.hits("Ran 0 tests in 0.000s")), 1)


class NoGitHubTest(unittest.TestCase):
    def test_sections_say_skipped(self):
        self.assertIsNotNone(dx.safeguards([], NOW).skipped)
        self.assertIsNotNone(dx.unfinished([], NOW, SINCE).skipped)


if __name__ == "__main__":
    unittest.main()
