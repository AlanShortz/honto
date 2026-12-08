# Experiments: a bounded A/B test of your agent setup, on your own PRs (experimental, milestone 1)

> **Withdrawn (2026-12-08).** The reusable experiment workflow has been removed. An independent security
> review found that code run by the experiment agent could reach the runner's privileges: it could replace
> binaries the runner later executes, and read root-readable files through a symlink. In a partner's CI, that
> could expose tokens and let the agent alter its own grade. Do not run earlier copies of `experiment.yml`. The
> library code stays for local, offline use (selection and grading, no agents). The workflow returns only after
> the fix passes an independent review.


`honto audit` tells you what might be wrong with an agent setup. An experiment tells you whether a change to it
helps, on your own code, before you adopt it. A typical question: **"does our CLAUDE.md variant X do as well as Y
on our recently merged PRs?"**

Everything runs in **your** GitHub Actions, under **your** model account. Honto never receives code, diffs,
transcripts or results. The harness is this repository's Python package (standard library only, no model or
network calls of its own) and one reusable workflow, `.github/workflows/experiment.yml`.

**Status: milestone 1, not yet run end to end with a real agent.** The selector, calibration, grader, isolation
checks, spec and report are unit-tested and were run locally against a public repository (see "What has been
verified"). The workflow passes `actionlint`, but no agent job has run yet. Read "Limits" before you rely on a result.

## How it works

1. **Tasks from your history.** `select` takes merged PRs from the last N days that came with tests. A task is the
   PR's base commit plus its title and description, which become the agent's ask. Its **hidden grade** is the PR's
   own test files as merged. Squash merges and merge commits are recognised; rebase merges are skipped. PRs touching
   migrations, CI, lock files or generated code are left out, and so are security-sensitive ones (auth, tokens,
   payments, …). The pick is seeded, alternates bug fixes and features, and can hold out a share for later.
2. **A human reads every ask.** A PR description often describes the fix. `select` removes links and `#refs` back
   to the PR, and flags asks that name a hidden test file, contain code or are too short. **You** decide what the
   ask says: the symptom or need, never the fix. Budget about 10 minutes per task.
3. **Calibration.** A task counts only if its hidden tests **fail at base and pass at merge**. Otherwise it can't
   tell a fix from no change. `calibrate` checks this; the spec refuses uncalibrated tasks.
4. **Arms.** Every arm is an overlay on the same control: files to replace or delete (CLAUDE.md, AGENTS.md,
   `.claude/settings.json`, …), a model, or extra agent flags. Everything else is held equal: the agent CLI version,
   the prompt, the turn and time caps, the tasks and the repeats.
5. **Runs.** Each task × arm × repeat is one agent job. The repository is pinned at the task's base with all later
   history and every remote deleted. The arm is applied as one commit. The agent runs headless as an unprivileged
   user who holds only the model token. Its diff since that commit (without the arm's own files) is collected.
6. **Grading.** In a separate job with no secrets: base + the agent's diff, then the PR's test files restored from
   the merge (overwriting any edit the agent made to them). Then **your test command** runs. Exit 0 is a pass. A diff
   that touched other tests or test configuration is counted and shown in the report.
7. **Optional judge.** Your own command, with your own key, scores blinded diffs as text. It is uncalibrated:
   reported, never used for the decision.
8. **Report.** The pre-registered decision rule is applied to a bootstrap interval of the paired per-task
   difference in pass rate, not to a point estimate. "Not shown" is a real outcome: too few tasks to tell.

## Quick start

### 1. Pick tasks (locally, on your clone)

```sh
pip install "git+https://github.com/AlanShortz/honto@<sha>"     # or run from a checkout: python3 -m honto.experiments
gh pr list --state merged --limit 300 --json number,title,body,mergeCommit > prs.json   # optional: full descriptions
python3 -m honto.experiments select --repo . --prs-json prs.json --days 90 --max 12 --seed 1 \
    --out experiments/claude-md/tasks.json
```

Without `--prs-json`, the ask is the merge or squash commit's message. Open `tasks.json` and rewrite every `ask`
that leaks the fix (check `ask_warnings` first). Patterns are flags (`--test-area`, `--runnable`, `--exclude`,
`--sensitive`); the defaults cover Python, JS/TS, Go, Java/Kotlin and Ruby layouts.

### 2. Calibrate

Locally, if your tests run on your machine:

```sh
python3 -m honto.experiments calibrate --repo . --tasks experiments/claude-md/tasks.json \
    --test-command 'python -m pytest -q {tests}' --write --drop
```

`{tests}` becomes the hidden test files, shell-quoted. Leave it out to run your whole command (`make test`). This
runs your repository's tests at old commits, so run it in a clean checkout. Or calibrate in CI: run the workflow
with `mode: calibrate` (no agent, no model token), download the `calibrate-*` artifacts, and then:

```sh
python3 -m honto.experiments calibrate --tasks experiments/claude-md/tasks.json --from-results <artifacts> --write --drop
```

### 3. Write the spec and register it

Put the arm files next to the spec, compute the tasks file's hash (`shasum -a 256 tasks.json`), and commit both to
your default branch **before any run**. The commit is the pre-registration: the report records the spec's hash and
commit time. Any change after a result is a new `version`.

<!-- example-spec -->
```json
{
  "schema_version": 1,
  "id": "claude-md-short",
  "version": 1,
  "created": "2026-12-07",
  "question": "Does the short CLAUDE.md do as well as the current one on our recent PRs?",
  "hypothesis": "The short file loses no more than 10 points of hidden-test passes, and costs less per task.",
  "competing_explanations": ["Too few tasks to tell a 10-point loss from noise.",
                             "The hidden tests reward the merged PR's design, not any correct fix."],
  "tasks": {"file": "tasks.json", "sha256": "<sha256 of tasks.json>", "splits": ["dev"]},
  "repository": {"setup_command": "python -m pip install --user -e '.[test]'",
                 "test_command": "python -m pytest -q {tests}", "test_timeout_minutes": 15, "python_version": "3.12"},
  "agent": {"provider": "claude-code", "version": "<pinned Claude Code version>", "model": "<model id>",
            "token_env": "CLAUDE_CODE_OAUTH_TOKEN", "max_turns": 100, "timeout_minutes": 45},
  "arms": [
    {"id": "control", "label": "CLAUDE.md as on main"},
    {"id": "short", "label": "The short CLAUDE.md", "files": {"CLAUDE.md": "arms/short/CLAUDE.md"}}
  ],
  "repeats": 2,
  "budget": {"max_agent_runs": 48, "max_parallel": 2, "stop_after_usage_limits": 2},
  "decision_rule": {"baseline": "control", "metric": "hidden_pass", "test": "non_inferiority", "margin": 0.1,
                    "confidence": 0.9, "bootstrap": {"resamples": 10000, "seed": 1},
                    "missing_runs": "exclude", "within_kinds": false}
}
```

Check it: `python3 -m honto.experiments check --spec experiments/claude-md/spec.json`.

| Field | Meaning |
|---|---|
| `tasks.sha256` | The tasks file's hash. A mismatch stops the run: the tasks changed after registration. |
| `tasks.splits` | `dev`, then `heldout` once, after the decision on `dev` (select with `--heldout-fraction`). |
| `repository.setup_command` | Runs as the unprivileged user before the agent and before grading. Install into `~/.local` (`pip install --user`) or inside the repo's ignored paths. |
| `repository.test_command` | Any shell command; `{tests}` is the hidden test files. Exit 0 = pass. |
| `agent.version` | The agent CLI's version, pinned (not `latest`): the same for every arm. |
| `agent.token_env` | Which variable holds the model token: `CLAUDE_CODE_OAUTH_TOKEN` (a `claude setup-token` subscription token) or `ANTHROPIC_API_KEY`. |
| `agent.prompt_template` | Optional; must contain `{ask}`. The same for every arm. |
| `arms[].files` / `delete` / `model` / `flags` | The arm's overlay. `flags` are extra CLI arguments as separate items (`["--effort", "high"]`); flags the harness owns (output format, permissions, tools, MCP, extra dirs, sessions) are refused. |
| `repeats` | Runs per task and arm. Use 2 or more: one run per task can swing by noise alone. |
| `budget` | A hard cap on agent runs; at most `max_parallel` at once; stop starting runs after the Nth usage-limit error. |
| `decision_rule.test` | `superiority`: adopt if the lower bound of (arm − baseline) > `margin`. `non_inferiority`: adopt if the lower bound ≥ −`margin`. Either: `worse` if the interval is entirely on the losing side, otherwise `not shown`. |
| `decision_rule.missing_runs` | `exclude` drops errored or ungraded runs (paired by task); `fail` counts them as fails. |
| `decision_rule.within_kinds` | If true, bug fixes and features must each clear the rule too. |
| `judge` | Optional: `{"command": "python3 tools/judge.py"}`. See "Judge". |

### 4. Run it from your repository

```yaml
# .github/workflows/agent-experiment.yml in YOUR repository
name: agent-experiment
on:
  workflow_dispatch:
    inputs:
      mode: { type: choice, options: [check, calibrate, run], default: check }
permissions:
  contents: read
jobs:
  experiment:
    uses: AlanShortz/honto/.github/workflows/experiment.yml@<40-character sha>
    with:
      spec: experiments/claude-md/spec.json
      harness_ref: <the same sha>
      mode: ${{ inputs.mode }}
    secrets:
      model_token: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}
      # judge_key: ${{ secrets.JUDGE_KEY }}
```

Pin the sha; the workflow refuses a branch name. Run `check` first, then `calibrate` if you calibrated locally
without CI, then `run`. The report is in the run's summary and in the `report` artifact (`report.md`,
`results.json`). Artifacts also hold every run's diff, transcript and metrics. They stay in your repository under
your retention settings.

**Cost.** Runs = tasks × arms × repeats; 12 × 2 × 2 = 48 agent runs. On a subscription token this shares your
plan's usage limits with your engineers: schedule it off-hours, keep `max_parallel` at 2, and let the usage-limit
stop do its job. On an API key each run costs what the agent spends; the report shows the CLI's own cost estimate
per arm.

## Security model

| Job | Holds | Runs |
|---|---|---|
| setup | nothing (the checkout uses GITHUB_TOKEN, contents: read) | the spec check and the bundle |
| agent | the model token, in two steps only | the agent, as the unprivileged user `hxagent` |
| grade, calibrate | nothing | agent-written code and your tests, as `hxagent` |
| judge (optional) | your judge key, in one step | your judge command, over blinded diffs as text |
| report | nothing | the analysis |

In the agent job:
- **Only the model token.** The token arrives as `HONTO_MODEL_TOKEN`. `with_token.sh` moves it to the provider's
  one variable with a shell builtin, so it never appears on a command line. `as_agent.sh` resets the environment and
  passes only that variable to the agent user. An **env-secret scan** runs in a step with the same environment as
  the agent step, both as the runner and through the wrapper. It fails the job if any secret-shaped variable other
  than the token is visible: names like `*TOKEN*`, `*SECRET*`, `*_KEY`, values shaped like GitHub, Google, Anthropic,
  OpenAI, AWS or Slack credentials, private keys and JWTs, and runner plumbing such as `ACTIONS_RUNTIME_TOKEN`,
  `GITHUB_TOKEN` and `SSH_AUTH_SOCK`.
- **Credential-free checkout.** Every checkout sets `persist-credentials: false`. `isolate` fails if `.git/config`
  still holds an auth header, credential helper, `sshCommand`, `insteadOf` or userinfo URL, if an ssh-agent runs, or
  if a private key sits in `~/.ssh` or the runner's temp directory.
- **Unprivileged agent user.** `hxagent` has no sudo and its own group. The runner's home is `chmod 700`, so the
  user can't read the job's files, other processes' environments or the bundle. The isolation check fails if
  passwordless sudo works, if the runner's home is readable, if a remote is still configured, or if key material sits
  in the agent's home.
- **No answer in reach.** The repository is pinned at the base. Every ref, remote and reflog is deleted, then
  pruned. The job proves that no commit object outside the base's ancestry survives. The agent job never downloads
  the grade inputs (merge commits and hidden test paths); its inputs hold only each task's base and ask. Claude
  Code's `WebFetch` and `WebSearch` tools are disabled.

## Judge

If the spec has `"judge": {"command": "..."}`, the judge job runs that command from your repository's checkout,
once per task, with:
- `HONTO_JUDGE_INPUT`: a directory with `task.json` (`id`, `ask`) and `diffs/d1.diff`, `d2.diff`, … (one per run,
  labels shuffled, arms unnamed). The label map is uploaded and removed from disk before your command starts.
- `HONTO_JUDGE_OUTPUT`: where to write `{"d1": {"score": 2}, …}` (numbers; your scale).
- `HONTO_JUDGE_KEY`: your `judge_key` secret.

The report shows each arm's mean judge score, marked uncalibrated. It never enters the decision. A judge must be
calibrated on your own tasks before anyone relies on it: known-good and known-bad diffs, and an injection control.

## Providers

Claude Code is the only provider so far. A provider is a class in `honto/experiments/providers.py` with four
members: how to install the CLI, the variables that may hold its model token, its headless command line (with the
flags the harness reserves), and a transcript summariser for metrics. Adding one also means adding its token
variable to the two wrapper scripts, and an install line in the workflow. A unit test keeps the wrappers'
allow-lists equal to the providers'.

## What has been verified

- Unit tests (`python3 -m unittest`), on a synthetic repository with squash and merge-commit PRs. They cover:
  selection and every exclusion reason; ask hygiene; calibration; the grader's positive and negative controls; a
  diff that rewrites a hidden test (overwritten, and reported); a diff that doesn't apply; timeouts; secrets kept
  out of test runs; pin and prune, with a mutation that skips the prune; credential and isolation checks with
  negative controls; the overlay commit and diff collection; spec validation; bundle contents; verdicts; and judge
  blinding. A workflow test checks that every checkout drops credentials, that secrets appear only in the agent
  steps and the judge step, that the isolation check and the agent step share one environment, and that the agent
  job never downloads the grade inputs.
- `actionlint` on the workflow.
- End to end without a model, on 2026-12-07, against a public Python repository with plain `unittest` tests
  (more-itertools, cloned fresh). Everything ran with `python3 -I`, with no package installed and no build hooks:
  - `select` over 120 days: 19 candidates among 52 first-parent commits; 6 picked (seeded), 2 held out.
    Every ask got a warning, mostly "describes the change". This is why a human reads each ask.
  - `calibrate`: 5 of 6 calibrated. The sixth was a docs-only PR, whose tests already pass at base; it was
    correctly rejected.
  - A fake agent ran the agent-side steps for each task (`isolate`, `overlay`, `collect`), then `grade` and `report`.
    The `noop` arm changed nothing and failed 5 of 5. The `oracle` arm applied the merged PR's own diff, committed it
    and passed 5 of 5. The arm's overlay file never reached a diff. After `isolate`, the merge commit was absent
    from the object store every time. `isolate` also refused to run on a laptop with an ssh-agent, as it should.

## Limits (read before relying on a result)

- **No agent has run through this workflow yet.** The first real run should be on a small public or synthetic
  repository, with `repeats: 1` and two tasks.
- **Network egress is not blocked.** The web tools are off and the remote is gone, but an agent with a shell could
  still `curl` a public repository's merged PR. Private repositories are safer, because the agent holds no GitHub
  credential. For public ones, check transcripts for fetches of your own repository.
- **Hidden tests grade one design.** A correct fix with different names can fail the PR's tests. Prefer bug fixes
  whose tests are behavioural, and read the "edited tests or test config" column.
- **One metric decides:** the hidden-test pass rate. Cost, turns and the judge score are reported, not decided on.
- **Linux runners only** for the agent and grade jobs (the wrapper uses `useradd` and `sudo`). Service containers
  (databases) are not supported yet.
- **The asks are your responsibility.** No tool can promise that an ask doesn't leak its fix.
