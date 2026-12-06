"""audit v1: the changes made after the first external evaluation (docs/EVALUATION.md), each with a positive
case, a negative control, and a mutation that the positive case must notice.

Log lines quoted here are the ones that produced eval-1's false positives (dev set: n8n, pydantic-ai, django,
gemini-cli, okhttp, prometheus)."""
import json
import unittest
from datetime import timedelta
from unittest import mock

from honto import audit, diagnostics as dx
from honto.adapters import github
from honto.records import CheckStatus, GitHubData, InstructionFile, Job, PullRequest, WorkflowRun
from tests.helpers import NEVER, NOW, SINCE, FakeGH, assert_mutation_kills, gh_responses


def run(wf, day, c, event="push", branch="main", attempt=1, hour=12, wid=None, path=""):
    return WorkflowRun("acme/widget", wf, int(day * 100 + hour), branch, event, c,
                       NOW - timedelta(days=day, hours=hour), attempt=attempt, workflow_id=wid, path=path)


def data(runs=(), **kw):
    d = GitHubData(repo="acme/widget", default_branch="main")
    d.runs = list(runs)
    for k, v in kw.items():
        setattr(d, k, v)
    return d


def findings(d):
    return dx.safeguards([d], NOW).findings


def titles(d):
    return [f.title for f in findings(d)]


# ---- 1. the skip check ------------------------------------------------------------------------------------------

def hits(*lines):
    return github._skip_lines("".join(f"2026-11-26T08:52:02.9340094Z {l}\n" for l in lines))


class SkipNoiseFromEval1Test(unittest.TestCase):
    """The 18 eval-1 false positives were these lines; none may count as skipped work."""

    NOISE = [
        "QA_METRICS_WEBHOOK_URL not set, skipping.",                                         # n8n ×7
        "[info] [otlp] GH_AW_OTLP_ENDPOINTS not set, skipping setup span",                   # pydantic-ai ×3
        "\x1b[22m\x1b[39mSkipping test: Could not access system clipboard (wl-copy or xclip required)",   # gemini-cli
        "list_display_links check is skipped if get_list_display() is ... ok",               # django ×4
        "Ensure no cells are given the selected class when the field is empty. ... skipped 'No browsers specified.'",
        "[ 0 tests skipped ]",                                                               # okhttp
        "Autofind download URL not configured, skipping.",                                   # prometheus Copilot
    ]

    def check_noise(self):
        for line in self.NOISE:
            self.assertEqual(hits(line), [], line)

    def test_eval1_noise_is_not_a_skip(self):
        self.check_noise()

    def test_mutation_noise_list_removed(self):
        assert_mutation_kills(self, self.check_noise, ("honto.adapters.github.SKIP_NOISE", NEVER))

    def test_real_skip_still_found(self):   # negative control for over-filtering
        self.assertEqual(len(hits("##[warning]mailer-template-read-key not configured, template audit skipped")), 1)
        self.assertEqual(len(hits("Ran 0 tests in 0.000s")), 1)

    def check_step_attribution(self):
        aux = hits("##[group]Run ./scripts/upload-results.sh", "##[endgroup]", "API_KEY not configured, skipping")
        work = hits("##[group]Run ./scripts/audit.sh", "##[endgroup]", "API_KEY not configured, skipping")
        self.assertEqual((len(aux), len(work)), (0, 1))

    def test_a_skip_inside_a_reporting_step_is_not_the_job_skipping(self):
        self.check_step_attribution()

    def test_mutation_step_attribution_off(self):
        assert_mutation_kills(self, self.check_step_attribution, ("honto.adapters.github.AUX_STEP", NEVER))

    def test_a_suite_that_ran_tests_is_proof_of_work(self):
        self.assertEqual(hits("Ran 1520 tests in 312.4s", "selenium tests skipped: no browser"), [])
        self.assertEqual(len(hits("selenium tests skipped: no browser")), 1)    # control: nothing ran


class SkipFindingTest(unittest.TestCase):
    def job(self, steps, hits=0, samples=0):
        return Job("acme/widget", "wf", 1, "job", "success", steps=steps, skip_samples=samples, skip_hits=hits,
                   skip_lines=["key not configured, audit skipped"] if hits else [])

    def test_low_suspected_and_not_a_top_finding(self):
        d = data([run("wf", 1, "success")], jobs=[self.job([("Set up job", "success"), ("audit", "success")], 3, 3)])
        sec = dx.safeguards([d], NOW)
        [f] = sec.findings
        self.assertEqual((f.severity, f.confidence, f.top), ("low", dx.SUSPECTED, False))
        self.assertEqual(dx.top_findings([sec]), [])

    def test_uses_action_is_work_not_setup(self):   # prometheus govulncheck in eval-1
        for step in ("Run golang/govulncheck-action@v1", "Run github/codeql-action/analyze@v3"):
            self.assertIsNone(dx.SETUP_STEP.match(step), step)
        for step in ("Run actions/checkout@v4", "Run actions/setup-go@v5", "Run Swatinem/rust-cache@v2",
                     "Run astral-sh/setup-uv@v6", "Run actions/upload-artifact@v4"):
            self.assertIsNotNone(dx.SETUP_STEP.match(step), step)
        d = data([run("wf", 1, "success")], jobs=[self.job([("Run actions/checkout@v4", "success"),
                                                            ("Run golang/govulncheck-action@v1", "success")])])
        self.assertEqual(findings(d), [])

    def test_skipped_gate_steps_are_by_design(self):   # n8n "Fail if tests failed"
        gate = data([run("wf", 1, "success")], jobs=[self.job([("Set up job", "success"),
                                                               ("Fail if tests failed", "skipped")])])
        self.assertEqual(findings(gate), [])
        work = data([run("wf", 1, "success")], jobs=[self.job([("Set up job", "success"), ("Run tests", "skipped")])])
        self.assertEqual([f.severity for f in findings(work)], ["low"])


# ---- 2. flaky default-branch CI ------------------------------------------------------------------------------

class FlakyTest(unittest.TestCase):
    def alternating(self, wf="CI", red_every=2, days=30, extra=(), **kw):
        """One run a day over the last 30 days; every `red_every`-th day red."""
        return [run(wf, d, "failure" if d % red_every == 0 else "success", **kw) for d in range(days)] + list(extra)

    def check_medium(self):
        rs = [run("CI", d, "failure" if d % 3 == 0 else "success") for d in range(30)]   # 10 of 30 red, 10 days
        f = [f for f in findings(data(rs)) if "flaky" in f.title]
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0].severity, "medium")
        self.assertIn("red on 10 of 30 main runs in the last 30 days (33%), on 10 different days", f[0].evidence[0])

    def test_red_a_third_of_the_time_is_medium(self):
        self.check_medium()

    def test_red_half_the_time_on_two_weeks_is_high(self):
        [f] = findings(data(self.alternating()))
        self.assertEqual((f.severity, f.title), ("high", "acme/widget: `CI` is flaky on main: red on 15 of 30 runs in 30 days"))
        self.assertIn("flaky", f.search_terms)

    def test_greens_that_needed_a_rerun(self):
        rs = [run("CI", d, "success", attempt=2 if d % 4 == 0 else 1) for d in range(1, 30)]   # 7 of 29 re-run
        [f] = findings(data(rs))
        self.assertEqual(f.severity, "medium")
        self.assertIn("7 of 29 green runs passed only on a re-run", f.evidence)

    def test_settled_workflow_is_one_level_lower(self):
        rs = [run("CI", d, "success" if d % 3 == 0 else "failure") for d in range(1, 30)]   # 20 of 29 red: high
        rs += [run("CI", 0, "success", hour=h) for h in (1, 2, 3)]                              # then 3 greens
        [f] = findings(data(rs))
        self.assertEqual(f.severity, "medium")
        self.assertIn("the newest 3 runs are green", f.evidence)

    def test_negative_controls(self):
        rare = [run("CI", d, "failure" if d % 10 == 0 else "success") for d in range(1, 31)]          # 10 %
        burst = [run("CI", d, "failure" if d <= 3 else "success", hour=h) for d in range(1, 31) for h in (1, 9)]
        prs = [run("CI", d, "failure", event="pull_request", branch="feature") for d in range(1, 31)] + \
              [run("CI", d, "success") for d in range(1, 31)]
        old = [run("CI", d, "failure" if d % 2 else "success") for d in range(40, 80)]                 # > 30 days ago
        dep = self.alternating("Dependabot Updates", event="dynamic", path="dynamic/dependabot/dependabot-updates")
        for name, rs in [("rare", rare), ("burst on 3 days", burst), ("PR runs", prs), ("old", old), ("dependabot", dep)]:
            self.assertEqual([f.title for f in findings(data(rs)) if "flaky" in f.title], [], name)

    def test_all_red_is_a_streak_not_flakiness(self):
        rs = [run("CI", d, "failure") for d in range(1, 31)]
        self.assertEqual([f.title for f in findings(data(rs))],
                         ["acme/widget: `CI` has failed every run for at least 30 days"])

    def test_mutation_threshold_unreachable(self):
        assert_mutation_kills(self, self.check_medium, ("honto.diagnostics.FLAKY_SHARE", 1.1))


class ChainedFromPRsTest(unittest.TestCase):
    def test_workflow_run_chained_from_prs_is_not_judged(self):   # gemini-cli `Testing: E2E (Chained)`, eval-1
        rs = []
        for day in range(1, 25):
            for k in range(6):            # six PR-triggered chain runs on the same main commit each day
                r = run("E2E (Chained)", day, "failure" if k % 2 else "success", "workflow_run", hour=k)
                r.sha = f"sha{day}"
                rs.append(r)
        d = data(rs)
        self.assertEqual(findings(d), [])
        self.assertIn("not judged: E2E (Chained).", "\n".join(dx.safeguards([d], NOW).body))
        for r in rs:                      # control: one chained run per commit is a push chain, judged
            r.sha = f"sha{r.run_id}"
        self.assertEqual(len([f for f in findings(data(rs)) if "flaky" in f.title]), 1)


# ---- 3. red streaks graded by duration ----------------------------------------------------------------------

class GradedStreakTest(unittest.TestCase):
    def streak(self, days, wf="nightly", recovered_days_ago=None, **kw):
        start = (recovered_days_ago or 0) + days
        rs = [run(wf, start + 5, "success", "schedule", **kw)]
        rs += [run(wf, d, "failure", "schedule", **kw) for d in range((recovered_days_ago or 0) + 1, start + 1)]
        if recovered_days_ago:
            rs += [run(wf, d, "success", "schedule", **kw) for d in range(0, recovered_days_ago + 1)]
        return rs

    def sev(self, rs):
        return [(f.severity, f.title.split(": ", 1)[1]) for f in findings(data(rs))]

    def check_grades(self):
        # streak(n): n red runs, one a day, after a green 5 days before the first red, so the streak is n + 5 days.
        self.assertEqual(self.sev(self.streak(20)), [("high", "`nightly` has failed every run for 25 days")])
        self.assertEqual(self.sev(self.streak(6)), [("medium", "`nightly` has failed every run for 11 days")])

    def test_one_week_red_is_medium_two_weeks_high(self):
        self.check_grades()

    def test_under_a_week_is_nothing(self):
        rs = [run("nightly", 10, "success", "schedule")] + [run("nightly", d, "failure", "schedule") for d in (1, 2)]
        rs += [run("nightly", d, "success", "schedule") for d in range(3, 10)]
        self.assertEqual(findings(data(rs)), [])

    def test_repeated_week_long_streaks_are_medium(self):   # prometheus `Sync repo files`: 13 d + 13 d
        rs = [run("sync", 60, "success", "schedule")]
        rs += [run("sync", d, "failure", "schedule") for d in range(41, 52)]
        rs += [run("sync", d, "success", "schedule") for d in range(30, 41)]
        rs += [run("sync", d, "failure", "schedule") for d in range(11, 21)]
        rs += [run("sync", d, "success", "schedule") for d in range(0, 11)]
        [f] = findings(data(rs))
        self.assertEqual((f.severity, f.title), ("medium", "acme/widget: `sync` was red for a week or more 2 times in the window"))
        single = [r for r in rs if r.created > NOW - timedelta(days=35)]             # control: one streak only
        self.assertEqual([f for f in findings(data(single)) if "week or more" in f.title], [])

    def test_dependabot_is_low_unless_a_month(self):   # crush FP and okhttp TA in eval-1
        kw = {"event": "dynamic", "path": "dynamic/dependabot/dependabot-updates"}
        mk = lambda days: [run("Dependabot Updates", days + 3, "success", **kw)] + \
            [run("Dependabot Updates", d, "failure", **kw) for d in range(1, days + 1)]
        self.assertEqual([f.severity for f in findings(data(mk(20)))], ["low"])
        self.assertEqual([f.severity for f in findings(data(mk(40)))], ["high"])

    def test_mutation_week_threshold_back_to_a_cliff(self):
        assert_mutation_kills(self, self.check_grades, ("honto.diagnostics.WEEK_DAYS", 14))


# ---- 4. workflows GitHub refuses to start ------------------------------------------------------------------

class StartupFailureTest(unittest.TestCase):
    def responses(self, n=4, newest="startup_failure"):
        runs = [{"id": 900 + i, "workflow_id": 7, "name": ".github/workflows/labeler.yml", "event": "pull_request_target",
                 "head_branch": "feature", "conclusion": "startup_failure",
                 "created_at": (NOW - timedelta(days=i)).strftime("%Y-%m-%dT%H:%M:%SZ")} for i in range(n)]
        labeler = [{"id": 800, "workflow_id": 7, "event": "pull_request_target", "head_branch": "x",
                    "conclusion": newest, "created_at": NOW.strftime("%Y-%m-%dT%H:%M:%SZ")}]
        r = gh_responses(healthy=True)
        r = [x for x in r if "startup_failure" not in x[0] and "actions/workflows\\?" not in x[0]]
        return [(r"actions/runs\?status=startup_failure", {"workflow_runs": runs}),
                (r"actions/workflows\?per_page", {"workflows": [{"id": 7, "name": "Labeler", "state": "active",
                                                                 "path": ".github/workflows/labeler.yml"}]}),
                (r"workflows/7/runs\?per_page=100&page=1", {"workflow_runs": labeler}),
                (r"runs/800/jobs", {"jobs": []})] + r

    def fetch(self, **kw):
        return github.fetch("acme/widget", SINCE, now=NOW, client=FakeGH(self.responses(**kw)))

    def check_high(self):
        d = self.fetch()
        self.assertEqual(len(d.startup_failures), 4)
        fs = [f for f in findings(d) if "start" in f.title]
        self.assertEqual(len(fs), 1)
        f = fs[0]
        self.assertEqual((f.severity, f.title), ("high", "acme/widget: `Labeler` can't start: GitHub refused 4 runs in "
                                                         "the last 7 days"))
        self.assertIn("pull_request_target 4", f.evidence[0])
        self.assertEqual(f.search_terms, ["Labeler", "startup_failure"])   # "labeler" (the file) is the same word

    def test_a_workflow_that_cannot_start_is_high(self):
        self.check_high()

    def test_a_workflow_that_starts_again_is_low(self):
        [f] = [f for f in findings(self.fetch(newest="success")) if "refused" in f.title]
        self.assertEqual(f.severity, "low")

    def test_one_or_two_refusals_are_not_reported(self):
        self.assertEqual([f for f in findings(self.fetch(n=2)) if "refused" in f.title], [])

    def test_mutation_startup_runs_ignored(self):
        assert_mutation_kills(self, self.check_high, ("honto.diagnostics.STARTUP_MIN", 10 ** 6))

    def test_workflows_refused_on_the_same_event_are_one_finding(self):   # neovim, eval-1 dev run
        sf = [run(w, d, "startup_failure", "pull_request_target", "pr", wid=i) for i, w in enumerate(("labeler", "backport"))
              for d in range(4)]
        [f] = findings(data(startup_failures=sf, newest_run={0: "startup_failure", 1: "startup_failure"}))
        self.assertEqual(f.title, "acme/widget: 2 `pull_request_target` workflows can't start: GitHub refused 8 runs "
                                  "in the last 7 days")
        self.assertEqual(f.search_terms[:2], ["pull_request_target", "startup_failure"])
        one = [r for r in sf if r.workflow == "labeler"]                       # control: one workflow stays itself
        [g] = findings(data(startup_failures=one, newest_run={0: "startup_failure"}))
        self.assertIn("`labeler` can't start", g.title)

    def test_merged_with_a_streak_on_the_same_workflow(self):   # codex postmerge-ci: red AND refused
        rs = [run("post", 40, "success")] + [run("post", d, "startup_failure") for d in range(1, 30)]
        sf = [run("post", d, "startup_failure") for d in range(0, 5)]
        [f] = findings(data(rs, startup_failures=sf, newest_run={None: "startup_failure"}))
        self.assertIn("can't start", f.title)          # the more telling of the two: it says why it is red
        self.assertTrue(any(e.startswith("also: `post` has failed every run") for e in f.evidence))


# ---- 5. busy workflows: read the default branch's own runs -------------------------------------------------

class BranchRunsTest(unittest.TestCase):
    def responses(self, main_in_first_page=5):
        page = [{"id": 1000 + i, "head_branch": "main" if i < main_in_first_page else f"pr-{i}",
                 "event": "push" if i < main_in_first_page else "pull_request", "conclusion": "success",
                 "created_at": (NOW - timedelta(hours=i)).strftime("%Y-%m-%dT%H:%M:%SZ")} for i in range(100)]
        mains = [{"id": 2000 + i, "head_branch": "main", "event": "push",
                  "conclusion": "failure" if i % 2 else "success",
                  "created_at": (NOW - timedelta(days=i * 0.5)).strftime("%Y-%m-%dT%H:%M:%SZ")} for i in range(58)]
        r = [x for x in gh_responses(healthy=True) if "actions/workflows\\?" not in x[0]]
        return [(r"actions/workflows\?per_page", {"workflows": [{"id": 5, "name": "CI", "state": "active",
                                                                 "path": ".github/workflows/ci.yml"}]}),
                (r"workflows/5/runs\?per_page=100&page=1&branch=main", {"workflow_runs": mains}),
                (r"workflows/5/runs\?per_page=100&page=1&created", {"workflow_runs": page}),
                (r"runs/\d+/jobs", {"jobs": []})] + r

    def test_pr_heavy_workflow_is_judged_on_its_default_branch_runs(self):   # astral-sh/uv `CI` in eval-1
        gh = FakeGH(self.responses())
        d = github.fetch("acme/widget", SINCE, now=NOW, client=gh)
        self.assertTrue(any("page=1&branch=main" in k for k in gh.seen))
        self.assertTrue(d.window30_complete["CI"])
        [f] = [f for f in findings(d) if "flaky" in f.title]
        self.assertIn("red on 29 of", f.evidence[0])

    def test_no_extra_call_when_no_default_branch_run(self):   # a PR-only workflow: not judged, not paged
        gh = FakeGH(self.responses(main_in_first_page=0))
        github.fetch("acme/widget", SINCE, now=NOW, client=gh)
        self.assertFalse(any("page=1&branch=main" in k for k in gh.seen))


# ---- 6. stale PRs: low unless they hold a fix for something red; all of them read ------------------------------

class StalePRTest(unittest.TestCase):
    def pr(self, n, title, age=40):
        return PullRequest("acme/widget", n, title, "OPEN", NOW - timedelta(days=age), None, 100, 50)

    def red_nightly(self):
        return [run("nightly-e2e", 30, "success", "schedule")] + [run("nightly-e2e", d, "failure", "schedule")
                                                                 for d in range(1, 20)]

    def check_blocking(self):
        d = data(self.red_nightly(), prs=[self.pr(i, "feat: something") for i in range(1, 12)] +
                 [self.pr(99, "Fix nightly-e2e: pin the browser image")])
        [f] = dx.unfinished([d], NOW, SINCE).findings
        self.assertEqual(f.severity, "low")                       # a title match no longer raises severity
        self.assertNotIn("may fix", f.title)                      # nor claims a fix (3 of 4 wrong in the eval-2 re-score)
        self.assertTrue(any(e.startswith("possibly related, unverified (title match only): #99") for e in f.evidence))

    def test_a_stale_pr_naming_a_red_workflow_is_listed_as_unverified(self):
        self.check_blocking()

    def test_a_plain_backlog_is_low(self):   # 12 of 12 in eval-1 were true but not news
        d = data(self.red_nightly(), prs=[self.pr(i, "feat: something") for i in range(1, 40)])
        [f] = dx.unfinished([d], NOW, SINCE).findings
        self.assertEqual(f.severity, "low")

    def test_mutation_title_match_off(self):
        assert_mutation_kills(self, self.check_blocking, ("honto.diagnostics._names", lambda *a: False))

    def test_open_prs_are_paginated_and_a_cap_is_stated(self):
        gh = FakeGH(gh_responses())
        github.fetch("acme/widget", SINCE, now=NOW, client=gh)
        self.assertTrue(any(f"--state open --limit {github.OPEN_PR_CAP}" in k for k in gh.seen))
        with mock.patch.object(github, "OPEN_PR_CAP", 2):
            d = github.fetch("acme/widget", SINCE, now=NOW, client=FakeGH(gh_responses()))
        self.assertEqual(d.open_pr_cap, 2)
        sec = dx.unfinished([d], NOW, SINCE)
        self.assertIn("Capped at the newest 2 open PRs", "\n".join(sec.body))
        self.assertIn("(a lower bound: PR list capped)", sec.findings[0].title)


# ---- 7. already tracked? ---------------------------------------------------------------------------------------

def item(n, title, body="", state="open", login="alice", typ="User", days_ago=5, reason=None, pr=False, merged=False):
    it = {"number": n, "title": title, "body": body, "state": state, "state_reason": reason,
          "user": {"login": login, "type": typ},
          "created_at": (NOW - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ"),
          "closed_at": None if state == "open" else (NOW - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")}
    if pr:
        it["pull_request"] = {"merged_at": "2026-11-30T00:00:00Z" if merged else None}
    return it


class Search(FakeGH):
    pause = 0


class TrackingTest(unittest.TestCase):
    def find(self, items, terms=("Memory Tests: Nightly", "memory-nightly")):
        gh = Search([(r"search/issues", {"items": items})])
        return github.find_tracking(gh, "acme/widget", list(terms), NOW - timedelta(days=60)), gh

    def check_found(self):
        hit, gh = self.find([item(30084, "CI: memory-nightly failing", "five memory tests over baseline")])
        self.assertEqual(hit["number"], 30084)
        self.assertEqual(len(gh.seen), 2)            # the first term found nothing in the title; the second did
        self.assertIn("search/issues?q=repo%3Aacme/widget%20%22Memory%20Tests%3A%20Nightly%22", gh.seen[0])

    def test_an_issue_naming_the_workflow_is_found(self):
        self.check_found()

    def test_noise_is_not_a_tracker(self):   # okhttp dev run: Renovate's dashboard and dependency PRs
        noise = [item(7122, "Dependency Dashboard", "memory-nightly.yml failed to update", login="renovate[bot]", typ="Bot"),
                 item(9900, "Update dependency foo to v2", "memory-nightly"),
                 item(1, "memory-nightly: add a test", "adds a new memory test"),                # no failure words
                 item(2, "memory-nightly is failing", state="closed", days_ago=400),          # old and closed
                 item(3, "Refactor", "x" * 2000 + " memory-nightly " + "y" * 2000 + " failed"),   # failure word far away
                 item(4, "feat: add a command", "touches memory-nightly; fixes a failing count", pr=True, merged=True)]
        hit, _ = self.find(noise)
        self.assertIsNone(hit)

    def test_mutation_any_hit_counts(self):
        def check():
            self.assertIsNone(self.find([item(7122, "Dependency Dashboard", "memory-nightly failed",
                                              login="renovate[bot]", typ="Bot")])[0])
        check()
        assert_mutation_kills(self, check, ("honto.adapters.github._reports", lambda it, t: True))

    def test_closed_tracker_while_still_failing_is_said(self):   # gemini-cli #28417 in eval-1
        hit, _ = self.find([item(28417, "Nightly performance tests abort: memory-nightly failing", state="closed",
                                 reason="not_planned")])
        f = dx.Finding("safeguards", "acme/widget: `Memory Tests: Nightly` has failed every run for 216 days", "high",
                       dx.CONFIRMED, "", [], "", search_terms=["memory-nightly"], search_since=NOW)
        dx.mark_tracked(f, hit)
        self.assertEqual(f.title, "acme/widget: `Memory Tests: Nightly` has failed every run for 216 days "
                                  "(already tracked: #28417, closed as not planned, still failing)")

    def test_open_tracker_and_none(self):
        f = dx.Finding("safeguards", "t", "high", dx.CONFIRMED, "", [], "", search_terms=["x"], search_since=NOW)
        dx.mark_tracked(f, {"number": 5, "title": "x broken", "state": "open", "pr": False, "created": NOW})
        self.assertEqual(f.title, "t (already tracked: #5)")
        g = dx.Finding("safeguards", "t", "high", dx.CONFIRMED, "", [], "", search_terms=["x"], search_since=NOW)
        dx.mark_tracked(g, None)
        self.assertEqual(g.title, "t")
        self.assertTrue(g.evidence[0].startswith("no matching issue found: no open issue or PR"))
        self.assertIn("may still be tracked", g.evidence[0])
        h = dx.Finding("safeguards", "t", "high", dx.CONFIRMED, "", [], "", search_terms=["x"], search_since=NOW)
        dx.mark_tracked(h, {"error": "HTTP 403: rate limited"})
        self.assertTrue(h.evidence[0].startswith("tracking unknown"))

    def test_untracked_high_findings_come_first(self):
        mk = lambda t, tr: dx.Finding("safeguards", t, "high", dx.CONFIRMED, "", [], "", weight=1.0, tracked=tr)
        sec = dx.Section("safeguards", "s", findings=[mk("known", {"state": "open"}), mk("news", None)])
        self.assertEqual([f.title for f in dx.top_findings([sec])], ["news", "known"])

    def test_audit_searches_high_findings_only(self):
        gh = Search([(r"search/issues", {"items": [item(4, "nightly is failing again")]})])
        hi = dx.Finding("safeguards", "acme/widget: `nightly` has failed every run for 20 days", "high", dx.CONFIRMED,
                        "", [], "", repo="acme/widget", search_terms=["nightly"])
        med = dx.Finding("safeguards", "acme/widget: `x` is flaky", "medium", dx.CONFIRMED, "", [], "",
                         repo="acme/widget", search_terms=["x"])
        audit.track([dx.Section("safeguards", "s", findings=[hi, med])], {"acme/widget": gh}, SINCE)
        self.assertEqual(hi.title, "acme/widget: `nightly` has failed every run for 20 days (already tracked: #4)")
        self.assertIsNone(med.tracked)
        self.assertEqual(len(gh.seen), 1)

    def test_search_endpoint_is_disclosed(self):
        self.assertTrue(any("search/issues" in e for e in github.ENDPOINTS))


# ---- 8. the error line, the required-check fold, the shared-instructions advice --------------------------------

class SmallerFixesTest(unittest.TestCase):
    def test_error_line(self):
        log = ("2026-11-30T10:00:00Z Run google-github-actions/auth@v2\n"
               "2026-11-30T10:00:01Z ##[error]google-github-actions/auth failed with: invalid_target: pool deleted\n"
               "2026-11-30T10:00:02Z ##[error]Process completed with exit code 1.\n")
        self.assertEqual(github.error_line(log), "google-github-actions/auth failed with: invalid_target: pool deleted")
        generic = ("2026-11-30T10:00:00Z TypeError: canUseRipgrep is not a function\n"
                   "2026-11-30T10:00:02Z ##[error]Process completed with exit code 1.\n")
        self.assertEqual(github.error_line(generic), "TypeError: canUseRipgrep is not a function")
        self.assertIsNone(github.error_line("2026-11-30T10:00:00Z all good\n"))

    def test_a_required_check_inside_a_reported_workflow_is_one_finding(self):   # okhttp `build`, eval-1
        rs = [run("build", d, "failure" if d % 3 else "success") for d in range(1, 31)]
        d = data(rs, failing_jobs={"build": ["android (29, x86, default)"]},
                 checks=[CheckStatus("acme/widget", "android (29, x86, default)", True, "failure", "abc")])
        [f] = findings(d)
        self.assertEqual(f.severity, "high")
        self.assertIn("is a required check", f.evidence[-1])
        lone = data([run("build", 1, "success")],
                    checks=[CheckStatus("acme/widget", "android (29, x86, default)", True, "failure", "abc")])
        self.assertEqual([f.title for f in findings(lone)],
                         ["acme/widget: required check `android (29, x86, default)` is red on main"])

    def test_claude_md_that_only_imports_agents_md_keeps_the_import(self):   # n8n in eval-1
        agents = InstructionFile("acme/widget", "/r/AGENTS.md", 25_000, agent="AGENTS.md readers (Codex, …)")
        shim = InstructionFile("acme/widget", "/r/CLAUDE.md", 11, imports=[agents])
        [f] = dx.context([], [shim]).findings
        self.assertIn("only imports AGENTS.md", f.intervention)
        self.assertNotIn("replace `@AGENTS.md`", f.intervention)
        big = InstructionFile("acme/widget", "/r/CLAUDE.md", 5_000, imports=[agents])   # control: a real file
        self.assertIn("replace `@AGENTS.md`", dx.context([], [big]).findings[0].intervention)


if __name__ == "__main__":
    unittest.main()


class TransientRetryTest(unittest.TestCase):
    """eval-2 re-score: one 502 silently dropped a real finding. Transient errors are retried; others are not."""

    def fake(self, outcomes):
        calls = []
        def run(cmd, **kw):
            calls.append(cmd)
            code, err = outcomes[min(len(calls), len(outcomes)) - 1]
            return type("R", (), {"returncode": code, "stdout": "{}" if code == 0 else "", "stderr": err})()
        return run, calls

    def test_a_502_is_retried_and_succeeds(self):
        from unittest import mock
        from honto.adapters import github as g
        run, calls = self.fake([(1, "HTTP 502: Bad Gateway"), (0, "")])
        with mock.patch.object(g.subprocess, "run", run), mock.patch.object(g.time, "sleep", lambda s: None):
            self.assertEqual(g.Client().run(["api", "x"]), "{}")
        self.assertEqual(len(calls), 2)

    def test_a_404_is_not_retried(self):
        from unittest import mock
        from honto.adapters import github as g
        run, calls = self.fake([(1, "HTTP 404: Not Found"), (0, "")])
        with mock.patch.object(g.subprocess, "run", run), mock.patch.object(g.time, "sleep", lambda s: None):
            with self.assertRaises(RuntimeError):
                g.Client().run(["api", "x"])
        self.assertEqual(len(calls), 1)

    def test_retries_are_bounded(self):
        from unittest import mock
        from honto.adapters import github as g
        run, calls = self.fake([(1, "HTTP 503")] * 5)
        with mock.patch.object(g.subprocess, "run", run), mock.patch.object(g.time, "sleep", lambda s: None):
            with self.assertRaises(RuntimeError):
                g.Client().run(["api", "x"])
        self.assertEqual(len(calls), 3)
