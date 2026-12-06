"""Render the audit as one markdown file: top findings, a section per diagnostic, cost, sources, limits."""
from honto.diagnostics import top_findings

EXCERPT_POLICY = (
    "Excerpts are on by default, because they make findings checkable: up to 3 examples per kind of the agent's last "
    "words before a \"proceed\" (140 characters each), the text of usage-limit and API errors (70 characters), PR "
    "titles, commit subjects, CI log lines that say a job skipped (90 characters), the first error line of a failing "
    "job (120 characters), and the titles of issues that already track a finding. Never included: your own "
    "prompts, code, file contents, or tokens and keys. `--no-excerpts` leaves every excerpt out; use it before you "
    "share a report.")

LIMITS = [
    "Claude Code deletes session logs after 30 days by default (`cleanupPeriodDays`), so session diagnostics cover "
    "at most that long, whatever `--days` says. The window actually covered is printed in each section.",
    "Only Claude Code session logs are read. Codex, Cursor, Copilot and Gemini CLI sessions are not, though their "
    "instruction files are.",
    "Cut-offs are inferred: the log has no marker when the process dies, only a turn that never ended. A human "
    "redirecting a running agent from outside Claude Code (for example from a wrapper app) can look the same.",
    "Turns that failed before reaching the model leave nothing in Claude Code's logs. Messages sent by another agent "
    "session or a script look like human messages.",
    "Supervision and turn-ending classes are regex proxies over English text, not judgements. Read the examples "
    "before acting.",
    "SZZ candidates are an upper bound: where pairs were hand-checked, 45–55% were real regressions. Fixes not titled "
    "\"fix\" are missed.",
    "CI: the newest 100 runs per workflow in the window (more pages only while a red streak is unbounded, up to "
    "1,000), plus up to 200 default-branch runs of the last 30 days when pull-request runs crowd them out. Red streaks "
    "and flakiness count only default-branch runs (pushes, schedules, manual and merge-queue runs), never pull "
    "requests; runs GitHub refused to start (`startup_failure`) count on every event. A `workflow_run` run chained "
    "from a pull request carries the default branch's name and is counted as a default-branch run. Skip detection "
    "reads logs from the newest green run (at most 6 jobs per workflow, 40 per repo), confirms a hit on two older "
    "runs, and is reported as low: it was wrong or by design in every case checked so far. A repo mirrored from "
    "elsewhere may not treat its public CI as a safeguard.",
    "\"Already tracked\" comes from at most 3 GitHub searches of the repo's issues and PRs per high finding (workflow "
    "name, file name, failing job). A tracker that uses other words is missed, and a match is a pointer to read, not "
    "proof that it is the same problem.",
    "Git is read as it is locally (never fetched): a stale clone gives stale numbers. The newest commit date is shown.",
]


def _rate(meta):
    rl0, rl1 = meta.get("rate_before"), meta.get("rate_after")
    if not (rl0 and rl1):
        return "GitHub rate-limit budget: not read (gh unavailable or skipped)."
    parts = []
    for k in ("core", "graphql"):
        used = max(0, rl0[k]["remaining"] - rl1[k]["remaining"])
        parts.append(f"{k} {used:,} of {rl1[k]['limit']:,} per hour ({rl1[k]['remaining']:,} left)")
    return ("GitHub rate-limit budget used: " + "; ".join(parts) +
            ". Other tools sharing your `gh` login during the run are counted too; the budget resets hourly.")


def render(meta, sections, sources):
    out = [f"# honto audit: {meta['date']}", ""]
    out.append(f"Scope: {', '.join(meta['repos']) or 'no repositories found'}. "
               f"Window: the last {meta['days']} days (since {meta['since']:%Y-%m-%d}).")
    out.append("")
    out.append("Produced locally and read-only, with no LLM calls. Nothing was uploaded: the only network calls were "
               "read-only GitHub API requests (via `gh`) for the repos above. " +
               (EXCERPT_POLICY if meta["excerpts"] else "Excerpts are off (`--no-excerpts`): no agent text, PR "
                                                        "titles, commit subjects or log lines are included."))
    out.append("")
    out.append("Confidence: **confirmed** = reproducible from the evidence shown, with the command given; "
               "**suspected** = a heuristic that needs a human look; **unknown** = the evidence was unavailable.")
    out.append("")
    out.append("## Top findings")
    out.append("")
    top = top_findings(sections)
    if not top:
        out.append("Nothing crossed a threshold. See the sections below for the measurements.")
    for i, f in enumerate(top, 1):
        out.append(f"{i}. **[{f.severity}, {f.confidence}] {f.title}.** {f.intervention.split(' Measured: ')[0]}")
    for s in sections:
        out.append("")
        out.append(f"## {s.title}")
        out.append("")
        if s.skipped:
            out.append(f"_Skipped: {s.skipped}._")
            continue
        if s.findings:
            for f in s.findings:
                out.append(f"- **[{f.severity}, {f.confidence}] {f.title}**")
                for e in f.evidence:
                    out.append(f"  - {e}")
                out.append(f"  - Confidence: {f.confidence} ({f.basis})")
                if f.verify:
                    out.append(f"  - How to verify it yourself: {f.verify}")
                out.append(f"  - Recommended intervention: {f.intervention}")
            out.append("")
        else:
            out.append("_Nothing to report._")
            out.append("")
        out.extend(s.body)
    out.append("")
    out.append("## Cost of this run")
    out.append("")
    out.append(f"- Runtime: {meta['seconds']:.0f} s"
               + (f" ({', '.join(f'{k} {v:.0f} s' for k, v in meta.get('timings', {}).items())})"
                  if meta.get("timings") else "") + ".")
    calls = meta.get("api_calls", {})
    out.append(f"- GitHub API calls: {sum(calls.values()):,} ({', '.join(f'{k} {v:,}' for k, v in calls.items())}), all "
               f"read-only, plus 2 free `rate_limit` reads." if calls else "- GitHub API calls: none.")
    out.append(f"- {_rate(meta)}")
    out.append("- LLM calls: none. Every number here is computed locally from git, your agent logs and the GitHub "
               "API, so the audit costs no tokens.")
    out.append("")
    out.append("## Evidence sources")
    out.append("")
    out.append("| Source | Status | Detail |")
    out.append("|---|---|---|")
    for name, status, detail in sources:
        out.append(f"| {name} | {status} | {detail} |")
    out.append("")
    out.append("## Limits")
    out.append("")
    out.extend(f"- {l}" for l in LIMITS)
    out.append("")
    return "\n".join(out)
