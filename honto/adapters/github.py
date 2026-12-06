"""GitHub adapter through the `gh` CLI: PRs, Actions runs, jobs, sampled job logs, required checks.

Only GET requests. Nothing local is uploaded: the requests carry the repo name and query parameters only.
Volume per repo is bounded: 1 call for workflows, 1 per active workflow for runs (newest 100), up to BRANCH_PAGES more
for a busy workflow whose newest 100 runs don't reach back 30 days on the default branch, 1 per workflow for the jobs of
its newest green run, 1-2 per red workflow plus one log for its error line (at most ERROR_LOG_CAP), at most LOG_CAP job
logs, 1 for runs GitHub refused to start, 2 for required checks, 2 `gh pr list` for PRs, and at most
TRACK_SEARCHES issue searches per high finding (made from honto.audit, after the diagnostics).
"""
import json
import re
import shutil
import subprocess
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from honto.records import CheckStatus, GitHubData, Job, PullRequest, WorkflowRun, judged

PR_CAP = 300            # closed-unmerged PRs in the window; the report says when it was hit
OPEN_PR_CAP = 2000      # open PRs, read through `gh pr list` pagination; the report says when it was hit
LOG_CAP = 40            # logs read from newest green runs, per repo
LOGS_PER_WORKFLOW = 6   # so one workflow with many jobs can't use the whole budget
CONFIRM_CAP = 12        # extra logs to confirm a skip signal on older green runs, per repo
LOG_DAYS = 25           # job logs expire (90 days by default, less on some repos); sample within this
MAX_PAGES = 10          # pages of 100 runs per workflow, fetched only while a red streak is still unbounded
BRANCH_PAGES = 2        # extra pages of default-branch runs when PR runs crowd them out of the newest 100
FLAKY_DAYS = 30         # the window the flakiness finding judges
ERROR_LOG_CAP = 10      # failing-job logs read to name the error, per repo
STARTUP_DAYS = 7        # look-back for runs GitHub refused to start
TRACK_SEARCHES = 3      # issue/PR searches per high finding
TRACK_CAP = 10          # high findings searched per repo
SEARCH_PAUSE = 2.1      # seconds between searches: GitHub allows 30 a minute
RED = ("failure", "timed_out", "startup_failure")
# A check deciding it has nothing to check. Deliberately narrow: generic "skipping X" lines are mostly tool chatter.
SKIP_LOG = re.compile(
    r"(?:^|[\s\]:])(?:the )?[\w-]*(?:key|secret|token|credentials?|password|dsn)\s+(?:is\s+)?(?:not configured|not set|empty|missing)\b|"
    r"\b(?:not configured|not set|is empty)\b[^\n/]{0,40}?\b(?:skip|skipping|skipped|nothing to)\b|"
    r"no tests? (?:found|ran|to run)|(?<![\d*])\b0 tests\b|ran 0 tests|nothing to (?:check|test|audit|verify)\b|"
    r"skipping (?:the )?(?:check|audit|tests?|validation|verification|scan)\b|"
    r"\b(?:check|audit|tests?|validation|scan) (?:was |is |are )?skipped", re.I)
# GitHub masks every secret value in logs, so a secret whose value is "1" turns "[36;1m" into "[36;***m" and
# "10 tests" into "***0 tests". "Skipping validation of types" is electron-builder chatter.
SKIP_NOISE = re.compile(r"\[36;(?:1|\*\*\*)m|Skipping validation of types|\.(?:spec|test)\.[cm]?[jt]sx?:\d+|##\[group\]Run |##\[debug\]|skip-checks|--skip|skipLibCheck|SKIP_|skip_|"
                        r"\b0 skipped|skipped: 0|tests? skipped: 0|"
                        # Eval-1 (2026-12-06), 18 of 22 false positives: telemetry, metrics and notification steps that
                        # have nothing to send ("QA_METRICS_WEBHOOK_URL not set, skipping.", "GH_AW_OTLP_ENDPOINTS not
                        # set, skipping setup span"), per-test skips inside a suite that ran ("Skipping test: …",
                        # unittest's "… skipped 'reason'" and "… ok"), and test-runner summaries ("[ 0 tests skipped ]").
                        r"metric|telemetry|otlp|\bspan\b|webhook|slack|notif|upload|analytics|download url|codecov|"
                        r"skipping test\b|skipped '|\.\.\. (?:ok|skipped)\b|\b0 (?:tests? )?(?:skipped|aborted|failed)\b", re.I)
# Steps whose own work is reporting, not checking: a skip inside them says nothing about the check.
AUX_STEP = re.compile(r"upload|report|metric|telemetry|otlp|notif|slack|webhook|comment|summary|artifact|cache|"
                      r"coverage|codecov|analytics|cleanup", re.I)
STEP_HEADER = re.compile(r"##\[group\]Run (.*)")


# Everything the audit asks GitHub for, printed before it starts (honto audit --dry-run-access).
ENDPOINTS = [
    "GET /repos/{owner}/{repo}  (default branch)",
    "GET /repos/{owner}/{repo}/actions/workflows, /actions/workflows/{id}/runs  (run history in the window; for busy "
    "workflows also the default-branch runs of the last 30 days)",
    "GET /repos/{owner}/{repo}/actions/runs?status=startup_failure  (runs GitHub refused to start, last 7 days)",
    "GET /repos/{owner}/{repo}/actions/runs/{id}/jobs  (job names and step results)",
    f"GET /repos/{{owner}}/{{repo}}/actions/jobs/{{id}}/logs  (at most {LOG_CAP + CONFIRM_CAP} sampled job logs per repo, "
    "scanned locally for 'skipped' lines; plus one log per red workflow, at most 10, for its first error line)",
    "GET /repos/{owner}/{repo}/rules/branches/{branch}, /branches/{branch}/protection/required_status_checks  "
    "(required checks; protection needs admin and is skipped without it)",
    "GET /repos/{owner}/{repo}/commits/{branch}, /commits/{sha}/check-runs  (checks on the newest default-branch commit)",
    "GraphQL via `gh pr list`: open PRs, and PRs closed unmerged in the window (number, title, dates, size, author)",
    "GET /search/issues?q=repo:{owner}/{repo} \"…\"  (for each high finding, at most 3 searches of the repo's own issues "
    "and PRs by workflow, file or job name, to say whether it is already tracked)",
    "GET /rate_limit  (before and after, to report the budget used; free)",
]


def rate_limit():
    """Remaining GitHub API budget: {"core": {...}, "graphql": {...}}, or None. /rate_limit itself is free."""
    try:
        r = subprocess.run(["gh", "api", "-X", "GET", "rate_limit"], capture_output=True, text=True, timeout=30)
        res = json.loads(r.stdout or "null")["resources"]
        return {k: {"remaining": res[k]["remaining"], "limit": res[k]["limit"]} for k in ("core", "graphql")}
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return None


def available():
    if not shutil.which("gh"):
        return False, "gh CLI not installed"
    for attempt in range(3):   # the keychain read can fail transiently when several gh processes run at once
        # Only the exit code is used. The token goes to /dev/null, so it never enters this process.
        r = subprocess.run(["gh", "auth", "token"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if r.returncode == 0:
            return True, ""
        time.sleep(1 + attempt)
    return False, "gh not authenticated (gh auth login)"


def iso(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


class Client:
    """Runs `gh` read-only. Tests replace `run` with canned responses keyed by the argument list."""

    def __init__(self):
        self.calls = 0

    TRANSIENT = ("HTTP 500", "HTTP 502", "HTTP 503", "HTTP 504", "timeout", "timed out", "connection reset",
                 "EOF", "TLS handshake")

    def run(self, args, attempts=3, backoff=2.0):
        """One gh call. Transient server errors are retried (eval-2: a single 502 silently dropped a real finding)."""
        for attempt in range(1, attempts + 1):
            self.calls += 1
            r = subprocess.run(["gh", *args], capture_output=True, text=True, errors="replace")
            if r.returncode == 0:
                return r.stdout
            err = r.stderr.strip()
            if attempt < attempts and any(t.lower() in err.lower() for t in self.TRANSIENT):
                time.sleep(backoff * attempt)
                continue
            raise RuntimeError(err[:200])

    def api(self, path, raw=False):
        out = self.run(["api", "-X", "GET", path])
        return out if raw else json.loads(out or "null")

    pause = SEARCH_PAUSE

    def search(self, q):
        """GET /search/issues (issues and PRs), newest-updated first. Paced: GitHub allows 30 searches a minute."""
        if self.pause:
            time.sleep(self.pause)
        return self.api(f"search/issues?q={quote(q)}&sort=updated&order=desc&per_page=10")


ZERO_TESTS = re.compile(r"\b0 tests\b", re.I)
SOME_TESTS = re.compile(r"\b(?:running|ran) [1-9]\d* tests?\b|\b[1-9]\d* (?:passed|passing)\b|\b(?:Tests|tests):\s+[1-9]\d* passed|"
                        r"\b[1-9]\d* tests? (?:successful|succeeded|completed)\b", re.I)
ABOUT_TESTS = re.compile(r"\btests?\b", re.I)


def _skip_lines(log):
    """Output lines where the job says it skipped its work. Script source echoed by the runner is ignored.

    "0 tests" counts only if no test ran anywhere in the log: cargo prints "running 0 tests" for every test binary
    without tests (doc-tests, bins), next to the binaries that ran hundreds.
    """
    hits, aux = [], False
    for line in log.splitlines():
        line = re.sub(r"^\ufeff?\S+Z\s", "", line).strip()          # drop the runner timestamp
        step = STEP_HEADER.search(line)
        if step:                     # a new step starts; its command says whether it does the job's work
            aux = bool(AUX_STEP.search(step.group(1)))
            continue
        if not aux and SKIP_LOG.search(line) and not SKIP_NOISE.search(line):
            hits.append(line[:160])
    if hits and SOME_TESTS.search(log):
        # Tests ran in this job: a line about skipped tests is a per-test skip, not the job skipping its work.
        hits = [h for h in hits if not ABOUT_TESTS.search(h)]
    return hits


ANSI = re.compile(r"\x1b\[[0-9;*]*[A-Za-z]")
ERROR_LINE = re.compile(r"##\[error\](.*)")
GENERIC_ERROR = re.compile(r"Process completed with exit code|The operation was canceled|The job was canceled|"
                           r"exited with code \d+\.?$|A complete log of this run can be found", re.I)
ERRORISH = re.compile(r"\b\w*(?:error|exception)\b|\b(?:failed|failure|panicked|fatal)\b", re.I)


def error_line(log):
    """The first specific error a failing job printed: a `##[error]` that isn't "exit code 1", else the last
    error-looking line before it. None if there is none."""
    lines = [ANSI.sub("", re.sub(r"^\ufeff?\S+Z\s", "", l)).strip() for l in log.splitlines()]
    generic_at = None
    for i, l in enumerate(lines):
        m = ERROR_LINE.search(l)
        if not m:
            continue
        if not GENERIC_ERROR.search(m.group(1)) and m.group(1).strip():
            return m.group(1).strip()[:160]
        if generic_at is None:
            generic_at = i
    end = generic_at if generic_at is not None else len(lines)
    for l in reversed(lines[max(0, end - 200):end]):
        if ERRORISH.search(l) and not l.startswith("##[") and not GENERIC_ERROR.search(l):
            return l[:160]
    return None


def fetch(slug, since, now=None, client=None, log_cap=LOG_CAP):
    """Everything the safeguard and unfinished-work diagnostics need for one repo."""
    gh = client or Client()
    now = now or datetime.now(timezone.utc)
    d = GitHubData(repo=slug, default_branch="main")
    try:
        meta = gh.api(f"repos/{slug}")
        d.default_branch = meta.get("default_branch") or "main"
    except (RuntimeError, ValueError) as ex:
        d.errors.append(f"repo metadata: {ex}")
        return d
    _prs(gh, d, since)
    _actions(gh, d, since, now, log_cap)
    _startup_failures(gh, d, now)
    _checks(gh, d)
    return d


def _prs(gh, d, since):
    fields = "number,title,state,createdAt,closedAt,additions,deletions,isDraft,author"
    queries = [(["--state", "open"], OPEN_PR_CAP),
               (["--state", "closed", "--search", f"is:unmerged closed:>={since:%Y-%m-%d}"], PR_CAP)]
    for q, cap in queries:
        rows = None
        for attempt in (1, 2):   # PR search on a busy repo sometimes returns a 502; one retry
            try:
                rows = json.loads(gh.run(["pr", "list", "-R", d.repo, *q, "--limit", str(cap), "--json", fields]) or "[]")
                if q[1] == "open" and len(rows) >= cap:
                    d.open_pr_cap = cap
                break
            except (RuntimeError, ValueError) as ex:
                if attempt == 2:
                    d.errors.append(f"pr list {' '.join(q)}: {ex}")
        if rows is None:
            continue
        for p in rows:
            d.prs.append(PullRequest(repo=d.repo, number=p["number"], title=p.get("title", ""), state=p["state"],
                                     created=iso(p["createdAt"]), closed=iso(p.get("closedAt")),
                                     additions=p.get("additions", 0), deletions=p.get("deletions", 0),
                                     draft=bool(p.get("isDraft")), author=(p.get("author") or {}).get("login", "")))


def _run(repo, workflow, r):
    return WorkflowRun(repo=repo, workflow=workflow, run_id=r["id"], branch=r.get("head_branch") or "",
                       event=r.get("event", ""), conclusion=r.get("conclusion"), created=iso(r.get("created_at")),
                       attempt=r.get("run_attempt") or 1, workflow_id=r.get("workflow_id"), path=r.get("path") or "",
                       sha=r.get("head_sha") or "")


def _branch_runs(gh, d, wf_id, raw, now):
    """Default-branch runs of the last FLAKY_DAYS when the newest runs are mostly pull requests (astral-sh/uv: 11 of
    the newest 100 `CI` runs were on main, so main was judged on 11 runs). Returns (extra raw runs, window complete)."""
    cutoff = now - timedelta(days=FLAKY_DAYS)
    if not raw or len(raw) < 100 or iso(raw[-1].get("created_at")) <= cutoff:
        return [], True        # the newest runs already reach back 30 days
    if not any(judged(_run(d.repo, "", r), d.default_branch) for r in raw):
        return [], True        # no default-branch run among the newest 100: a pull-request workflow, not judged
    seen, extra = {r["id"] for r in raw}, []
    created = quote(f">={cutoff:%Y-%m-%d}")
    for page in range(1, BRANCH_PAGES + 1):
        batch = (gh.api(f"repos/{d.repo}/actions/workflows/{wf_id}/runs?per_page=100&page={page}"
                        f"&branch={quote(d.default_branch)}&created={created}") or {}).get("workflow_runs", [])
        extra.extend(r for r in batch if r["id"] not in seen)
        if len(batch) < 100:
            return extra, True
    return extra, False


def _list_runs(gh, d, wf_id, created):
    out = []
    for page in range(1, MAX_PAGES + 1):
        batch = (gh.api(f"repos/{d.repo}/actions/workflows/{wf_id}/runs?per_page=100&page={page}&created={created}")
                 or {}).get("workflow_runs", [])
        out.extend(batch)
        if len(batch) < 100:
            break
        decided = [r for r in out
                   if r.get("conclusion") in ("success",) + RED and judged(_run(d.repo, "", r), d.default_branch)]
        if not decided or decided[-1]["conclusion"] == "success":
            break          # the oldest decided run is green: any red streak is bounded
    return out


def _jobs(gh, d, run_id, cache):
    if run_id not in cache:
        cache[run_id] = (gh.api(f"repos/{d.repo}/actions/runs/{run_id}/jobs?per_page=100") or {}).get("jobs", [])
    return cache[run_id]


def _actions(gh, d, since, now, log_cap):
    try:
        wfs = gh.api(f"repos/{d.repo}/actions/workflows?per_page=100").get("workflows", [])
    except (RuntimeError, ValueError, AttributeError) as ex:
        d.errors.append(f"workflows: {ex}")
        return
    created = quote(f">={since:%Y-%m-%d}")
    logs_left, confirm_left, errors_left, jobs_cache = log_cap, CONFIRM_CAP, ERROR_LOG_CAP, {}
    d.workflow_names = {wf["id"]: wf.get("name") or wf.get("path") for wf in wfs}
    for wf in wfs:
        if wf.get("state") != "active":
            continue
        name = wf.get("name") or wf.get("path")
        d.workflow_paths[name] = wf.get("path") or ""
        try:
            raw = _list_runs(gh, d, wf["id"], created)
            extra, complete = _branch_runs(gh, d, wf["id"], raw, now)
        except (RuntimeError, ValueError) as ex:
            d.errors.append(f"runs {name}: {ex}")
            continue
        d.window30_complete[name] = complete
        newest = next((r for r in raw if r.get("conclusion")), None)
        if newest:
            d.newest_run[wf["id"]] = newest["conclusion"]
        raw = sorted(raw + extra, key=lambda r: r.get("created_at") or "", reverse=True)
        rs = [_run(d.repo, name, r) for r in raw]
        for r in rs:
            r.workflow_id, r.path = wf["id"], wf.get("path") or r.path
        d.runs.extend(rs)
        if not rs:
            continue
        greens = [r for r in rs if r.conclusion == "success"]
        own_greens = [r for r in greens if judged(r, d.default_branch)]
        reds = [r for r in rs if r.conclusion in RED and judged(r, d.default_branch)]
        if not own_greens:
            try:  # when did it last pass on the default branch?
                # The branch filter matches a fork PR's head branch of the same name too, so check each run.
                last = gh.api(f"repos/{d.repo}/actions/workflows/{wf['id']}/runs?per_page=30&status=success"
                              f"&branch={quote(d.default_branch)}")
                lr = [r for r in (last or {}).get("workflow_runs") or [] if judged(_run(d.repo, name, r), d.default_branch)]
                d.last_success[name] = iso(lr[0]["created_at"]) if lr else None
            except (RuntimeError, ValueError) as ex:
                d.errors.append(f"last success {name}: {ex}")
        if reds and (not own_greens or reds[0].created > own_greens[0].created):
            try:   # name the failing jobs of the newest red run, and the first error one of them printed
                failing = [j for j in _jobs(gh, d, reds[0].run_id, jobs_cache) if j.get("conclusion") in RED]
                d.failing_jobs[name] = [j["name"] for j in failing]
                if failing and errors_left > 0:
                    errors_left -= 1
                    try:
                        line = error_line(gh.api(f"repos/{d.repo}/actions/jobs/{failing[0]['id']}/logs", raw=True))
                    except RuntimeError:
                        line = None   # expired or unavailable log: the finding just has no error line
                    if line:
                        d.failing_error[name] = line
            except (RuntimeError, ValueError, AttributeError) as ex:
                d.errors.append(f"jobs {name}: {ex}")
        if not greens:
            continue
        try:
            jobs = _jobs(gh, d, greens[0].run_id, jobs_cache)
        except (RuntimeError, ValueError, AttributeError) as ex:
            d.errors.append(f"jobs {name}: {ex}")
            continue
        # Older runs to confirm a skip signal on: recent enough that their logs still exist.
        # A job can pass while skipping inside a red run (another job failed), so any decided run counts.
        recent = [r for r in rs if r.run_id != greens[0].run_id and r.conclusion in RED + ("success",)
                  and (now - r.created).days <= LOG_DAYS]
        older = [recent[len(recent) // 2], recent[-1]] if len(recent) >= 2 else recent
        wf_logs = 0
        for j in jobs:
            job = Job(repo=d.repo, workflow=name, run_id=greens[0].run_id, name=j.get("name", ""),
                      conclusion=j.get("conclusion"),
                      steps=[(s.get("name", ""), s.get("conclusion")) for s in j.get("steps") or []])
            d.jobs.append(job)
            if job.conclusion != "success" or logs_left <= 0 or wf_logs >= LOGS_PER_WORKFLOW:
                continue
            try:
                job.skip_lines = _skip_lines(gh.api(f"repos/{d.repo}/actions/jobs/{j['id']}/logs", raw=True))
                job.log_sampled, job.skip_samples = True, 1
                job.skip_hits = int(bool(job.skip_lines))
                logs_left, wf_logs = logs_left - 1, wf_logs + 1
            except RuntimeError:
                continue   # expired or unavailable log
            # A skip signal in one run may be a legitimate no-op; confirm it on older green runs.
            for g in older if job.skip_lines else []:
                if confirm_left <= 0:
                    break
                try:
                    same = [x for x in _jobs(gh, d, g.run_id, jobs_cache) if x.get("name") == job.name]
                    if not same or same[0].get("conclusion") != "success":
                        continue
                    hit = _skip_lines(gh.api(f"repos/{d.repo}/actions/jobs/{same[0]['id']}/logs", raw=True))
                except (RuntimeError, ValueError, AttributeError):
                    continue
                confirm_left -= 1
                job.skip_samples += 1
                job.skip_hits += int(bool(hit))


def _startup_failures(gh, d, now):
    """Runs GitHub refused to start (a workflow file it rejects, a permission it won't grant, `pull_request_target` in
    a repo without an Actions event policy since 2026-12-02): zero jobs, any event. One call."""
    created = quote(f">={now - timedelta(days=STARTUP_DAYS):%Y-%m-%d}")
    try:
        raw = (gh.api(f"repos/{d.repo}/actions/runs?status=startup_failure&per_page=100&created={created}")
               or {}).get("workflow_runs", [])
    except (RuntimeError, ValueError, AttributeError) as ex:
        d.errors.append(f"startup failures: {ex}")
        return
    names = d.workflow_names
    for r in raw:
        run = _run(d.repo, names.get(r.get("workflow_id")) or r.get("name") or r.get("path") or "?", r)
        d.startup_failures.append(run)


FAILURE_WORDS = re.compile(r"fail|broken|\bred\b|flak|error|startup|not working|crash|cannot|can't|doesn't run|"
                           r"disabled|timeout|timed out", re.I)


TITLE_ONLY = {"flaky"}   # generic words: they count only in a title ("Flaky test: …")
DEPENDENCY_PR = re.compile(r"^(?:update|bump|chore\(deps|build\(deps|fix\(deps|deps)\b", re.I)


def _reports(it, term):
    """True if a search hit reads like a report or fix of this problem: written by a person (dependency bots and
    Renovate's "Dependency Dashboard" mention every workflow), and naming the term in its title, or (issues only) in
    its body within 300 characters of a failure word."""
    user = it.get("user") or {}
    if user.get("type") == "Bot" or (user.get("login") or "").endswith("[bot]"):
        return False
    title, body, t = it.get("title") or "", (it.get("body") or "")[:20000], term.lower()
    if DEPENDENCY_PR.search(title):
        return False
    if t in title.lower():
        return bool(FAILURE_WORDS.search(title) or FAILURE_WORDS.search(body[:4000]))
    if t in TITLE_ONLY or "pull_request" in it:
        return False      # a PR that only mentions the workflow in its body mostly changes it for another reason
    low = body.lower()
    i = low.find(t)
    while i >= 0:
        if FAILURE_WORDS.search(body[max(0, i - 300):i + len(t) + 300]):
            return True
        i = low.find(t, i + 1)
    return False


def find_tracking(gh, slug, terms, since):
    """Search the repo's own issues and PRs for a problem before reporting it as news. Returns
    {"number", "title", "state", "state_reason", "pr", "created", "closed", "term"}, None when nothing matched, or
    {"error": text} when GitHub refused the search. A match must name the term, read like a failure report or fix,
    and be open or opened after `since` (an old closed issue about the same file is about something else)."""
    for term in [t for t in terms if t][:TRACK_SEARCHES]:
        try:
            res = gh.search(f'repo:{slug} "{term.replace(chr(34), "")}"') or {}
        except (RuntimeError, ValueError) as ex:
            return {"error": str(ex)[:120]}
        hits = []
        for it in res.get("items") or []:
            created = iso(it.get("created_at"))
            if it.get("state") != "open" and created and created < since:
                continue
            if not _reports(it, term):
                continue
            hits.append({"number": it["number"], "title": it.get("title", ""), "state": it.get("state"),
                         "state_reason": it.get("state_reason"), "pr": "pull_request" in it, "created": created,
                         "merged": bool((it.get("pull_request") or {}).get("merged_at")),
                         "closed": iso(it.get("closed_at")), "term": term})
        if hits:   # an open one is the live tracker; otherwise the most recently updated
            return sorted(hits, key=lambda h: h["state"] != "open")[0]
    return None


def _checks(gh, d):
    required = set()
    try:
        rules = gh.api(f"repos/{d.repo}/rules/branches/{d.default_branch}") or []
        for r in rules:
            if r.get("type") == "required_status_checks":
                for c in (r.get("parameters") or {}).get("required_status_checks", []):
                    required.add(c.get("context"))
        d.required_known = True
    except (RuntimeError, ValueError) as ex:
        if "Upgrade to GitHub Pro" not in str(ex):   # private repo on a free plan: no rulesets, not an error
            d.errors.append(f"rulesets: {ex}")
    try:
        prot = gh.api(f"repos/{d.repo}/branches/{d.default_branch}/protection/required_status_checks")
        required.update((prot or {}).get("contexts") or [])
        d.required_known = True
    except (RuntimeError, ValueError):
        pass   # 404 "Branch not protected" or no admin access: rulesets above are the public alternative
    try:
        head = gh.api(f"repos/{d.repo}/commits/{d.default_branch}")
        sha = head["sha"]
        runs = gh.api(f"repos/{d.repo}/commits/{sha}/check-runs?per_page=100").get("check_runs", [])
    except (RuntimeError, ValueError, KeyError, AttributeError) as ex:
        d.errors.append(f"check runs: {ex}")
        return
    latest = {}
    for c in runs:   # newest first per name
        if c["name"] not in latest or (c.get("started_at") or "") > (latest[c["name"]].get("started_at") or ""):
            latest[c["name"]] = c
    for n, c in latest.items():
        d.checks.append(CheckStatus(repo=d.repo, name=n, required=n in required, conclusion=c.get("conclusion"),
                                    sha=sha[:10]))
    for n in required - set(latest):
        d.checks.append(CheckStatus(repo=d.repo, name=n, required=True, conclusion="missing", sha=sha[:10]))
