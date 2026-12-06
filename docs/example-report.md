# Example report: react/react (public)

This is a real, unedited report, produced on 2026-12-06 with this release (0.1.0), installed with
`pip install .` into a clean Python 3.9 virtualenv:

```sh
git clone --shallow-since=2026-08-18 --single-branch --no-tags https://github.com/react/react /tmp/honto-ex/react
honto audit --repo /tmp/honto-ex/react --days 90 --no-sessions --out react-report.md
```

The clone was at `1b7f0e2940` and was deleted afterwards. `--no-sessions` kept the local machine's agent logs out,
so only the git, GitHub and instruction-file diagnostics apply. The run took 198 s and 132 read-only API calls.

**Checked by hand after the run (read-only):** both high findings hold. `(DevTools) Regression Tests` has one
successful run on record (2026-02-10) and every scheduled run on `main` since has failed, including the five newest.
The three `pull_request_target` workflows were still being refused on the day of the run. We have not contacted the
React team and don't know whether they are already handling either one.

---

# honto audit: 2026-12-06

Scope: github.com/react/react. Window: the last 90 days (since 2026-09-07).

Produced locally and read-only, with no LLM calls. Nothing was uploaded: the only network calls were read-only GitHub API requests (via `gh`) for the repos above. Excerpts are on by default, because they make findings checkable: up to 3 examples per kind of the agent's last words before a "proceed" (140 characters each), the text of usage-limit and API errors (70 characters), PR titles, commit subjects, CI log lines that say a job skipped (90 characters), the first error line of a failing job (120 characters), and the titles of issues that already track a finding. Never included: your own prompts, code, file contents, or tokens and keys. `--no-excerpts` leaves every excerpt out; use it before you share a report.

Confidence: **confirmed** = reproducible from the evidence shown, with the command given; **suspected** = a heuristic that needs a human look; **unknown** = the evidence was unavailable.

## Top findings

1. **[high, confirmed] react/react: 3 `pull_request_target` workflows can't start: GitHub refused 98+ runs in the last 7 days.** Open the newest refused run: GitHub's annotation says why (an invalid workflow file, a permission a job asks for that its caller doesn't grant, or `pull_request_target` blocked without an Actions event policy since 2026-12-02). Until it is fixed, this workflow does nothing.
2. **[high, confirmed] react/react: `(DevTools) Regression Tests` has failed every run for 299 days.** Triage it this week: fix it, acknowledge the known failures with an expiry date so new ones still fail, or delete it. A check that is always red hides every real alarm it raises.
3. **[low, confirmed] react/react: 671 open PRs older than 14 days hold 268,840 changed lines.** One 30-minute triage: merge, close, or write down who it waits on. Close anything nobody can name an owner for.
4. **[low, confirmed] react/react: 204 PRs closed without merging in the window (422,454 lines).** Skim the largest few: duplicated or superseded work is cheap to spot now and points at a coordination gap (two sessions on one task). Release PRs and bot auto-closes are counted too; skip those.
5. **[low, suspected] github.com/react/react: 1 fixes trace back to changes made in the same window (upper bound 1% of changes).** Have one person read 20 of the pairs and mark each real or not before building anything; the real ones show which check (intent, stub fidelity, real data) would have caught them.

## Session continuity: turns stopped by limits, API errors or cut-offs

_Skipped: no agent turns in scope within the window the logs cover._

## Unneeded supervision: "proceed" after a turn that asked or announced

_Skipped: no agent turns in scope within the window the logs cover._

## Context bloat: tokens carried before any work

_Nothing to report._


| Instruction file | Bytes | Loaded by | When | @imports | Total bytes (≈ tokens) |
|---|---|---|---|---|---|
| react/CLAUDE.md | 359 | Claude Code | session start | none | 359 (≈ 89) |
| react/compiler/CLAUDE.md | 10,343 | Claude Code | in that directory | none | 10,343 (≈ 2,585) |

Tokens are estimated at 4 bytes a token. "In that directory": nested files load only when the agent works there, and Cursor rules without `alwaysApply: true` load on demand.

## Safeguard health from CI history

- **[high, confirmed] react/react: 3 `pull_request_target` workflows can't start: GitHub refused 98+ runs in the last 7 days**
  - `(Compiler) Discord Notify` (4), `(Runtime) Discord Notify` (52), `(Shared) Label Core Team PRs` (42); newest 2026-12-06; each one's newest run ended in startup_failure too
  - newest refused run: https://github.com/react/react/actions/runs/47610827270
  - no matching issue found: no open issue or PR, and none opened since 2026-10-07, matched "pull_request_target", "startup_failure", "Compiler) Discord Notify"; it may still be tracked under other words, so check before reporting it
  - Confidence: confirmed (GitHub Actions runs with status startup_failure, any event)
  - How to verify it yourself: `gh run list -R react/react -s startup_failure -e pull_request_target -L 50`
  - Recommended intervention: Open the newest refused run: GitHub's annotation says why (an invalid workflow file, a permission a job asks for that its caller doesn't grant, or `pull_request_target` blocked without an Actions event policy since 2026-12-02). Until it is fixed, this workflow does nothing.
- **[high, confirmed] react/react: `(DevTools) Regression Tests` has failed every run for 299 days**
  - 91 red runs in a row since 2026-02-10 (last green 2026-02-10)
  - failing job(s) in the newest red run: Run DevTools e2e tests for versions (16.0), Run DevTools tests for versions (16.0), Run DevTools tests for versions (16.8), Run DevTools e2e tests for versions (17.0), Run DevTools e2e tests for versions (16.5)
  - first error in it: "Error: Cannot find module 'child-process-promise'"
  - no matching issue found: no open issue or PR, and none opened since 2026-01-11, matched "DevTools) Regression Tests", "devtools_regression_tests", "Run DevTools e2e tests for versions"; it may still be tracked under other words, so check before reporting it
  - Confidence: confirmed (GitHub Actions run history on main)
  - How to verify it yourself: `gh run list -R react/react -w "(DevTools) Regression Tests" -b main -L 20`
  - Recommended intervention: Triage it this week: fix it, acknowledge the known failures with an expiry date so new ones still fail, or delete it. A check that is always red hides every real alarm it raises.

**react/react** (2359 runs across 23 workflows)

| Workflow | Runs read | On main | Green | Red | Red, last 30 d | Last green | Longest red streak |
|---|---|---|---|---|---|---|---|
| (Compiler) Discord Notify | 100 | 0 | 0 | 0 | n/a | none on record | none |
| (Compiler) Playground | 116 | 37 | 36 | 1 | 1/37 | 2026-12-04 | 1 runs, 4 d |
| (Compiler) Publish Prereleases Nightly | 65 | 65 | 65 | 0 | 0/21 | 2026-12-04 | none |
| (Compiler) TypeScript | 116 | 37 | 37 | 0 | 0/37 | 2026-12-04 | none |
| (DevTools) Discord Notify | 100 | 0 | 0 | 0 | n/a | none on record | none |
| (DevTools) Publish react-devtools-cdt-mcp | 4 | 4 | 3 | 1 | n/a | 2026-09-09 | 1 runs, 0 d |
| (DevTools) Regression Tests | 91 | 91 | 0 | 91 | 30/30 | 2026-02-10 | 91 runs, 90 d |
| (Runtime) Build and Test | 100 | 0 | 0 | 0 | n/a | 2026-12-04 | none |
| (Runtime) Commit Artifacts for Meta WWW and fbsource V2 | 100 | 100 | 87 | 13 | 4/38 | 2026-12-04 | 2 runs, 0 d |
| (Runtime) Discord Notify | 100 | 0 | 0 | 0 | n/a | none on record | none |
| (Runtime) ESLint Plugin E2E | 100 | 0 | 0 | 0 | n/a | 2026-12-04 | none |
| (Runtime) Fuzz tests | 200 | 200 | 200 | 0 | 0/200 | 2026-12-06 | none |
| (Runtime) Release From CI | 77 | 71 | 66 | 5 | 0/21 | 2026-12-04 | 3 runs, 3 d |
| (Runtime) Sizebot Comment | 200 | 0 | 0 | 0 | n/a | none on record | none |
| (Shared) Cleanup Merged Branch Caches | 100 | 0 | 0 | 0 | n/a | none on record | none |
| (Shared) Cleanup Stale Branch Caches | 122 | 122 | 122 | 0 | 0/120 | 2026-12-06 | none |
| (Shared) Label Core Team PRs | 100 | 0 | 0 | 0 | n/a | none on record | none |
| (Shared) Lint | 100 | 0 | 0 | 0 | n/a | 2026-12-04 | none |
| (Shared) Manage stale issues and PRs | 200 | 200 | 200 | 0 | 0/200 | 2026-12-06 | none |
| Copilot | 2 | 1 | 1 | 0 | n/a | 2026-09-25 | none |
| Dependabot Updates | 148 | 148 | 45 | 103 | 44/64 | 2026-12-05 | 2 runs, 7 d |
| NPMscan | 2 | 0 | 0 | 0 | n/a | none on record | none |
| React Compiler (Rust) | 116 | 37 | 37 | 0 | 0/37 | 2026-12-04 | none |

Streaks, flakiness and "last green" count only runs on main (pushes, schedules, manual and merge-queue runs): a contributor's red pull request is not a broken safeguard. Runs that GitHub refused to start are counted on every event.
`workflow_run` runs chained from pull requests (several per main commit), not judged: (Runtime) Sizebot Comment.
Busy workflows whose last 30 days on main were read only in part (at most 200 extra default-branch runs per workflow): (Runtime) Fuzz tests, (Shared) Manage stale issues and PRs.
Not judged, no main runs in the window (pull-request, comment or other-branch runs only): (Compiler) Discord Notify, (DevTools) Discord Notify, (Runtime) Build and Test, (Runtime) Discord Notify, (Runtime) ESLint Plugin E2E, (Runtime) Sizebot Comment, (Shared) Cleanup Merged Branch Caches, (Shared) Label Core Team PRs, (Shared) Lint, NPMscan.

Red on the newest main commit (not required): Dependabot.


## Regression signal: SZZ fix→cause links (upper bound)

- **[low, suspected] github.com/react/react: 1 fixes trace back to changes made in the same window (upper bound 1% of changes)**
  - 1 of 9 fix commits change lines written by an earlier commit in the window, out of 153 commits on origin/main
  - if 45–55% of candidates are real (as in the one codebase where pairs were hand-checked), about 0%–0% of changes needed a fix (an estimate)
  - 1 of 1 were fixed within a day (often an agent repairing its own work in the same session)
  - #38270 "Fix useDeferredValue regressions from #38266 (#38270)" ← #38266 "Fix uDV: Re-render while in "initial" state (#382…"
  - Confidence: suspected (an upper-bound heuristic (SZZ): candidate pairs, not confirmed regressions; refactors and code that was always wrong are counted too)
  - How to verify it yourself: read a pair: `git -C /private/tmp/honto-ex/react show 1cd5eb8e0e` then `git -C /private/tmp/honto-ex/react show 976e87ce22`
  - Recommended intervention: Have one person read 20 of the pairs and mark each real or not before building anything; the real ones show which check (intent, stub fidelity, real data) would have caught them.

| Repo | Commits on default branch | Fix commits | Fixes linked to an earlier in-window commit | Candidate rate (upper bound) | Median latency | Same day |
|---|---|---|---|---|---|---|
| github.com/react/react | 153 | 9 | 1 | 1% | 0.2 d | 1 of 1 |

A fix is a default-branch commit whose subject (or PR title) starts with fix/hotfix/bugfix. Its deleted or modified lines in non-test files are blamed; earlier commits in the window are candidates. SZZ over-counts (refactors, code that was always wrong) and misses fixes not titled "fix".
- github.com/react/react: read `origin/main` as it is locally, newest commit 2026-12-04 16:17 UTC (the audit never fetches).

## Unfinished work: stale open PRs and closed-unmerged PRs

- **[low, confirmed] react/react: 671 open PRs older than 14 days hold 268,840 changed lines**
  - median age 78 days; largest: #38314 (20,296 lines), #35607 (19,583 lines), #35298 (17,272 lines)
  - Confidence: confirmed (GitHub PR list)
  - How to verify it yourself: `gh pr list -R react/react --state open --search "created:<2026-11-22" -L 50`
  - Recommended intervention: One 30-minute triage: merge, close, or write down who it waits on. Close anything nobody can name an owner for.
- **[low, confirmed] react/react: 204 PRs closed without merging in the window (422,454 lines)**
  - largest: #37650 (345,492 lines), #38610 (10,920 lines), #37947 (7,334 lines)
  - Confidence: confirmed (GitHub PR list)
  - How to verify it yourself: `gh pr list -R react/react --state closed --search "is:unmerged closed:>=2026-09-07" -L 50`
  - Recommended intervention: Skim the largest few: duplicated or superseded work is cheap to spot now and points at a coordination gap (two sessions on one task). Release PRs and bot auto-closes are counted too; skip those.

**react/react**: 818 open PRs, 671 older than 14 days (268,840 lines changed); 204 closed without merging in the window (422,454 lines).

| PR | Age | Lines | Draft | Author | Title |
|---|---|---|---|---|---|
| #38314 | 17 d | 20,296 | yes | acdlite | [Flight] Run @gaearon's Flight fuzz tests on the tee stack |
| #35607 | 317 d | 19,583 |  | josephsavona | [compiler][wip] Support `finally` clauses |
| #35298 | 365 d | 17,272 |  | josephsavona | [compiler] Improve impurity/ref validation |
| #37930 | 46 d | 13,385 |  | gaearon | [Experiment] Flight Result as a map of Server Component exp… |
| #35596 | 318 d | 12,251 |  | josephsavona | [commit] Fix for nested optional chaining within other valu… |
| #35573 | 319 d | 10,342 |  | josephsavona | [compiler] Fix invariant error for optional chaining in try… |
| #35473 | 330 d | 5,550 |  | SyMind | Implement react-server-dom-rspack |
| #33152 | 577 d | 5,495 | yes | hi-ogawa | feat: add react-server-dom-vite |
| #34246 | 472 d | 5,189 |  | josephsavona | [compiler] Improve hook validation diagnostics |
| #37800 | 58 d | 4,689 |  | sexyHuang | [DevTools] Keep component inspection responsive while resol… |


## Cost of this run

- Runtime: 198 s (git 1 s, github 179 s, tracking search 17 s).
- GitHub API calls: 132 (react/react 132), all read-only, plus 2 free `rate_limit` reads.
- GitHub rate-limit budget used: core 143 of 5,000 per hour (4,145 left); graphql 43 of 5,000 per hour (4,779 left). Other tools sharing your `gh` login during the run are counted too; the budget resets hourly.
- LLM calls: none. Every number here is computed locally from git, your agent logs and the GitHub API, so the audit costs no tokens.

## Evidence sources

| Source | Status | Detail |
|---|---|---|
| Claude Code session logs | skipped | --no-sessions |
| git: github.com/react/react | found | /private/tmp/honto-ex/react `origin/main`, 153 commits in window, 9 fix commits |
| GitHub: react/react | found | 2359 Actions runs, 1022 PRs, 40 job logs sampled, 126 read-only API calls |

## Limits

- Claude Code deletes session logs after 30 days by default (`cleanupPeriodDays`), so session diagnostics cover at most that long, whatever `--days` says. The window actually covered is printed in each section.
- Only Claude Code session logs are read. Codex, Cursor, Copilot and Gemini CLI sessions are not, though their instruction files are.
- Cut-offs are inferred: the log has no marker when the process dies, only a turn that never ended. A human redirecting a running agent from outside Claude Code (for example from a wrapper app) can look the same.
- Turns that failed before reaching the model leave nothing in Claude Code's logs. Messages sent by another agent session or a script look like human messages.
- Supervision and turn-ending classes are regex proxies over English text, not judgements. Read the examples before acting.
- SZZ candidates are an upper bound: where pairs were hand-checked, 45–55% were real regressions. Fixes not titled "fix" are missed.
- CI: the newest 100 runs per workflow in the window (more pages only while a red streak is unbounded, up to 1,000), plus up to 200 default-branch runs of the last 30 days when pull-request runs crowd them out. Red streaks and flakiness count only default-branch runs (pushes, schedules, manual and merge-queue runs), never pull requests; runs GitHub refused to start (`startup_failure`) count on every event. A `workflow_run` run chained from a pull request carries the default branch's name and is counted as a default-branch run. Skip detection reads logs from the newest green run (at most 6 jobs per workflow, 40 per repo), confirms a hit on two older runs, and is reported as low: it was wrong or by design in every case checked so far. A repo mirrored from elsewhere may not treat its public CI as a safeguard.
- "Already tracked" comes from at most 3 GitHub searches of the repo's issues and PRs per high finding (workflow name, file name, failing job). A tracker that uses other words is missed, and a match is a pointer to read, not proof that it is the same problem.
- Git is read as it is locally (never fetched): a stale clone gives stale numbers. The newest commit date is shown.
