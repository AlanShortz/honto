"""`honto audit`: discover evidence sources, run the diagnostics, write one markdown report.

Local and read-only. It prints what it will read before reading anything (`--dry-run-access` prints that and stops).
With no --repo it audits the repos that Claude Code sessions on this machine worked in (the top --max-repos by
session count). It writes one file, the report, and nothing else: no cache, no config, no telemetry, no LLM calls.
"""
import argparse
import os
import sys
import time
from collections import Counter
from datetime import datetime, timedelta, timezone

from honto import diagnostics as dx
from honto.adapters import claude_code, git_repo, github
from honto.report import EXCERPT_POLICY, render

USAGE = ("honto audit [--repo PATH ...] [--days 90] [--out report.md] [--no-excerpts] [--no-github] [--no-sessions] "
         "[--dry-run-access]")


def log(msg):
    print(msg, file=sys.stderr, flush=True)


def parse(argv):
    ap = argparse.ArgumentParser(prog="honto", usage=USAGE)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("audit", help="local, read-only diagnostic report")
    a.add_argument("--repo", action="append", default=[], help="a local clone to audit (repeatable)")
    a.add_argument("--days", type=int, default=90)
    a.add_argument("--out", help="report path (default: honto-audit-<date>.md in the current directory)")
    a.add_argument("--no-excerpts", action="store_true", help="leave agent text, PR titles, commit subjects and log "
                                                               "lines out of the report (use before sharing it)")
    a.add_argument("--no-github", action="store_true", help="make no network calls at all (skips CI and PR diagnostics)")
    a.add_argument("--no-sessions", action="store_true", help="don't read local agent session logs")
    a.add_argument("--max-repos", type=int, default=3, help="repos to audit when none is given")
    a.add_argument("--dry-run-access", action="store_true",
                   help="list what would be read, and with which permissions, then exit without reading anything")
    a.add_argument("--claude-root", default=claude_code.ROOT, help=argparse.SUPPRESS)
    return ap.parse_args(argv)


def access_plan(args, out):
    """What the audit will read, in plain words. Checks only whether paths exist; reads nothing."""
    root = args.claude_root.replace(os.path.expanduser("~"), "~", 1)
    repos = ", ".join(args.repo) if args.repo else (
        f"none given, so the {args.max_repos} repos with the most sessions in your Claude Code logs (from each "
        f"session's working directory)")
    logs = ("skipped (--no-sessions)" if args.no_sessions else
            f"{root}/*/*.jsonl ({'found' if os.path.isdir(args.claude_root) else 'not found'}): the main transcript of "
            f"each session active in the window, read line by line for timestamps, token usage, turn endings, error "
            f"types and short human replies. Subagent transcripts are not read. Also ~/.claude/CLAUDE.md and its "
            f"@imports, when sessions for the audited repos exist.")
    gh = ("skipped (--no-github): no network calls at all" if args.no_github else
          "read-only requests through your existing `gh` login, only for repos whose origin is on github.com. "
          "Needs read access to each repo; nothing else. Requests:\n" +
          "\n".join(f"      - {e}" for e in github.ENDPOINTS))
    return "\n".join([
        "honto audit is local and read-only. It will read:",
        f"  1. Git repositories: {repos}.",
        "     Commands: git log, diff, blame, show, ls-tree, rev-parse, symbolic-ref, config --get remote.origin.url. "
        "Never fetch, commit or write. Fix commits' diffs are read locally; only commit subjects reach the report.",
        "     Instruction files on the default branch: CLAUDE.md, CLAUDE.local.md, .claude/CLAUDE.md, AGENTS.md, "
        "GEMINI.md, .github/copilot-instructions.md, .cursorrules, .cursor/rules/*, nested CLAUDE.md/AGENTS.md/GEMINI.md, "
        "and the files they @import (sizes only).",
        f"  2. Claude Code session logs: {logs}",
        f"  3. GitHub: {gh}",
        "  Not read: other agents' session logs, shell history, environment variables, keys or credentials (gh keeps "
        "its own token).",
        "  Sent anywhere: nothing. There is no upload, no telemetry and no LLM call.",
        f"  Written: one file, {out}. No cache or config.",
        "  Excerpts: off (--no-excerpts)." if args.no_excerpts else f"  {EXCERPT_POLICY}",
    ])


def track(sections, clients, since, excerpts=True):
    """Search each high finding's repo for an issue or PR that already tracks it, and mark the finding."""
    searched = Counter()
    for f in (f for s in sections for f in s.findings):
        if f.severity != "high" or not f.search_terms or f.repo not in clients:
            continue
        if searched[f.repo] >= github.TRACK_CAP:
            f.evidence.append(f"tracking not searched (at most {github.TRACK_CAP} high findings per repo are)")
            continue
        searched[f.repo] += 1
        dx.mark_tracked(f, github.find_tracking(clients[f.repo], f.repo, f.search_terms, f.search_since or since),
                        excerpts)


def main(argv=None):
    args = parse(argv if argv is not None else sys.argv[1:])
    t0 = time.time()
    now = datetime.now(timezone.utc)
    since = now - timedelta(days=args.days)
    excerpts = not args.no_excerpts
    out = args.out or f"honto-audit-{now:%Y-%m-%d}.md"
    log(access_plan(args, out))
    if args.dry_run_access:
        return 0
    log("")
    sources, timings = [], {}

    audited = {}
    for p in args.repo:
        ident, main = git_repo.identity(os.path.abspath(os.path.expanduser(p)))
        if not ident:
            log(f"skipping {p}: not a git repository")
            sources.append(("git repo " + p, "missing", "not a git repository"))
            continue
        audited[ident] = main

    # (c) Claude Code session logs
    t = time.time()
    sessions, stops, attr_stats, mains, coverage = [], [], {}, {}, since
    if args.no_sessions:
        sources.append(("Claude Code session logs", "skipped", "--no-sessions"))
    elif os.path.isdir(args.claude_root):
        sessions, stops, info = claude_code.load(since, args.claude_root, audited, now=now)
        attr_stats, mains, coverage = info["attribution"], info["mains"], info["coverage_start"]
        timings["agent logs"] = time.time() - t
        oldest = min((s.start for s in sessions if s.start), default=None)
        root = dx.tilde(args.claude_root)
        sources.append(("Claude Code session logs", "found",
                        f"{root}: {len(sessions)} sessions active in the window, oldest from "
                        f"{oldest:%Y-%m-%d}{f', complete only from {coverage:%Y-%m-%d} (older logs deleted)' if coverage > since else ''}; attributed to a repo by {', '.join(f'{k} {v}' for k, v in sorted(attr_stats.items()))}"
                        if oldest else f"{root}: no sessions in the window"))
    else:
        sources.append(("Claude Code session logs", "missing", f"{dx.tilde(args.claude_root)} not found"))

    if not audited:   # zero configuration: the repos the agents worked in
        counts = Counter(s.repo for s in sessions if s.repo and s.repo in mains and os.path.isdir(mains[s.repo]))
        audited = {r: mains[r] for r, _ in counts.most_common(args.max_repos)}
        scope_sessions = sessions
        log(f"no --repo given; auditing the most active repos in session logs: {', '.join(audited) or 'none'}")
    else:
        scope_sessions = [s for s in sessions if s.repo in audited]
    scope_ids = {s.id for s in scope_sessions}
    scope_stops = [x for x in stops if x.session_id in scope_ids and x.ts >= coverage]

    # (a) git
    histories, instr = [], []
    t = time.time()
    for ident, path in audited.items():
        try:
            histories.append(git_repo.history(path, since.timestamp(), ident))
        except Exception as ex:  # a broken clone must not sink the whole report
            sources.append((f"git history {ident}", "error", str(ex)[:120]))
            continue
        instr.extend(git_repo.instruction_files(path, ident, histories[-1].branch))
    # The user-level file loads into this machine's sessions only. Auditing someone else's repo (no sessions here)
    # must not report it, nor print a local path into their report.
    home = scope_sessions and git_repo.scan_instruction_file(os.path.expanduser("~/.claude/CLAUDE.md"),
                                                             "(user-level, every repo)")
    if home:
        instr.append(home)
    timings["git"] = time.time() - t
    for h in histories:
        sources.append((f"git: {h.repo}", "found", f"{dx.tilde(h.path)} `{h.branch}`, {h.commits_in_window} commits in "
                                                    f"window, {h.fix_commits} fix commits{' (blame capped)' if h.truncated else ''}"))
    if not audited:
        sources.append(("git repositories", "missing", "no --repo given and none found in session logs"))

    # (b) GitHub via gh
    ghdata, calls, clients, gh_missing, rate_before, rate_after = [], {}, {}, None, None, None
    t = time.time()
    if args.no_github:
        sources.append(("GitHub (gh)", "skipped", "--no-github"))
    else:
        ok, why = github.available()
        if not ok:
            gh_missing = why
            sources.append(("GitHub (gh)", "missing", why))
        else:
            rate_before = github.rate_limit()
            for ident in audited:
                slug = git_repo.github_slug(ident)
                if not slug:
                    sources.append((f"GitHub: {ident}", "skipped", "origin is not a github.com remote"))
                    continue
                client = github.Client()
                d = github.fetch(slug, since, now=now, client=client)
                ghdata.append(d)
                calls[slug] = client.calls
                clients[slug] = client
                sources.append((f"GitHub: {slug}", "found" if not d.errors else "partial",
                                f"{len(d.runs)} Actions runs, {len(d.prs)} PRs, {sum(j.log_sampled for j in d.jobs)} job "
                                f"logs sampled, {client.calls} read-only API calls"
                                + (f"; errors: {'; '.join(e[:60] for e in d.errors[:3])}" if d.errors else "")))
        timings["github"] = time.time() - t

    sections = [
        dx.continuity(scope_stops, coverage, now, excerpts),
        dx.supervision(scope_stops, coverage, now, excerpts),
        dx.context(scope_sessions, instr, excerpts),
        dx.safeguards(ghdata, now, excerpts, gh_missing=gh_missing),
        dx.regressions(histories, excerpts),
        dx.unfinished(ghdata, now, since, excerpts),
    ]
    if clients:   # before calling a high finding news, look for it in the repo's own issues and PRs
        t = time.time()
        track(sections, clients, since, excerpts)
        for slug, client in clients.items():
            calls[slug] = client.calls
        timings["tracking search"] = time.time() - t
    if rate_before is not None:
        rate_after = github.rate_limit()
    meta = {"date": f"{now:%Y-%m-%d}", "repos": list(audited), "days": args.days, "since": since,
            "seconds": time.time() - t0, "timings": timings, "excerpts": excerpts, "api_calls": calls,
            "rate_before": rate_before, "rate_after": rate_after}
    md = render(meta, sections, sources)
    with open(out, "w", encoding="utf-8") as f:
        f.write(md)
    log("timings: " + ", ".join(f"{k} {v:.1f}s" for k, v in timings.items()) + f", total {time.time() - t0:.1f}s")
    log(f"wrote {out}")
    for i, f in enumerate(dx.top_findings(sections), 1):
        log(f"  {i}. [{f.severity}, {f.confidence}] {f.title}")
    return 0
