"""Normalized records. Adapters produce these; diagnostics read only these.

A diagnostic never touches a log file, a git object or an API response directly, so a new evidence
source (another agent's logs, another forge) only needs a new adapter.
"""
from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Optional


# ---- agent sessions -------------------------------------------------------------------------------

@dataclass
class Session:
    id: str
    source: str                    # "claude-code"
    path: str
    cwd: Optional[str]
    repo: Optional[str] = None     # repo identity (see adapters.git_repo.identity); None = unattributed
    start: Optional[datetime] = None
    end: Optional[datetime] = None
    first_ctx: int = 0             # context tokens on the first model call (input + cache read + cache write)
    peak_ctx: int = 0
    compactions: int = 0
    human_messages: int = 0


# Turn-stop kinds. INTERRUPTIONS are stops the agent did not choose.
LIMIT, API_ERROR, CONTEXT_FULL, CUT_OFF, USER_ABORT, ENDED = (
    "limit", "api_error", "context_full", "cut_off", "user_abort", "ended")
INTERRUPTIONS = (LIMIT, API_ERROR, CUT_OFF)


@dataclass
class Stop:
    """How an agent's turn stopped, and when (if ever) a human spoke next in that session."""
    session_id: str
    repo: Optional[str]
    ts: datetime
    kind: str                      # one of the kinds above
    detail: str = ""               # error text for limits and API errors (first 100 chars)
    last_text: Optional[str] = None   # the agent's last prose in that turn
    next_ts: Optional[datetime] = None
    next_text: Optional[str] = None

    @property
    def gap_min(self) -> Optional[float]:
        return (self.next_ts - self.ts).total_seconds() / 60 if self.next_ts else None


@dataclass
class InstructionFile:
    """An agent instruction file (CLAUDE.md, AGENTS.md, GEMINI.md, …) and everything it pulls in with @imports."""
    repo: Optional[str]
    path: str
    bytes: int
    imports: List["InstructionFile"] = field(default_factory=list)
    missing_imports: List[str] = field(default_factory=list)
    agent: str = "Claude Code"     # which agent loads it
    startup: bool = True           # loaded at session start (False: only when the agent works in that directory)

    @property
    def import_bytes(self) -> int:
        return sum(i.bytes + i.import_bytes for i in self.imports)


# ---- git ------------------------------------------------------------------------------------------

@dataclass
class FixLink:
    """SZZ: a fix commit and the earlier in-window commits whose lines it changed."""
    repo: str
    fix: str
    fix_ts: datetime
    subject: str
    pr: Optional[str]
    causes: List[dict]             # {"commit", "pr", "lines", "subject", "ts"}


@dataclass
class GitHistory:
    repo: str
    path: str
    branch: str
    head_ts: Optional[datetime]
    commits_in_window: int
    fix_commits: int
    links: List[FixLink]
    truncated: bool = False


# ---- GitHub ---------------------------------------------------------------------------------------

@dataclass
class PullRequest:
    repo: str
    number: int
    title: str
    state: str                     # OPEN, MERGED, CLOSED (closed unmerged)
    created: datetime
    closed: Optional[datetime]
    additions: int
    deletions: int
    draft: bool = False
    author: str = ""


@dataclass
class WorkflowRun:
    repo: str
    workflow: str
    run_id: int
    branch: str
    event: str
    conclusion: Optional[str]      # success, failure, cancelled, skipped, timed_out, None (in progress)
    created: datetime
    attempt: int = 1               # run_attempt: > 1 means someone re-ran it; the API lists only the newest attempt
    workflow_id: Optional[int] = None
    path: str = ""                 # the workflow file (".github/workflows/ci.yml", "dynamic/dependabot/…")
    sha: str = ""                  # head_sha


@dataclass
class Job:
    repo: str
    workflow: str
    run_id: int
    name: str
    conclusion: Optional[str]
    steps: List[tuple] = field(default_factory=list)      # (name, conclusion)
    skip_lines: List[str] = field(default_factory=list)   # log lines saying it skipped / did nothing (newest run)
    log_sampled: bool = False
    skip_samples: int = 0          # green runs of this job whose logs were read
    skip_hits: int = 0             # of those, how many said it skipped or did nothing


@dataclass
class CheckStatus:
    repo: str
    name: str
    required: bool
    conclusion: Optional[str]      # on the newest commit of the default branch
    sha: str = ""


@dataclass
class GitHubData:
    repo: str                      # owner/name
    default_branch: str
    runs: List[WorkflowRun] = field(default_factory=list)
    last_success: dict = field(default_factory=dict)       # workflow -> datetime | None (looked up for red ones)
    jobs: List[Job] = field(default_factory=list)          # jobs of the newest green run per workflow
    failing_jobs: dict = field(default_factory=dict)       # workflow -> [job names] in its newest red run
    checks: List[CheckStatus] = field(default_factory=list)
    required_known: bool = False
    prs: List[PullRequest] = field(default_factory=list)
    open_pr_cap: Optional[int] = None                      # set when the open-PR list hit its cap (older ones unread)
    errors: List[str] = field(default_factory=list)
    workflow_paths: dict = field(default_factory=dict)     # workflow name -> file path
    workflow_names: dict = field(default_factory=dict)     # workflow id -> name
    failing_error: dict = field(default_factory=dict)      # workflow -> first error line of its newest failing job
    startup_failures: List[WorkflowRun] = field(default_factory=list)   # runs GitHub refused to start (any event)
    newest_run: dict = field(default_factory=dict)         # workflow id -> conclusion of its newest run (any event)
    window30_complete: dict = field(default_factory=dict)  # workflow -> True if its default-branch runs of the last
                                                           # 30 days were all read


# Runs that say something about the default branch's safeguards. Pull-request runs (often from forks or stale feature
# branches, whose head may even be called "main"), comment-triggered bots and pushes to other branches do not: a
# contributor's failing PR is not a broken safeguard. merge_group runs test the default branch through the queue.
BRANCH_EVENTS = ("push", "schedule", "workflow_dispatch", "workflow_run", "repository_dispatch", "dynamic")


def judged(run, default_branch):
    """True if this run's result reflects the default branch (see BRANCH_EVENTS)."""
    return run.event == "merge_group" or (run.event in BRANCH_EVENTS and run.branch == default_branch)
