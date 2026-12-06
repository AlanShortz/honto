"""The six diagnostics. Each reads only normalized records (honto.records) and returns a Section.

Every finding carries a severity, its evidence, a confidence, a way to re-check it yourself, and the smallest
intervention that would address it. A diagnostic with nothing to report returns a Section with no findings.

Confidence:
  confirmed  reproducible from the evidence shown (run ids, commits, log entries) with the command given;
  suspected  a heuristic that needs a human look before acting;
  unknown    the evidence was unavailable, so the audit can't say.
"""
import os
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import timedelta
from statistics import median
from typing import List, Optional

from honto.records import (API_ERROR, CONTEXT_FULL, CUT_OFF, ENDED, INTERRUPTIONS, LIMIT, USER_ABORT, judged)

SEVERITY = {"high": 0, "medium": 1, "low": 2}
CONFIRMED, SUSPECTED, UNKNOWN = "confirmed", "suspected", "unknown"
CONFIDENCE = {CONFIRMED: 0, SUSPECTED: 1, UNKNOWN: 2}

# The measured evidence behind the context-bloat recommendation (Honto experiment C1, December 2026,
# run on the author's own private codebase; one codebase, so a single data point, not a general result).
C1_EVIDENCE = ("Measured: in a controlled test on 12 real tasks from one codebase (one agent run per task and arm, "
               "hidden specs, two blind judges), removing a ≈150k-token README import from CLAUDE.md cut agent cost "
               "per task by 57% (first-call context ≈ 197k → 38k tokens). 18 of 18 hidden specs passed either way, "
               "but the judges' quality scores agreed only at chance, so a small quality loss is not ruled out. "
               "Trial it on your own work before adopting it.")


@dataclass
class Finding:
    diagnostic: str
    title: str
    severity: str
    confidence: str                # CONFIRMED, SUSPECTED or UNKNOWN
    basis: str                     # what was measured and what was inferred
    evidence: List[str]
    intervention: str
    verify: str = ""               # how to re-check it yourself: a command, or where to look
    weight: float = 0.0
    top: bool = True               # eligible for "Top findings" (False: shown only in its section)
    repo: str = ""                 # owner/name, for the tracking search
    search_terms: List[str] = field(default_factory=list)   # what to search the repo's issues and PRs for
    search_since: Optional[object] = None                    # a closed issue older than this is about something else
    tracked: Optional[dict] = None                           # the issue or PR that already tracks it (honto.audit)


@dataclass
class Section:
    key: str
    title: str
    findings: List[Finding] = field(default_factory=list)
    body: List[str] = field(default_factory=list)
    skipped: Optional[str] = None


def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(len(xs) * p))] if xs else None


def short(s, n=110):
    s = re.sub(r"\s+", " ", s or "").strip()
    return s if len(s) <= n else s[:n - 1] + "…"


def tail_sentence(s, n=140):
    s = re.sub(r"\s+", " ", s or "").strip()
    return ("…" + s[-(n - 1):]) if len(s) > n else s


def week_of(ts):
    d = ts.date()
    return d - timedelta(days=d.weekday())


def weeks_spanned(start, end):
    return max(1.0, (end - start).total_seconds() / 86400 / 7)


def tilde(path):
    home = os.path.expanduser("~")
    return "~" + path[len(home):] if path and path.startswith(home + "/") else path


def fmt_min(m):
    if m is None:
        return "n/a"
    return f"{m:.0f} min" if m < 120 else f"{m / 60:.1f} h"


# ---- 1. session continuity --------------------------------------------------------------------------

KIND_LABEL = {LIMIT: "usage limit", API_ERROR: "API error", CUT_OFF: "cut off mid-turn",
              USER_ABORT: "stopped by the human", CONTEXT_FULL: "context full", ENDED: "ended normally"}


def continuity(stops, window_start, now, excerpts=True):
    sec = Section("continuity", "Session continuity: turns stopped by limits, API errors or cut-offs")
    ints = [s for s in stops if s.kind in INTERRUPTIONS]
    other = Counter(s.kind for s in stops if s.kind in (USER_ABORT, CONTEXT_FULL))
    if not stops:
        sec.skipped = "no agent turns in scope within the window the logs cover"
        return sec
    first = min(s.ts for s in stops)
    weeks = weeks_spanned(max(window_start, first), now)
    by_kind = Counter(s.kind for s in ints)
    gaps = [s.gap_min for s in ints if s.gap_min is not None]
    never = [s for s in ints if s.next_ts is None]
    sec.body.append(f"Turn stops examined: {len(stops)} (every point where an agent stopped and a human spoke next, "
                    f"plus sessions whose last turn was interrupted). Window covered by logs: {first:%Y-%m-%d} to "
                    f"{now:%Y-%m-%d} ({weeks:.1f} weeks).")
    if not ints:
        sec.body.append("No turn was stopped by a usage limit, an API error or a mid-turn cut-off.")
        return sec
    sec.body.append("")
    sec.body.append("| Week of | Usage limit | API error | Cut off mid-turn | Total |")
    sec.body.append("|---|---|---|---|---|")
    wk = defaultdict(Counter)
    for s in ints:
        wk[week_of(s.ts)][s.kind] += 1
    for w in sorted(wk):
        c = wk[w]
        sec.body.append(f"| {w} | {c[LIMIT]} | {c[API_ERROR]} | {c[CUT_OFF]} | {sum(c.values())} |")
    sec.body.append("")
    sec.body.append(f"Time from the interruption to the next human message: median {fmt_min(median(gaps) if gaps else None)}, "
                    f"p90 {fmt_min(pct(gaps, .9))} (n={len(gaps)}). {len(never)} interrupted session(s) never got a "
                    f"next message. This is time the agent sat idle; it is **not** claimed as productive time that "
                    f"could be recovered, since the human may have had nothing more for it.")
    if other:
        sec.body.append(f"Not counted as interruptions: {other[USER_ABORT]} turn(s) stopped by the human "
                        f"(usually a deliberate redirect), {other[CONTEXT_FULL]} turn(s) that ran out of context "
                        f"(\"proceed\" can't fix these: compact or start a new session).")
    by_repo = defaultdict(Counter)
    for s in ints:
        by_repo[s.repo or "(unattributed)"][s.kind] += 1
    if len(by_repo) > 1:
        sec.body.append("")
        sec.body.append("| Repo | Limit | API error | Cut off |")
        sec.body.append("|---|---|---|---|")
        for r, c in sorted(by_repo.items(), key=lambda x: -sum(x[1].values())):
            sec.body.append(f"| {r} | {c[LIMIT]} | {c[API_ERROR]} | {c[CUT_OFF]} |")
    if excerpts:
        details = Counter(short(s.detail, 70) for s in ints if s.kind in (LIMIT, API_ERROR) and s.detail)
        if details:
            sec.body.append("")
            sec.body.append("Most common error texts: " + "; ".join(f"\"{d}\" ×{n}" for d, n in details.most_common(4)))
    rate = len(ints) / weeks
    sev = "high" if rate >= 10 else "medium" if rate >= 3 else "low"
    logged = by_kind[LIMIT] + by_kind[API_ERROR]
    sec.findings.append(Finding(
        "continuity",
        f"{len(ints)} agent turns were stopped by limits, API errors or cut-offs ({rate:.1f} a week)",
        sev, CONFIRMED if logged >= by_kind[CUT_OFF] else SUSPECTED,
        "limits and API errors are logged explicitly; cut-offs are inferred (no marker: a turn that never ended)",
        [f"{by_kind[LIMIT]} usage limit, {by_kind[API_ERROR]} API error, {by_kind[CUT_OFF]} cut off mid-turn",
         f"median wait for the next human message {fmt_min(median(gaps) if gaps else None)}; "
         f"{len(never)} never resumed"],
        "One \"resume interrupted\" action, run after an account switch or reconnect, that sends \"please proceed\" "
        "only to sessions whose last turn was interrupted and that nobody has spoken to since.",
        "count the logged limits and API errors (all repos, whole log retention): "
        "`grep -hoE '\"error\": ?\"[a-z_]+\"' ~/.claude/projects/*/*.jsonl | sort | uniq -c`",
        rate))
    return sec


# ---- 2. unneeded supervision -----------------------------------------------------------------------

PROCEED = re.compile(r"^\W*(ok(ay)?|yes|yep|sure|great|thanks|good)?[\s,.!]*(please\s+)?"
                     r"(proceed|continue|go ahead|keep going|go on|carry on|go|resume|do it|ship it)\b", re.I)
ASK = re.compile(r"(say the word|say (go|yes|ship it)|want me to|shall i|should i|would you like|let me know (if|whether|which)|"
                 r"if you('d| would) like|your call|do you want|ok to (proceed|merge|deploy)|before i (merge|deploy|proceed)|"
                 r"happy to|or (should|shall) i|which (one|option) do you|\?\s*$)", re.I)
ANNOUNCE = re.compile(r"(^|[\n.!] ?)\s*(now|next,?|then|running|re-running|checking|waiting|still waiting|starting|merging|"
                      r"deploying|i'll|i will|once (it|ci|the|that)|when (it|ci|the) )\b[^\n]{0,200}$", re.I)


def is_proceed(text):
    return bool(text) and len(text) < 60 and bool(PROCEED.search(text.strip()))


def ending_kind(last_text):
    tail = (last_text or "").strip()[-400:]
    if ASK.search(tail):
        return "ask"
    if ANNOUNCE.search(tail[-220:]):
        return "announce"
    return "report"


def supervision(stops, window_start, now, excerpts=True):
    sec = Section("supervision", "Unneeded supervision: \"proceed\" after a turn that asked or announced")
    if not stops:
        sec.skipped = "no agent turns in scope within the window the logs cover"
        return sec
    pro = [s for s in stops if s.next_text and is_proceed(s.next_text)]
    if not pro:
        sec.body.append("No short proceed/continue/go-ahead messages found.")
        return sec
    after_int = [s for s in pro if s.kind != ENDED]
    after_end = [s for s in pro if s.kind == ENDED]
    kinds = Counter(ending_kind(s.last_text) for s in after_end)
    first = min(s.ts for s in stops)
    weeks = weeks_spanned(max(window_start, first), now)
    sec.body.append(f"Short proceed/continue/go-ahead messages (under 60 characters): {len(pro)}.")
    sec.body.append("")
    sec.body.append("| What the agent did just before | Count | Share |")
    sec.body.append("|---|---|---|")
    for k, n in Counter(s.kind for s in after_int).most_common():
        sec.body.append(f"| Interrupted: {KIND_LABEL[k]} | {n} | {n / len(pro):.0%} |")
    for k, label in (("ask", "Ended normally on a question or offer"),
                     ("announce", "Ended normally announcing a next step or a wait"),
                     ("report", "Ended normally on a report")):
        sec.body.append(f"| {label} | {kinds[k]} | {kinds[k] / len(pro):.0%} |")
    sec.body.append("")
    sec.body.append(f"Interruptions account for {len(after_int) / len(pro):.0%} of these messages; they belong to "
                    f"session continuity above, not to supervision.")
    avoidable = kinds["ask"] + kinds["announce"]
    if excerpts and avoidable:
        sec.body.append("")
        sec.body.append("Examples of the agent's last words before a \"proceed\":")
        shown = Counter()
        for s in after_end:
            k = ending_kind(s.last_text)
            if k in ("ask", "announce") and shown[k] < 3:
                shown[k] += 1
                sec.body.append(f"- ({k}) \"{tail_sentence(s.last_text)}\"")
    if not avoidable:
        return sec
    rate = avoidable / weeks
    sev = "high" if rate >= 15 else "medium" if rate >= 5 else "low"
    ids = sorted({s.session_id for s in after_end if ending_kind(s.last_text) in ("ask", "announce")})[:3]
    sec.findings.append(Finding(
        "supervision",
        f"{avoidable} \"proceed\" messages answered an agent that asked permission or announced a next step and "
        f"stopped ({rate:.1f} a week)",
        sev, SUSPECTED, "regex classification of the agent's last words; read the examples before acting",
        [f"{kinds['ask']} after a question or offer, {kinds['announce']} after an announcement or a wait",
         f"{len(after_int)} of {len(pro)} proceed messages ({len(after_int) / len(pro):.0%}) followed interruptions instead"],
        "A short standing grant in CLAUDE.md: what agents may do without asking (and what always needs a human), plus "
        "\"if you say you'll do something next, do it in the same turn; don't end a turn to wait for CI\".",
        "read the turns before the \"proceed\" messages in these sessions: "
        + ", ".join(f"`ls ~/.claude/projects/*/{i}.jsonl`" for i in ids),
        rate))
    return sec


# ---- 3. context bloat --------------------------------------------------------------------------------

STARTUP_BYTES = 40_000     # ≈ 10k tokens of instructions loaded before any work
IMPORT_BYTES = 10_000      # @imports this large are worth a look on their own
MEASURED_TOKENS = 100_000  # first-call context this large, measured, whatever its cause


def _total(f):
    return f.bytes + f.import_bytes


def _startup(files):
    """The heaviest agent's startup load in one repo: (agent, bytes, [files]); nested files and on-demand rules excluded."""
    by_agent = defaultdict(list)
    for f in files:
        if f.startup:
            by_agent[f.agent].append(f)
    if not by_agent:
        return None, 0, []
    agent, fs = max(by_agent.items(), key=lambda x: sum(_total(f) for f in x[1]))
    return agent, sum(_total(f) for f in fs), fs


def _largest_part(fs):
    """The single biggest thing loaded: an @import (with its own imports) or a file's own text."""
    parts = [(i.bytes + i.import_bytes, i.path, True, f) for f in fs for i in f.imports]
    parts += [(f.bytes, f.path, False, f) for f in fs]
    return max(parts, key=lambda x: x[0])


SHIM_BYTES = 200
SHARED_FILES = {"AGENTS.MD", "CLAUDE.MD", "GEMINI.MD"}


def _fix(fs):
    size, path, imported, parent = _largest_part(fs)
    name = path.rsplit("/", 1)[-1]
    pname = parent.path.rsplit("/", 1)[-1]
    if imported and parent.bytes < SHIM_BYTES and name.upper() in SHARED_FILES:
        # CLAUDE.md = "@AGENTS.md" is how one instruction file is shared between agents (n8n, eval-1): removing the
        # import would remove the instructions, so the advice is to trim the shared file.
        return (f"{pname} only imports {name}, the usual way to share one instruction file between agents: keep the "
                f"import, and cut {name} itself to the rules every task needs, moving reference material into files "
                f"the agent reads when it needs them. Re-run honto audit after a week to compare first-call context. "
                f"{C1_EVIDENCE}")
    if imported:
        return (f"Load {name} on demand: in {parent.path.rsplit('/', 1)[-1]}, replace `@{name}` with a one-line pointer "
                f"(\"read {name} when you need X\"), and copy the few rules every task needs into the instruction file "
                f"itself. Re-run honto audit after a week to compare first-call context. {C1_EVIDENCE}")
    return (f"Cut {name} to the rules every task needs and move reference material into files the agent reads when "
            f"it needs them. Re-run honto audit after a week to compare first-call context. {C1_EVIDENCE}")


def context(sessions, instruction_files, excerpts=True):
    sec = Section("context", "Context bloat: tokens carried before any work")
    by_repo = defaultdict(list)
    for s in sessions:
        if s.first_ctx:
            by_repo[s.repo or "(unattributed)"].append(s)
    if not by_repo and not instruction_files:
        sec.skipped = "no sessions with usage data and no instruction files"
        return sec
    if by_repo:
        sec.body.append("| Repo | Sessions | First-call context p50 | p90 | Peak context p50 | Compactions per session |")
        sec.body.append("|---|---|---|---|---|---|")
        rows = sorted(by_repo.items(), key=lambda x: -len(x[1]))
        for r, ss in rows:
            f = [s.first_ctx for s in ss]
            sec.body.append(f"| {r} | {len(ss)} | {pct(f, .5):,} | {pct(f, .9):,} | {pct([s.peak_ctx for s in ss], .5):,} | "
                            f"{sum(s.compactions for s in ss) / len(ss):.2f} |")
        sec.body.append("")
        sec.body.append("First-call context = input + cache-read + cache-write tokens on a session's first model call: the "
                        "system prompt, tools, instruction files and imports, memory and the first message.")
    files_by_repo = defaultdict(list)
    for f in instruction_files:
        files_by_repo[f.repo].append(f)
    if instruction_files:
        sec.body.append("")
        sec.body.append("| Instruction file | Bytes | Loaded by | When | @imports | Total bytes (≈ tokens) |")
        sec.body.append("|---|---|---|---|---|---|")
        seen = set()
        for f in instruction_files:
            if f.path in seen:
                continue
            seen.add(f.path)
            names = ", ".join(f"{i.path.rsplit('/', 1)[-1]} ({i.bytes + i.import_bytes:,} B)" for i in f.imports) or "none"
            if f.missing_imports:
                names += f"; unresolved: {', '.join(f.missing_imports[:3])}"
            sec.body.append(f"| {f.path} | {f.bytes:,} | {f.agent} | {'session start' if f.startup else 'in that directory'} "
                            f"| {names} | {_total(f):,} (≈ {_total(f) // 4:,}) |")
        sec.body.append("")
        sec.body.append("Tokens are estimated at 4 bytes a token. \"In that directory\": nested files load only when the "
                        "agent works there, and Cursor rules without `alwaysApply: true` load on demand.")
    for r, ss in by_repo.items():
        if r == "(unattributed)":      # temp dirs and deleted folders: nothing to act on
            continue
        p50 = pct([s.first_ctx for s in ss], .5)
        work = pct([max(0, s.peak_ctx - s.first_ctx) for s in ss], .5)
        agent, inst_bytes, fs = _startup(files_by_repo.get(r, []))
        imp_bytes = sum(f.import_bytes for f in fs)
        if p50 < MEASURED_TOKENS and inst_bytes < STARTUP_BYTES and imp_bytes < IMPORT_BYTES:
            continue
        sev = "high" if p50 >= 150_000 else "medium"
        ev = [f"{len(ss)} sessions start at {p50:,} tokens (p50) before doing anything",
              f"a median session then adds {work:,} tokens of work, so the startup load is "
              f"{p50 / max(1, p50 + work):.0%} of its peak context"]
        others = [pct([s.first_ctx for s in v], .5) for k, v in by_repo.items() if k != r and len(v) >= 3]
        if others:
            ev.append(f"other repos on this machine start at {min(others):,}–{max(others):,} (p50)")
        baseline = min(others) if others else 30_000
        inst_tok = inst_bytes // 4
        if fs:
            size, path, imported, _ = _largest_part(fs)
            ev.append(f"{agent} instruction files load {inst_bytes:,} bytes at session start (≈ {inst_tok:,} tokens); "
                      f"the largest part is {path} ({size:,} bytes{', @imported' if imported else ''})")
        if fs and inst_tok >= 0.3 * max(1, p50 - baseline):
            fix = _fix(fs)
        else:
            if fs:
                ev.append(f"instruction files explain only ≈ {inst_tok / 1000:.0f}k of the ≈ {(p50 - baseline) / 1000:.0f}k "
                          f"above {'the leanest repo' if others else 'a typical 30k start'}")
            fix = ("Find what loads at session start (MCP servers' tool lists, skills listings, memory, the first "
                   "message) and drop what most sessions don't use; re-measure first-call context.")
        newest = max(ss, key=lambda s: s.start or s.end)
        sec.findings.append(Finding(
            "context", f"{r}: sessions start with {p50 / 1000:.0f}k tokens of context", sev, CONFIRMED,
            "tokens measured from session logs; the instruction-file share is estimated from bytes", ev, fix,
            f"the first `usage` entry of the newest session is its first-call context (input + cache read + cache "
            f"creation): `grep -m1 -o '\"usage\":{{[^}}]*' {tilde(newest.path)}`", p50 / 1000))
    for r, fs in files_by_repo.items():
        if r in by_repo:
            continue
        agent, inst_bytes, start = _startup(fs)
        imp_bytes = sum(f.import_bytes for f in start)
        if inst_bytes < STARTUP_BYTES and imp_bytes < IMPORT_BYTES:
            continue
        size, path, imported, parent = _largest_part(start)
        title = (f"{r}: {parent.path.rsplit('/', 1)[-1]} @imports {imp_bytes:,} bytes into every session"
                 if imported and imp_bytes >= IMPORT_BYTES else
                 f"{r}: {agent} loads {inst_bytes:,} bytes of instructions at every session start")
        sec.findings.append(Finding(
            "context", title, "high" if inst_bytes >= 200_000 else "medium", SUSPECTED,
            "static scan of the default branch, tokens estimated at 4 bytes each; no session logs for this repo, so the "
            "actual first-call context is unmeasured",
            [f"{f.path} ({_total(f):,} bytes" + (f", @imports {', '.join(i.path for i in f.imports)}" if f.imports else "")
             + ")" for f in start] +
            [f"≈ {inst_bytes // 4:,} tokens before the agent reads the task"],
            _fix(start), f"`wc -c` the files listed; the @imports are the `@path` mentions outside code blocks",
            inst_bytes / 4000))
    return sec


# ---- 4. safeguard health ------------------------------------------------------------------------------

RED = ("failure", "timed_out", "startup_failure")
# Steps that prepare a job rather than do its work. A `uses:` action is often the work itself (govulncheck-action,
# codeql, a test action: prometheus `govulncheck` in eval-1), so only checkout, setup-*, cache and artifact actions count.
SETUP_STEP = re.compile(r"^(Set up job|Complete job|Post |Checkout|Initialize containers|Stop containers|"
                        r"Run actions/(?:checkout|setup-[\w-]+|cache|upload-artifact|download-artifact)@|"
                        r"Run [\w.-]+/(?:setup-[\w.-]+|[\w.-]*cache[\w.-]*)@)", re.I)
# Gate steps that are skipped when everything passed ("Fail if tests failed", n8n in eval-1).
GATE_STEP = re.compile(r"\b(?:fail|failed|failure|exit|report|notify|comment|post)\b", re.I)
GENERIC_NAMES = {"ci", "build", "test", "tests", "lint", "release", "main", "check", "checks", "deploy", "docs",
                 "nightly", "publish", "e2e", "push", "pr", "format", "coverage"}
FLAKY_SHARE, FLAKY_DAYS_MIN, FLAKY_RUNS_MIN = 0.30, 7, 10   # red share and distinct red days over the last 30 days
FLIPS_MIN, FLIPS_SHARE = 5, 0.15                            # greens that needed a re-run
STARTUP_MIN = 3                                             # startup failures in 7 days
STARTUP_PAGE = 100                                          # startup failures read (one page)
WEEK_DAYS = 7                                               # a red streak this long is reported (medium; 14: high)
BRANCH_NOTE = "at most 200 extra default-branch runs per workflow"


def red_streaks(runs):
    """Consecutive red decided runs, oldest first: [(first_red, last_red, n, next_green_or_None)]."""
    decided = sorted((r for r in runs if r.conclusion in RED + ("success",)), key=lambda r: r.created)
    out, cur = [], None
    for r in decided:
        if r.conclusion in RED:
            if cur:
                cur[1], cur[2] = r.created, cur[2] + 1
            else:
                cur = [r.created, r.created, 1]
        elif cur:
            out.append((cur[0], cur[1], cur[2], r.created))
            cur = None
    if cur:
        out.append((cur[0], cur[1], cur[2], None))
    return out


def runs_cmd(d, name):
    return f"`gh run list -R {d.repo} -w \"{name}\" -b {d.default_branch} -L 20`"


def unavailable(diagnostic, what, why):
    """A finding for evidence the audit could not read."""
    return Finding(diagnostic, f"{what} could not be checked: {why}", "low", UNKNOWN, "the evidence was unavailable",
                   [why], "Install and log in to the GitHub CLI (`gh auth login`), then re-run honto audit.",
                   "`gh auth status`", 0.0)


SEV_DOWN = {"high": "medium", "medium": "low", "low": "low"}


def is_dependabot(name, path):
    """Dependabot's dynamic workflow: many unrelated update jobs under one name, run when each ecosystem is due."""
    return (path or "").startswith("dynamic/dependabot") or (name or "").lower().startswith("dependabot")


def search_terms(d, name, jobs=()):
    """What to search the repo's issues and PRs for: the workflow's name, its file name, the first failing job.
    Generic names ("CI", "build") match everything, so they are left out."""
    path = d.workflow_paths.get(name, "")
    stem = os.path.splitext(os.path.basename(path))[0] if path.startswith(".github/workflows/") else ""
    terms = []
    for t in (name, stem, *list(jobs)[:1]):
        t = re.sub(r"\s*\(.*\)$", "", re.sub(r"^[^\w]+", "", t or "")).strip()   # emoji prefix, matrix suffix
        if len(t) >= 4 and t.lower() not in GENERIC_NAMES and t.lower() not in (x.lower() for x in terms):
            terms.append(t)
    return terms


def pr_chained(own):
    """True if this workflow's `workflow_run` runs are triggered by other runs many times per commit: a push chain
    gives about one run per commit; a chain from pull-request runs gives one per PR run, all on the newest commit."""
    per_sha = Counter(r.sha for r in own if r.event == "workflow_run" and r.sha)
    return len(per_sha) > 0 and sum(per_sha.values()) >= 10 and median(per_sha.values()) >= 3


def flakiness(own, now, days=30):
    """Default-branch runs of the last `days`: (decided, red, distinct red days, greens that needed a re-run)."""
    cutoff = now - timedelta(days=days)
    recent = [r for r in own if r.created >= cutoff and r.conclusion in RED + ("success",)]
    reds = [r for r in recent if r.conclusion in RED]
    flips = [r for r in recent if r.conclusion == "success" and (r.attempt or 1) > 1]
    return recent, reds, len({r.created.date() for r in reds}), flips


def _pick(cands):
    """One finding per workflow: the most severe; the others' first evidence line is folded into it."""
    cands = sorted(cands, key=lambda f: (SEVERITY[f.severity], -f.weight))
    best = cands[0]
    for f in cands[1:]:
        best.evidence.append(f"also: {f.title.split(': ', 1)[-1]}")
    return best


def safeguards(ghdata, now, excerpts=True, stale_days=14, gh_missing=None):
    sec = Section("safeguards", "Safeguard health from CI history")
    if gh_missing:
        sec.findings.append(unavailable("safeguards", "CI safeguard health", gh_missing))
    if not ghdata:
        sec.skipped = None if gh_missing else "no GitHub data (gh skipped, or no GitHub remote)"
        if gh_missing:
            sec.body.append("No GitHub data: see the finding above.")
        return sec
    stale = timedelta(days=stale_days)
    week = WEEK_DAYS
    for d in ghdata:
        if not d.runs and not d.checks and not d.startup_failures:
            sec.body.append(f"{d.repo}: no Actions runs in the window.")
            continue
        wf = defaultdict(list)
        for r in d.runs:
            wf[r.workflow].append(r)
        sec.body.append(f"**{d.repo}** ({len(d.runs)} runs across {len(wf)} workflows)")
        sec.body.append("")
        pr_only, stopped, partial = [], [], []
        by_wf = defaultdict(list)   # workflow -> candidate findings; one is kept
        sec.body.append(f"| Workflow | Runs read | On {d.default_branch} | Green | Red | Red, last 30 d | Last green | "
                        f"Longest red streak |")
        sec.body.append("|---|---|---|---|---|---|---|---|")
        chained = []
        for name, rs in sorted(wf.items()):
            own = [r for r in rs if judged(r, d.default_branch)]
            if pr_chained(own):
                # `workflow_run` runs chained from pull-request runs carry the default branch's name and newest
                # commit (gemini-cli `Testing: E2E (Chained)`: dozens of runs per main commit). Not judged.
                chained.append(name)
                own = [r for r in own if r.event != "workflow_run"]
            greens = [r.created for r in own if r.conclusion == "success"]
            reds = [r for r in own if r.conclusion in RED]
            last_green = max(greens) if greens else d.last_success.get(name)
            streaks = red_streaks(own)
            longest = max(streaks, key=lambda x: (x[3] or now) - x[0], default=None)
            recent, reds30, red_days, flips = flakiness(own, now)
            lg = f"{last_green:%Y-%m-%d}" if last_green else "none on record"
            ls = (f"{longest[2]} runs, {((longest[3] or now) - longest[0]).days} d" if longest else "none")
            r30 = f"{len(reds30)}/{len(recent)}" if recent else "n/a"
            sec.body.append(f"| {name} | {len(rs)} | {len(own)} | {len(greens)} | {len(reds)} | {r30} | {lg} | {ls} |")
            if not own:
                pr_only.append(name)
                continue
            if not d.window30_complete.get(name, True):
                partial.append(name)
            path = d.workflow_paths.get(name) or rs[0].path
            dependabot = is_dependabot(name, path)
            jobs = d.failing_jobs.get(name) or []
            err = d.failing_error.get(name)
            failing_ev = ([f"failing job(s) in the newest red run: {', '.join(jobs[:5])}"] if jobs else []) + \
                         ([f"first error in it: \"{short(err, 120)}\""] if err and excerpts else [])
            oldest = min(r.created for r in own)
            week_long = []    # recovered streaks of 7–13 days
            for first, last, n, recovered in streaks:
                if n < 2:
                    continue
                # A streak that starts at the oldest run we hold may have started earlier: say "at least".
                if recovered is None and last_green and last_green < first:
                    start, atleast = last_green, ""
                else:
                    start, atleast = first, ("at least " if first == oldest else "")
                days = ((recovered or now) - start).days
                if recovered is None and (now - last) >= stale:
                    # No default-branch run for weeks: usually a workflow deleted or replaced on the default branch
                    # (GitHub keeps listing it as active). Its last runs were red, but nothing is failing now.
                    if days >= week:
                        stopped.append(f"{name} (last run {last:%Y-%m-%d}, {n} red in a row)")
                    continue
                if recovered is None:
                    if days < week:
                        continue
                    # Graded by duration: two weeks red is high, one week medium (eval-1 missed 11- and 13-day
                    # streaks under a 14-day cliff). Dependabot's update jobs fail one ecosystem at a time; only a
                    # month-long streak is more than routine.
                    sev = "high" if days >= stale_days else "medium"
                    if dependabot and days < 30:
                        sev = "low"
                    f = Finding(
                        "safeguards", f"{d.repo}: `{name}` has failed every run for {atleast}{days} days", sev,
                        CONFIRMED, f"GitHub Actions run history on {d.default_branch}",
                        [f"{n} red runs in a row since {start:%Y-%m-%d}"
                         + (f" (last green {last_green:%Y-%m-%d})" if last_green else ", no green run on record")]
                        + failing_ev,
                        "Triage it this week: fix it, acknowledge the known failures with an expiry date so new ones "
                        "still fail, or delete it. A check that is always red hides every real alarm it raises.",
                        runs_cmd(d, name), float(days), repo=d.repo, search_terms=search_terms(d, name, jobs),
                        search_since=start - timedelta(days=30))
                    by_wf[name].append(f)
                elif days >= stale_days:
                    sev = "medium" if (now - recovered) < stale and not dependabot else "low"
                    by_wf[name].append(Finding(
                        "safeguards", f"{d.repo}: `{name}` was red for {atleast}{days} days before going green on "
                                      f"{recovered:%Y-%m-%d}", sev,
                        CONFIRMED, f"GitHub Actions run history on {d.default_branch}",
                        [f"{n} red runs in a row from {first:%Y-%m-%d} to {last:%Y-%m-%d}"],
                        "Check what the red streak hid: list the real failures it raised in that period, and make "
                        "known failures expire so the next streak can't run this long unnoticed.",
                        f"{runs_cmd(d, name)} (add `--created '{first:%Y-%m-%d}..{recovered:%Y-%m-%d}'` for the streak)",
                        float(days) / 2))
                elif days >= week:
                    week_long.append((first, recovered, days, n))
            if len(week_long) >= 2 and not dependabot:
                newest_end = max(x[1] for x in week_long)
                by_wf[name].append(Finding(
                    "safeguards", f"{d.repo}: `{name}` was red for a week or more {len(week_long)} times in the window",
                    "medium" if (now - newest_end).days <= 30 else "low", CONFIRMED,
                    f"GitHub Actions run history on {d.default_branch}",
                    [", ".join(f"{a:%Y-%m-%d}–{b:%Y-%m-%d} ({k} d, {m} runs)" for a, b, k, m in week_long[-4:])],
                    "A check that keeps breaking for a week at a time is not watched: give it an owner who is told "
                    "on the first red run, and fix the cause of the repeats.",
                    runs_cmd(d, name), float(sum(x[2] for x in week_long)) / 2))
            # Flakiness: red a large share of the time without a streak (an occasional green resets a streak).
            share = len(reds30) / len(recent) if recent else 0.0
            greens30 = len(recent) - len(reds30)
            ongoing = any("has failed every run" in f.title for f in by_wf[name])
            flaky_red = (len(recent) >= FLAKY_RUNS_MIN and share >= FLAKY_SHARE and red_days >= FLAKY_DAYS_MIN
                         and greens30 > 0 and not ongoing)     # all red is a streak, reported above
            flaky_flip = len(flips) >= FLIPS_MIN and len(flips) >= FLIPS_SHARE * max(1, greens30)
            if (flaky_red or flaky_flip) and not dependabot:
                sev = "high" if share >= 0.5 and red_days >= 14 else "medium"
                newest3 = sorted(recent, key=lambda r: r.created)[-3:]
                # Red-share flakiness that has stopped is one level lower; re-run flakiness never shows as red.
                settled = flaky_red and len(newest3) == 3 and all(r.conclusion == "success" for r in newest3)
                if settled:
                    sev = SEV_DOWN[sev]
                ev = [f"red on {len(reds30)} of {len(recent)} {d.default_branch} runs in the last 30 days ({share:.0%}), "
                      f"on {red_days} different days"]
                if flips:
                    ev.append(f"{len(flips)} of {greens30} green runs passed only on a re-run")
                if settled:
                    ev.append("the newest 3 runs are green")
                if not d.window30_complete.get(name, True):
                    ev.append(f"busy workflow: only the newest default-branch runs were read, not all 30 days")
                by_wf[name].append(Finding(
                    "safeguards", f"{d.repo}: `{name}` is flaky on {d.default_branch}: red on {len(reds30)} of "
                                  f"{len(recent)} runs in 30 days", sev, CONFIRMED,
                    f"GitHub Actions run history on {d.default_branch}, last 30 days", ev + failing_ev,
                    "List the jobs and tests that failed in the last 10 red runs, quarantine the repeat offenders with "
                    "an owner and an expiry date, and fix the most frequent. A check that is often red for no reason "
                    "trains people to re-run it and ignore it when it is right.",
                    f"`gh run list -R {d.repo} -w \"{name}\" -b {d.default_branch} -L 100 --json conclusion,attempt,createdAt`",
                    share * 100, repo=d.repo, search_terms=search_terms(d, name, jobs)[:2] + ["flaky"],
                    search_since=now - timedelta(days=60)))
        # Runs GitHub refused to start, on any event: a pull_request_target labeler blocked since 2026-12-02 is as
        # broken as a nightly that fails, but it has no default-branch runs, so the streak logic can't see it.
        starts = defaultdict(list)
        more = "+" if len(d.startup_failures) >= STARTUP_PAGE else ""     # one page read: "100+" when it is full
        for r in d.startup_failures:
            starts[r.workflow].append(r)
        for name, rs in starts.items():
            if len(rs) < STARTUP_MIN:
                continue
            wid = rs[0].workflow_id
            newest = d.newest_run.get(wid)
            events = Counter(r.event for r in rs)
            last = max(r.created for r in rs)
            # It starts again now (n8n dev run: a one-day burst of refusals, then normal runs): low.
            sev = "high" if newest == "startup_failure" else "low"
            ev = [f"{len(rs)} runs ended in startup_failure (zero jobs) in the last 7 days, newest {last:%Y-%m-%d}; events: "
                  + ", ".join(f"{e} {k}" for e, k in events.most_common()),
                  "its newest run ended in startup_failure too" if newest == "startup_failure" else
                  f"its newest run ended in {newest}, so it starts on some events" if newest else
                  "its newest run could not be read",
                  f"newest refused run: https://github.com/{d.repo}/actions/runs/{max(rs, key=lambda r: r.created).run_id}"]
            by_wf[name].append(Finding(
                "safeguards", (f"{d.repo}: `{name}` can't start: GitHub refused {len(rs)}{more} runs in the last 7 days"
                               if sev == "high" else
                               f"{d.repo}: GitHub refused to start {len(rs)} runs of `{name}` in the last 7 days"),
                sev, CONFIRMED, "GitHub Actions runs with status startup_failure, any event", ev,
                "Open the newest refused run: GitHub's annotation says why (an invalid workflow file, a permission a "
                "job asks for that its caller doesn't grant, or `pull_request_target` blocked without an Actions "
                "event policy since 2026-12-02). Until it is fixed, this workflow does nothing.",
                f"`gh run list -R {d.repo} -w \"{name}\" -s startup_failure -L 20`", 500.0 + len(rs),
                repo=d.repo, search_terms=(search_terms(d, name)[:2] + ["startup_failure"]),
                search_since=now - timedelta(days=60)))
        # Several workflows refused on the same single event have one cause (neovim dev run: four
        # pull_request_target workflows, one issue): one finding that names them all.
        alike = defaultdict(list)
        for name, fs in by_wf.items():
            if len(fs) == 1 and "can't start" in fs[0].title:
                evs = Counter(r.event for r in starts[name])
                if len(evs) == 1:
                    alike[next(iter(evs))].append(name)
        for event, names in alike.items():
            if len(names) < 2:
                continue
            names = sorted(names)
            n = sum(len(starts[x]) for x in names)
            last = max(r.created for x in names for r in starts[x])
            by_wf[f"\0{event}"] = [Finding(
                "safeguards", f"{d.repo}: {len(names)} `{event}` workflows can't start: GitHub refused {n}{more} runs in the "
                              f"last 7 days", "high", CONFIRMED, "GitHub Actions runs with status startup_failure, any event",
                [", ".join(f"`{x}` ({len(starts[x])})" for x in names) + f"; newest {last:%Y-%m-%d}; each one's newest run "
                 f"ended in startup_failure too",
                 f"newest refused run: https://github.com/{d.repo}/actions/runs/"
                 f"{max((r for x in names for r in starts[x]), key=lambda r: r.created).run_id}"],
                by_wf[names[0]][0].intervention, f"`gh run list -R {d.repo} -s startup_failure -e {event} -L 50`",
                500.0 + n, repo=d.repo, search_terms=[event, "startup_failure"] + search_terms(d, names[0])[:1],
                search_since=now - timedelta(days=60))]
            for x in names:
                by_wf[x] = []
        for name in sorted(n for n, fs in by_wf.items() if fs):
            sec.findings.append(_pick(by_wf[name]))
        sec.body.append("")
        sec.body.append(f"Streaks, flakiness and \"last green\" count only runs on {d.default_branch} (pushes, schedules, "
                        f"manual and merge-queue runs): a contributor's red pull request is not a broken safeguard. "
                        f"Runs that GitHub refused to start are counted on every event.")
        if chained:
            sec.body.append(f"`workflow_run` runs chained from pull requests (several per {d.default_branch} commit), "
                            f"not judged: {', '.join(chained[:8])}.")
        if partial:
            sec.body.append(f"Busy workflows whose last 30 days on {d.default_branch} were read only in part "
                            f"({BRANCH_NOTE}): {', '.join(partial[:8])}.")
        if stopped:
            sec.body.append(f"Stopped running on {d.default_branch} while red (deleted or replaced?), not judged: "
                            f"{', '.join(stopped[:8])}.")
        if pr_only:
            sec.body.append(f"Not judged, no {d.default_branch} runs in the window (pull-request, comment or other-branch "
                            f"runs only): {', '.join(sorted(pr_only)[:12])}{' …' if len(pr_only) > 12 else ''}.")
        sec.body.append("")
        green_count = Counter(r.workflow for r in d.runs if r.conclusion == "success")
        for j in d.jobs:
            if j.conclusion != "success":
                continue
            work = [(n, c) for n, c in j.steps if not SETUP_STEP.match(n)]
            all_skipped = bool(work) and all(c == "skipped" for _, c in work) and \
                not all(GATE_STEP.search(n) for n, _ in work)      # a skipped "fail if tests failed" is by design
            confirmed = j.skip_samples >= 2 and j.skip_hits == j.skip_samples
            if not (all_skipped or confirmed):
                continue
            ev = []
            if all_skipped:
                ev.append(f"all {len(work)} work steps were skipped in the newest green run")
            if confirmed:
                ev.append(f"{j.skip_hits} of {j.skip_samples} sampled runs where it passed say it skipped or had nothing to do"
                          + (": " + "; ".join(f"\"{short(l, 90)}\"" for l in j.skip_lines[:2]) if excerpts else ""))
            ev.append(f"`{j.workflow}` reported {green_count[j.workflow]} green runs in the window")
            # Low and out of the top findings: 0 of 36 such findings were actionable across two evaluations (eval-1:
            # 18 false, 4 by design). It stays as a pointer until a fresh sample shows it is usually right.
            sec.findings.append(Finding(
                "safeguards", f"{d.repo}: `{j.workflow} / {j.name}` may pass while skipping its work", "low", SUSPECTED,
                f"log-text heuristic over {j.skip_samples or 1} sampled run(s) of {green_count[j.workflow]} green; "
                f"conditional steps and per-test skips are often by design, so read the log first", ev,
                "Read the log of a recent green run. If the check really skipped its work, make it fail (or report "
                "\"not configured\" as a distinct, visible status) when its precondition is missing.",
                f"`gh run view {j.run_id} -R {d.repo} --log | grep -iE 'not configured|not set|skipp|nothing to|0 tests'`",
                float(green_count[j.workflow]), top=False))
        reds_head = [c for c in d.checks if c.conclusion in RED]
        for c in reds_head:
            # A required check that is a failing job of a workflow already reported (okhttp `build`, eval-1 dev run):
            # one finding, raised to high because the check is required.
            owner = next((f for f in sec.findings if f.diagnostic == "safeguards" and f.repo == d.repo and
                          f.severity in ("high", "medium") and c.name in
                          (d.failing_jobs.get(_workflow_of(f.title)) or [])), None)
            if c.required and owner:
                owner.severity = "high"
                owner.evidence.append(f"its failing job `{c.name}` is a required check, red on the newest "
                                      f"{d.default_branch} commit ({c.sha})")
                continue
            if c.required:
                sec.findings.append(Finding(
                    "safeguards", f"{d.repo}: required check `{c.name}` is red on {d.default_branch}", "high", CONFIRMED,
                    "check runs on the newest default-branch commit",
                    [f"conclusion {c.conclusion} on {c.sha}"],
                    "Fix or quarantine it today: a required check that is red on the default branch blocks or trains "
                    "people to bypass every merge.",
                    f"`gh api repos/{d.repo}/commits/{d.default_branch}/check-runs -q '.check_runs[] | [.name, .conclusion] | @tsv'`",
                    1000.0, repo=d.repo, search_terms=[t for t in [re.sub(r"\s*\(.*\)$", "", c.name)]
                                                       if len(t) >= 4 and t.lower() not in GENERIC_NAMES],
                    search_since=now - timedelta(days=60)))
        nonreq = [c.name for c in reds_head if not c.required]
        if nonreq:
            sec.body.append(f"Red on the newest {d.default_branch} commit (not required): {', '.join(nonreq[:10])}.")
        if not d.required_known:
            sec.body.append("Required checks could not be read (no ruleset or branch-protection access).")
        missing = [c.name for c in d.checks if c.conclusion == "missing"]
        if missing:
            sec.body.append(f"Required checks that don't run on {d.default_branch} itself (PR-only, not judged): "
                            f"{', '.join(missing)}.")
        if d.errors:
            sec.body.append(f"GitHub read errors: {'; '.join(short(e, 80) for e in d.errors[:4])}.")
        sec.body.append("")
    return sec


def _workflow_of(title):
    """The workflow named in a safeguard finding's title: "owner/repo: `name` …" -> name."""
    m = re.search(r": `([^`]+)`", title)
    return m.group(1) if m else ""


def mark_tracked(f, hit, excerpts=True):
    """Record what the tracking search found on a finding: the issue or PR that already names the problem, or that
    nothing did. A closed tracker while the failure persists is said plainly: it is the most telling case."""
    if not f.search_terms:
        return
    terms = ", ".join(f"\"{t}\"" for t in f.search_terms)
    if hit is None:
        # Search found nothing; that is not proof nobody tracks it (eval-2: 7 of 23 "not tracked" calls were wrong).
        f.evidence.append(f"no matching issue found: no open issue or PR, and none opened since {f.search_since:%Y-%m-%d}, "
                          f"matched {terms}; it may still be tracked under other words, so check before reporting it")
        return
    if "error" in hit:
        f.evidence.append(f"tracking unknown: the issue search failed ({short(hit['error'], 80)})")
        return
    f.tracked = hit
    kind = "PR" if hit["pr"] else "issue"
    title = f" \"{short(hit['title'], 70)}\"" if excerpts else ""
    if hit["state"] == "open":
        f.title += f" (already tracked: #{hit['number']})"
        f.evidence.append(f"already tracked: #{hit['number']}{title}, open {kind} since {hit['created']:%Y-%m-%d}")
    else:
        why = " as not planned" if hit.get("state_reason") == "not_planned" else ""
        verb = "merged" if hit.get("merged") else "closed"
        when = f" on {hit['closed']:%Y-%m-%d}" if hit.get("closed") else ""
        f.title += f" (already tracked: #{hit['number']}, {verb}{why}, still failing)"
        f.evidence.append(f"already tracked: #{hit['number']}{title}, {kind} {verb}{why}{when}, yet the failure persists")


# ---- 5. regression signal (SZZ) ------------------------------------------------------------------------

PRECISION = (0.45, 0.55)   # the one codebase hand-checked (2026-12): 9/20 and 11/20 candidate pairs were real regressions


def regressions(histories, excerpts=True):
    sec = Section("regressions", "Regression signal: SZZ fix→cause links (upper bound)")
    if not histories:
        sec.skipped = "no git repos in scope"
        return sec
    sec.body.append("| Repo | Commits on default branch | Fix commits | Fixes linked to an earlier in-window commit | "
                    "Candidate rate (upper bound) | Median latency | Same day |")
    sec.body.append("|---|---|---|---|---|---|---|")
    for h in histories:
        linked = [l for l in h.links if l.causes]
        lat = [(l.fix_ts.timestamp() - l.causes[0]["ts"]) / 86400 for l in linked]
        rate = len(linked) / h.commits_in_window if h.commits_in_window else 0
        same = sum(1 for x in lat if x < 1)
        cap = " (capped)" if h.truncated else ""
        sec.body.append(f"| {h.repo} | {h.commits_in_window} | {h.fix_commits}{cap} | {len(linked)} | {rate:.0%} | "
                        + (f"{median(lat):.1f} d | {same} of {len(lat)} |" if lat else "n/a | n/a |"))
        if not h.fix_commits and h.commits_in_window:
            sec.findings.append(Finding(
                "regressions", f"{h.repo}: regression signal unavailable (no commit is titled \"fix…\")", "low", UNKNOWN,
                "the evidence was unavailable: this repo may not name fixes that way, so zero links means unknown, not zero",
                [f"0 of {h.commits_in_window} commits on {h.branch} in the window have a fix/hotfix/bugfix subject"],
                "Nothing to do for the audit's sake. If you want this signal, title fix commits or PRs \"fix: …\".",
                f"`git -C {tilde(h.path)} log {h.branch} -50 --format=%s`", 0.0))
        if not linked:
            continue
        lo, hi = rate * PRECISION[0], rate * PRECISION[1]
        sev = "medium" if lo >= 0.10 else "low"
        ev = [f"{len(linked)} of {h.fix_commits} fix commits change lines written by an earlier commit in the window, "
              f"out of {h.commits_in_window} commits on {h.branch}",
              f"if 45–55% of candidates are real (as in the one codebase where pairs were hand-checked), about "
              f"{lo:.0%}–{hi:.0%} of changes needed a fix (an estimate)",
              f"{same} of {len(lat)} were fixed within a day (often an agent repairing its own work in the same session)"]
        if excerpts:
            for l in sorted(linked, key=lambda l: -l.causes[0]["lines"])[:3]:
                c = l.causes[0]
                ev.append(f"{'#' + l.pr if l.pr else l.fix} \"{short(l.subject, 60)}\" ← "
                          f"{'#' + c['pr'] if c['pr'] else c['commit']} \"{short(c['subject'], 50)}\"")
        top = max(linked, key=lambda l: l.causes[0]["lines"])
        sec.findings.append(Finding(
            "regressions", f"{h.repo}: {len(linked)} fixes trace back to changes made in the same window "
                           f"(upper bound {rate:.0%} of changes)", sev, SUSPECTED,
            "an upper-bound heuristic (SZZ): candidate pairs, not confirmed regressions; refactors and code that was "
            "always wrong are counted too", ev,
            "Have one person read 20 of the pairs and mark each real or not before building anything; the "
            "real ones show which check (intent, stub fidelity, real data) would have caught them.",
            f"read a pair: `git -C {tilde(h.path)} show {top.fix}` then `git -C {tilde(h.path)} show {top.causes[0]['commit']}`",
            rate * 100))
    sec.body.append("")
    sec.body.append("A fix is a default-branch commit whose subject (or PR title) starts with fix/hotfix/bugfix. Its "
                    "deleted or modified lines in non-test files are blamed; earlier commits in the window are "
                    "candidates. SZZ over-counts (refactors, code that was always wrong) and misses fixes not titled "
                    "\"fix\".")
    for h in histories:
        if h.head_ts:
            sec.body.append(f"- {h.repo}: read `{h.branch}` as it is locally, newest commit {h.head_ts:%Y-%m-%d %H:%M} UTC "
                            f"(the audit never fetches).")
    return sec


# ---- 6. unfinished work ---------------------------------------------------------------------------------

def unfinished(ghdata, now, window_start, excerpts=True, stale_days=14):
    sec = Section("unfinished", "Unfinished work: stale open PRs and closed-unmerged PRs")
    if not ghdata:
        sec.skipped = "no GitHub data (gh missing, not authenticated, or no GitHub remote)"
        return sec
    for d in ghdata:
        for state in ("open", "closed"):
            if any(e.startswith(f"pr list --state {state}") for e in d.errors):
                sec.findings.append(Finding(
                    "unfinished", f"{d.repo}: {state} PRs could not be read, so their count below is not zero but unknown",
                    "low", UNKNOWN, "the evidence was unavailable: GitHub returned an error twice",
                    [e for e in d.errors if e.startswith(f"pr list --state {state}")][:1],
                    "Re-run honto audit later; GitHub's PR search fails intermittently on busy repos.",
                    f"`gh pr list -R {d.repo} --state {state} -L 5`", 0.0))
        stale = [p for p in d.prs if p.state == "OPEN" and (now - p.created).days >= stale_days]
        closed = [p for p in d.prs if p.state == "CLOSED" and p.closed and p.closed >= window_start]
        open_all = [p for p in d.prs if p.state == "OPEN"]
        lines = sum(p.additions + p.deletions for p in stale)
        sec.body.append(f"**{d.repo}**: {len(open_all)} open PRs, {len(stale)} older than {stale_days} days "
                        f"({lines:,} lines changed); {len(closed)} closed without merging in the window "
                        f"({sum(p.additions + p.deletions for p in closed):,} lines)."
                        + (f" Capped at the newest {d.open_pr_cap:,} open PRs; older ones were not read, so the counts "
                           f"are a lower bound." if d.open_pr_cap else "")
                        + (f" Closed-unmerged capped at the newest {len(closed)}." if len(closed) >= 300 else ""))
        if stale:
            sec.body.append("")
            sec.body.append("| PR | Age | Lines | Draft | Author | Title |")
            sec.body.append("|---|---|---|---|---|---|")
            for p in sorted(stale, key=lambda p: -(p.additions + p.deletions))[:10]:
                sec.body.append(f"| #{p.number} | {(now - p.created).days} d | {p.additions + p.deletions:,} | "
                                f"{'yes' if p.draft else ''} | {p.author} | {short(p.title, 60) if excerpts else ''} |")
        sec.body.append("")
        if stale:
            ages = sorted((now - p.created).days for p in stale)
            # Low: in eval-1 the backlog was true 12 of 12 times and news 0 times (it is the maintainers' own PR list).
            # Medium only when a stale PR names a workflow that is red now: a fix that may be lost.
            red_now = red_workflows(d)
            blocking = [(p, w) for p in stale for w in red_now if _names(p.title, w, d)]
            # A title naming a red workflow was a wrong "may fix" link 3 times out of 4 in eval-2's independent
            # re-score, so it no longer raises the severity or appears in the title; it is listed as unverified.
            sev = "low"
            sec.findings.append(Finding(
                "unfinished", f"{d.repo}: {len(stale)} open PRs older than {stale_days} days hold {lines:,} changed lines"
                              + (" (a lower bound: PR list capped)" if d.open_pr_cap else "")
                              ,
                sev, CONFIRMED, "GitHub PR list",
                [f"median age {ages[len(ages) // 2]} days; largest: " +
                 ", ".join(f"#{p.number} ({p.additions + p.deletions:,} lines)"
                           for p in sorted(stale, key=lambda p: -(p.additions + p.deletions))[:3])] +
                [f"possibly related, unverified (title match only): #{p.number} ({(now - p.created).days} d old) names `{w}`, "
                 f"whose newest {d.default_branch} run is red"
                 + (f": \"{short(p.title, 70)}\"" if excerpts else "") for p, w in blocking[:3]],
                "One 30-minute triage: merge, close, or write down who it waits on. Close anything nobody can name an "
                "owner for.",
                f"`gh pr list -R {d.repo} --state open --search \"created:<{now - timedelta(days=stale_days):%Y-%m-%d}\" -L 50`",
                float(lines)))
        if len(closed) >= 5:
            cl = sum(p.additions + p.deletions for p in closed)
            sec.findings.append(Finding(
                "unfinished", f"{d.repo}: {len(closed)} PRs closed without merging in the window ({cl:,} lines)",
                "low", CONFIRMED, "GitHub PR list",
                ["largest: " + ", ".join(f"#{p.number} ({p.additions + p.deletions:,} lines)"
                                         for p in sorted(closed, key=lambda p: -(p.additions + p.deletions))[:3])],
                "Skim the largest few: duplicated or superseded work is cheap to spot now and points at a coordination "
                "gap (two sessions on one task). Release PRs and bot auto-closes are counted too; skip those.",
                f"`gh pr list -R {d.repo} --state closed --search \"is:unmerged closed:>={window_start:%Y-%m-%d}\" -L 50`",
                float(cl) / 10))
    return sec


def red_workflows(d):
    """Workflows whose newest decided default-branch run is red."""
    newest = {}
    for r in sorted(d.runs, key=lambda r: r.created):
        if r.conclusion in RED + ("success",) and judged(r, d.default_branch):
            newest[r.workflow] = r.conclusion
    return sorted(w for w, c in newest.items() if c in RED)


def _names(title, workflow, d):
    """True if a PR title names the workflow by its name or file name (generic names like "CI" don't count)."""
    return any(t.lower() in (title or "").lower() for t in search_terms(d, workflow))


def top_findings(sections, n=6):
    """The findings to read first: by severity, then not already tracked in an open issue, then confidence and weight.
    Findings marked top=False (the low-precision skip heuristic) stay in their section."""
    fs = [f for s in sections for f in s.findings if f.top]
    tracked_open = lambda f: bool(f.tracked and f.tracked.get("state") == "open")
    return sorted(fs, key=lambda f: (SEVERITY[f.severity], tracked_open(f), CONFIDENCE[f.confidence], -f.weight))[:n]
