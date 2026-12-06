"""Shared fixtures: paths, a tiny git repo built in a temp dir, a fake `gh`, and the mutation-check helper."""
import json
import os
import re
import subprocess
import tempfile
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from unittest import mock

from honto.adapters import github

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURES = os.path.join(HERE, "fixtures")
CLAUDE_ROOT = os.path.join(FIXTURES, "claude_projects")
NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)
SINCE = NOW - timedelta(days=90)


def assert_mutation_kills(testcase, check, *patches):
    """Run `check` with the detection broken by `patches` ((target, new) pairs); it must fail."""
    with ExitStack() as stack:
        for target, new in patches:
            stack.enter_context(mock.patch(target, new))
        with testcase.assertRaises(AssertionError, msg=f"mutation {patches} survived: the test can't see it"):
            check()


NEVER = re.compile(r"(?!x)x")    # a regex that matches nothing


# ---- a tiny git repo ------------------------------------------------------------------------------

def make_repo(commits):
    """commits: [(subject, {path: content}, days_ago)]. Returns the repo path (caller removes it)."""
    path = tempfile.mkdtemp(prefix="honto-test-repo-")
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@example.com", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
    run = lambda *a, **kw: subprocess.run(["git", "-C", path, "-c", "core.hooksPath=/dev/null", *a],
                                          check=True, capture_output=True, env=kw.get("env", env))
    run("init", "-q", "-b", "main")
    for subject, files, days_ago in commits:
        for f, content in files.items():
            os.makedirs(os.path.dirname(os.path.join(path, f)) or path, exist_ok=True)
            with open(os.path.join(path, f), "w") as fh:
                fh.write(content)
        run("add", "-A")
        when = (datetime.now(timezone.utc) - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%S+0000")
        run("commit", "-q", "-m", subject, env=dict(env, GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when))
    return path


# ---- a fake gh ------------------------------------------------------------------------------------

class FakeGH(github.Client):
    """Canned `gh` responses: a list of (regex over the joined argv, response). Exceptions are raised."""

    def __init__(self, responses):
        super().__init__()
        self.responses = responses
        self.seen = []

    def run(self, args):
        self.calls += 1
        key = " ".join(args)
        self.seen.append(key)
        for pat, resp in self.responses:
            if re.search(pat, key):
                if isinstance(resp, Exception):
                    raise resp
                return resp if isinstance(resp, str) else json.dumps(resp)
        raise RuntimeError(f"HTTP 404: no canned response for {key}")


def _run(i, conclusion, day):
    return {"id": i, "head_branch": "main", "event": "push", "conclusion": conclusion,
            "created_at": (NOW - timedelta(days=day)).strftime("%Y-%m-%dT%H:%M:%SZ")}


def gh_responses(healthy=False):
    """Repo acme/widget. Unhealthy: `audit` red for 40 days, `templates/mailer` passes while 'not configured',
    required check `revert-guard` red on main, 3 old open PRs with 6k lines and 5 closed unmerged. Healthy: none."""
    with open(os.path.join(FIXTURES, "gh_pr_lists.json")) as f:
        prs = json.load(f)
    audit_runs = ([_run(100 + d, "success" if healthy else "failure", d) for d in range(1, 41)] +
                  [_run(200, "success", 45)])
    ci_runs = [_run(300 + d, "success", d) for d in range(1, 30)]
    tpl_runs = [_run(400 + d, "success", d) for d in range(1, 30)]
    tpl_log = ("2026-11-30T10:00:00.0000000Z ##[group]Run echo \"::warning::key not configured\"\n"
               "2026-11-30T10:00:00.0000000Z \x1b[36;1mecho \"::warning::key not configured\"\x1b[0m\n" +
               ("2026-11-30T10:00:01.0000000Z Rendered 14 templates, all match\n" if healthy else
                "2026-11-30T10:00:01.0000000Z ##[warning]mailer-template-read-key not configured, template audit skipped\n"))
    step = lambda n, c="success": {"name": n, "conclusion": c}
    open_prs = prs["open_healthy"] if healthy else prs["open_stale"]
    closed = prs["closed_none"] if healthy else prs["closed_five"]
    for p in open_prs + closed:   # ages are stored relative to NOW in the fixture
        p["createdAt"] = (NOW - timedelta(days=p.pop("age_days"))).strftime("%Y-%m-%dT%H:%M:%SZ")
        if p.get("closed_days_ago") is not None:
            p["closedAt"] = (NOW - timedelta(days=p.pop("closed_days_ago"))).strftime("%Y-%m-%dT%H:%M:%SZ")
    return [
        (r"api -X GET repos/acme/widget$", {"default_branch": "main"}),
        (r"pr list -R acme/widget --state open", open_prs),
        (r"pr list -R acme/widget --state closed", closed),
        (r"actions/workflows\?per_page", {"workflows": [{"id": 1, "name": "audit", "state": "active"},
                                                        {"id": 2, "name": "ci", "state": "active"},
                                                        {"id": 3, "name": "templates", "state": "active"},
                                                        {"id": 4, "name": "old", "state": "disabled_manually"}]}),
        (r"workflows/1/runs\?per_page=\d+&status=success", {"workflow_runs": [_run(200, "success", 45)]}),
        (r"workflows/1/runs\?per_page=100&page=1", {"workflow_runs": audit_runs}),
        (r"workflows/2/runs\?per_page=100&page=1", {"workflow_runs": ci_runs}),
        (r"workflows/3/runs\?per_page=100&page=1", {"workflow_runs": tpl_runs}),
        (r"runs/200/jobs", {"jobs": [{"id": 8, "name": "revert-audit", "conclusion": "success", "steps": []}]}),
        (r"actions/jobs/8/logs", "2026-10-17T10:00:00Z audit ok\n"),
        (r"runs/1\d\d/jobs", {"jobs": [{"id": 9, "name": "revert-audit", "conclusion": "success" if healthy else "failure",
                                        "steps": [step("Set up job"), step("audit")]}]}),
        (r"runs/3\d\d/jobs", {"jobs": [{"id": 11, "name": "test", "conclusion": "success",
                                        "steps": [step("Set up job"), step("Run actions/checkout@v4"), step("test")]}]}),
        (r"runs/4\d\d/jobs", {"jobs": [{"id": 21, "name": "mailer", "conclusion": "success",
                                        "steps": [step("Set up job"), step("audit templates")]}]}),
        (r"actions/jobs/11/logs", "2026-11-30T10:00:00Z Tests: 12 passed, 12 total\n2026-11-30T10:00:00Z 0 skipped\n"),
        (r"actions/jobs/9/logs", "2026-11-30T10:00:00Z audit ok\n"),
        (r"actions/jobs/21/logs", tpl_log),
        (r"actions/runs\?status=startup_failure", {"workflow_runs": []}),
        (r"rules/branches/main", [{"type": "required_status_checks", "parameters": {
            "required_status_checks": [{"context": "test"}, {"context": "revert-guard"}, {"context": "e2e"}]}}]),
        (r"branches/main/protection", RuntimeError("HTTP 404: Branch not protected")),
        (r"commits/main$", {"sha": "abcdef1234567890"}),
        (r"commits/abcdef1234567890/check-runs", {"check_runs": [
            {"name": "test", "conclusion": "success", "started_at": "2026-11-30T10:00:00Z"},
            {"name": "revert-guard", "conclusion": "success" if healthy else "failure", "started_at": "2026-11-30T10:00:00Z"},
            {"name": "lint", "conclusion": "success", "started_at": "2026-11-30T10:00:00Z"}]}),
    ]
