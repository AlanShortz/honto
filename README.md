# honto

> **Status: 0.1.0, experimental.** The output format, the diagnostics and their thresholds will change. It has been
> evaluated only on public repositories (see [Evaluation](#evaluation)); treat every finding as a lead to check, not a
> verdict.

`honto audit` is a local, read-only command-line tool that looks at an engineering environment where AI coding agents
work, and writes one markdown report of what looks broken: CI checks that have been red for weeks, workflows GitHub
refuses to start, flaky default-branch CI, jobs that "pass" while skipping their work, instruction files that load a
large amount of context into every agent session, agent sessions cut off by limits or errors, and unfinished pull
requests. Each finding comes with its evidence, a confidence, a command to re-check it yourself, and the smallest
change that would address it.

It uses only the Python standard library. It makes no LLM calls, has no telemetry and no upload feature.

## What it reads, writes, executes and transmits

| | Exactly what |
|---|---|
| **Reads** | Local git clones you name with `--repo` (or, with none given, the repos your Claude Code sessions worked in). Claude Code session transcripts under `~/.claude/projects/*/*.jsonl` (main transcripts only, not subagents), and `~/.claude/CLAUDE.md` with its `@imports` only when sessions for the audited repos exist. Agent instruction files on the default branch: `CLAUDE.md`, `CLAUDE.local.md`, `.claude/CLAUDE.md`, `AGENTS.md`, `GEMINI.md`, `.github/copilot-instructions.md`, `.cursorrules`, `.cursor/rules/*`, nested ones, and the files they `@import` (sizes only). |
| **Executes** | `git` (`log`, `diff`, `blame`, `show`, `ls-tree`, `rev-parse`, `symbolic-ref`, `config --get remote.origin.url`); never fetch, commit or write. `gh api -X GET …` and `gh pr list` (read-only); `gh auth token` with its output discarded, only to check that you are logged in. Nothing else. |
| **Transmits** | Only the read-only GitHub API requests above, through your existing `gh` login, for repos whose origin is on github.com. They carry the repo name and query parameters. `--no-github` makes no network calls at all. `honto audit --dry-run-access` prints the full endpoint list. |
| **Writes** | One file: the report (`honto-audit-<date>.md` in the current directory, or `--out`). No cache, config or state. |
| **Does not read** | Other agents' session logs, shell history, environment variables, keys or credentials. `gh` keeps its own token; honto never sees it. |

Before it reads anything it prints what it will read. `--dry-run-access` prints that and exits without reading.

## Install

Requirements: Python 3.9 or newer, `git` 2.31 or newer. Optional: the [GitHub CLI](https://cli.github.com) `gh`,
logged in (`gh auth login`) with read access to the repos you audit; without it, the CI and pull-request diagnostics
are reported as "unknown". Optional: Claude Code session logs; without them, the session diagnostics are skipped.

It is not on PyPI. Install from the repository:

```sh
pipx install git+https://github.com/AlanShortz/honto
# or
uv tool install git+https://github.com/AlanShortz/honto
# or, in a virtualenv
pip install git+https://github.com/AlanShortz/honto
```

To run it once without installing: `uvx --from git+https://github.com/AlanShortz/honto honto audit`.

## Usage

```sh
honto audit --dry-run-access          # what it would read, and with which permissions; reads nothing
honto audit                           # the repos your Claude Code sessions worked in (top 3)
honto audit --repo ~/src/app          # a specific local clone (repeatable)
honto audit --no-excerpts             # a version you can share: no agent text, titles or log lines
```

Other options: `--days 90` (window), `--out report.md`, `--no-github` (no network calls at all), `--no-sessions`
(don't read agent logs), `--max-repos 3`.

Audit an up-to-date clone: it reads the default branch as it is locally and never fetches. A run takes from under a
minute to about 12 minutes on a very busy repository; most of the time is GitHub API calls and `git blame`. On 15
large public repositories it used a median of 146 (at most 323) of the 5,000 GitHub API calls an hour, plus up to 30
issue searches. The report ends with its own cost.

### What the report contains

By default it includes short excerpts, because they make findings checkable: up to 3 examples per kind of an agent's
last words before a "proceed" (140 characters each), usage-limit and API error texts, PR titles, commit subjects, CI
log lines that say a job skipped, the first error line of a failing job, and the titles of issues or PRs that may
already track a finding. It never includes your own prompts, code, file contents, or keys. `--no-excerpts` leaves
every excerpt out; even then the report contains repo names, workflow names, PR numbers, commit ids and local paths,
so read it before you share it.

## Uninstall

```sh
pipx uninstall honto            # or: uv tool uninstall honto, or: pip uninstall honto
rm -f honto-audit-*.md          # the reports, wherever you ran it
```

honto writes nothing else. One quirk outside its control: Apple's `/usr/bin/python3` stores bytecode under
`~/Library/Caches/com.apple.python/`, and `pip uninstall` leaves it there; delete the `honto` folder under that path
if you installed with that interpreter. The installers keep their own download caches (`pip cache remove honto`,
`uv cache clean honto`).

## Confidence: confirmed, suspected, unknown

Every finding carries one of three confidences:

- **confirmed**: reproducible from the evidence shown (run ids, commits, log entries) with the command given in the
  finding. Check it before you act anyway.
- **suspected**: a heuristic that needs a human look before acting (for example, a job that may pass while skipping
  its work, or a fix commit that may trace back to a recent change).
- **unknown**: the evidence was unavailable (no `gh` login, no admin access for branch protection, an API error, a
  repo that doesn't name its fix commits), so the audit can't say. Unknown is never reported as "fine".

Severity (high, medium, low) is separate from confidence. The report opens with up to six top findings, highest
severity first.

For each high finding the audit searches the repo's own issues and PRs by workflow, file or job name. "Already
tracked: #N" was reliable in evaluation. "No matching issue found" means only that a search by name found nothing;
maintainers may still be tracking it under other words.

## Known limitations

- **Only Claude Code session logs are read.** Codex, Cursor, Copilot and Gemini CLI sessions are not, though their
  instruction files are. Claude Code keeps its logs for 30 days by default, which caps the session window.
- **The session-log diagnostics have not been externally evaluated.** Public repositories have no session logs, so
  both evaluations exercised only the CI, pull-request, regression and instruction-file diagnostics.
- **GitHub Actions only.** Jenkins, Buildbot, CircleCI and other CI systems are not read.
- **A check that always ends `cancelled`** (for example, a job that times out into cancellation every day) is not
  counted as red, so it can be missed.
- **`workflow_dispatch` runs made for a pull request** but dispatched on the default branch are judged as
  default-branch runs, which can produce a false "flaky" finding.
- **Very busy repositories:** the open pull-request list (read up to 2,000) can fail with a GitHub server error even
  after retries; the stale-PR diagnostic is then reported as unknown.
- **Tracking search is by name.** It misses trackers that use other words (see above).
- **The regression signal** links fix commits to the changes they fix using commit subjects and `git blame`; it can
  count bulk commits such as translation syncs as fixes. It is a suspected signal only.
- **Misses are not measured exhaustively.** The evaluations' miss counts are lower bounds from a short manual look.
- **The context-size recommendation is a suggestion to test, not a measured result for your codebase.** Run a
  controlled trial on your own tasks before adopting it.
- Developed and run on macOS; the CI workflow runs the tests on Linux. Windows is untested.

## Evaluation

Two pre-registered evaluations on public repositories the audit had not been tuned on. In each, the repository list,
the scoring rubric and five pass/fail bars were fixed before any repository was run. Nothing was posted to any
repository during either evaluation. Details: [docs/EVALUATION.md](docs/EVALUATION.md).

- **Eval-1 (v0, 15 repos): failed.** It failed 2 of the 5 bars. High findings were 7/7 correct (Wilson 95% interval
  65–100%), but high + medium precision was 24/43 (56%, bar 60%), and it produced 3 actionable findings against a bar
  of 5. Its "passes while skipping its work" check was wrong 22 times out of 22.
- **Eval-2 (v1, 15 fresh repos): passed all 5 bars, and a blind independent re-score agreed.** Builder's score: high
  25/25, high + medium 34/36, 19 actionable findings, 0 crashes, median 146 API calls, misses in 2 of 15 repos. The
  re-score, by a separate session that regenerated the reports and labelled every finding before reading the
  builder's labels: high 26/26 (100%, Wilson 87–100%), high + medium 35/37 (94.6%, 82–98.5%), 19 actionable findings
  in 7 repos. The two scorers agreed on which findings are true 36 times out of 36; every disagreement was about
  whether an issue already tracked the problem (overall agreement 80.6%, κ = 0.66).

Caveats, which matter as much as the numbers:

- Both scorers were AI agent sessions, not human maintainers. No maintainer has confirmed or acted on a finding.
- The v0 audit also passed eval-2's bars on eval-2's repos, so that sample was easier than eval-1's.
- One repository (huggingface/transformers) supplied 10 of the 19 actionable findings in the builder's score (8 of 19
  in the re-score). Without it: high + medium 21/23 and 11 actionable findings in 6 repos.
- All 30 repositories are large, well-known projects. Smaller or less mature repositories are untested.
- The "already tracked" marks were right 16 times out of 24, always erring towards "not tracked". After scoring, the
  wording was changed to "no matching issue found", a stale PR's title match to "possibly related, unverified", and
  transient GitHub errors are now retried. Those post-evaluation changes are in this release and have not been
  re-evaluated.

## Experiments (milestone 1, experimental)

> **Withdrawn (2026-12-08).** The reusable experiment workflow has been removed. An independent security
> review found that code run by the experiment agent could reach the runner's privileges: it could replace
> binaries the runner later executes, and read root-readable files through a symlink. In a partner's CI, that
> could expose tokens and let the agent alter its own grade. Do not run earlier copies of `experiment.yml`. The
> library code stays for local, offline use (selection and grading, no agents). The workflow returns only after
> the fix passes an independent review.


After an audit finding, you may want to test a fix before you adopt it: "does our CLAUDE.md variant X do as well
as Y on our recent merged PRs?" `python3 -m honto.experiments` and the reusable workflow
`.github/workflows/experiment.yml` run a bounded A/B experiment **in your own GitHub Actions, under your own model
account**. The pieces:
- tasks from your recently merged PRs that came with tests;
- N arms that overlay instruction files, a model or agent flags;
- grading by the PR's own tests with your test command;
- an optional judge using your own key;
- a pre-registered decision rule on a confidence interval;
- a report.

The package itself still makes no model or network calls: the agent runs in your CI, and nothing reaches Honto.
No agent has run through the workflow yet. See [docs/experiments.md](docs/experiments.md), including its limits.

## Example report

[docs/example-report.md](docs/example-report.md) is an unedited report on a public repository, generated with this
release.

## Contributing, security, license

See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md). Licensed under the
[Apache License 2.0](LICENSE).
