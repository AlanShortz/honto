# Evaluation of `honto audit` on public repositories

Two pre-registered evaluations, both run on 2026-12-06. This page summarises them. The per-finding scoring sheets,
working notes and the 30+ generated reports were kept in the author's private development repository and are not
published here; every repository below is public, so any finding can be re-checked by re-running the audit.

## Method (the same for both)

- **Fixed in advance**, before any candidate was run: the selection rule and repository list, the scoring rubric,
  and five pass/fail bars ("ready" only if all five hold).
- **Command**, identical for every repository: a shallow clone of the default branch (about 110 days), then
  `honto audit --repo <clone> --days 90`. The code under test was frozen at a tag for the whole run.
- **Read-only throughout:** no issue, comment, reaction, pull request or workflow dispatch on any repository.
- **Scoring unit:** every high or medium finding, labelled exactly one of:
  - `true_actionable`: real, current, and something maintainers could act on that they are not visibly acting on;
  - `true_known`: real, but already tracked by an issue or PR that names it, or acknowledged by a maintainer;
  - `true_by_design`: technically correct but intended (`continue-on-error`, a documented canary, …);
  - `false_positive`: the claim is wrong.

  Low findings are counted but not scored.
- **Misses:** up to 10 minutes per repository looking at each workflow's default-branch history for problems the
  audit should have reported. Miss counts are therefore lower bounds.

### The five bars

1. High-finding precision ≥ 80 %, with the Wilson 95 % lower bound ≥ 60 %.
2. At least 5 `true_actionable` high or medium findings across the 15 repositories.
3. High + medium precision ≥ 60 %.
4. No crash; no run over 15 minutes; median API calls ≤ 300 per repository.
5. Misses in at most 5 of the 15 repositories.

## Eval-1: v0, 15 repositories, **not ready**

Repositories: google-gemini/gemini-cli, pydantic/pydantic-ai, astral-sh/uv, charmbracelet/crush, n8n-io/n8n,
curl/curl, django/django, tokio-rs/tokio, neovim/neovim, prometheus/prometheus, mastodon/mastodon, laravel/framework,
jellyfin/jellyfin, lysine-dev/okhttp (formerly square/okhttp), elixir-lang/elixir.

| Bar | Result | |
|---|---|---|
| 1 | high 7/7 = 100 % [64.6, 100] | pass |
| 2 | 3 actionable | **fail** |
| 3 | high + medium 24/43 = 55.8 % [41.1, 69.6] | **fail** |
| 4 | 0 crashes, max 517 s, median 94 API calls | pass |
| 5 | misses in 5 of 15 | pass, at the limit |

What went wrong: the "passes while skipping its work" check was wrong or by design 22 times out of 22 (telemetry
lines such as "… not set, skipping", test names and "0 tests skipped" read as skipped work). Without it, high + medium
precision was 20/21. Misses were structural: flaky default-branch CI, red streaks just under the 14-day threshold,
and workflows GitHub refused to start.

These 15 repositories then became the development set for v1. The fixes are in `tests/test_audit_v1.py`, each with a
positive case, a negative control and a mutation check.

## Eval-2: v1, 15 fresh repositories, **passes all five bars**

Repositories: huggingface/transformers, zed-industries/zed, microsoft/playwright, BerriAI/litellm, denoland/deno,
nodejs/node, python/cpython, ruby/ruby, redis/redis, react/react (formerly facebook/react), discourse/discourse,
nextcloud/server, keycloak/keycloak, tauri-apps/tauri, excalidraw/excalidraw.

The frozen v0 was run on the same 15 repositories as a comparison arm.

| Bar | v1, builder's score | v1, blind re-score | v0 on the same 15 |
|---|---|---|---|
| 1 | high 25/25 = 100 % [86.7, 100] | high 26/26 = 100 % [87.1, 100] | 19/19 |
| 2 | 19 actionable, in 6 repos | 19 actionable, in 7 repos | 12, in 5 repos |
| 3 | high + medium 34/36 = 94.4 % [81.9, 98.5] | 35/37 = 94.6 % [82.3, 98.5] | 67/87 = 77.0 % |
| 4 | 0 crashes, max 698 s, median 146 calls (max 323) | max 674 s, median 146 | max 624 s, median 123 |
| 5 | misses in 2 of 15 | not re-measured | 5 of 15 |

**The re-score.** A separate session, blind to the builder's labels and results, regenerated the reports from the
evaluated tag, labelled every high and medium finding, and only then compared. The scorers agreed on which findings
are true 36 times out of 36. Every disagreement was about whether an issue already tracked the problem (overall label
agreement 80.6 %, Cohen's κ = 0.66). The verdict held under every sensitivity tried, including scoring the four wrong
"may fix" pointers as false positives (high + medium 31/37 = 83.8 %).

### Caveats

- **Both scorers were AI agent sessions**, not human maintainers. No maintainer has confirmed or acted on any finding;
  nothing was posted.
- **Easier sample.** v0 also cleared every bar on these 15 repositories, so they were easier than eval-1's. The fair
  comparison is the two arms on the same repositories, where v1 is better on every measure.
- **One repository carries the actionable count.** huggingface/transformers supplied 10 of the 19 actionable
  findings in the builder's score (8 of 19 in the re-score): always-red GPU and accelerator scheduled CIs. Without
  it: high + medium 21/23 and 11 actionable in 6 repositories (re-score), still above the bars.
- **The miss bar was easier by construction:** v1's flakiness rule uses the same thresholds as the miss definition.
- **Well-known projects only.** Smaller repositories are untested. Session-log diagnostics were not exercised at all.
- **Run-to-run stability was not measured.** In one run a single GitHub 502 removed a repository's only finding.
- **Tracking marks were the weakest part:** right 16 times out of 24, always erring towards "not tracked" when a
  tracker used other words. About half of the true findings were things maintainers already knew.

### Changes after scoring (in 0.1.0, not re-evaluated)

- "not tracked" now reads "no matching issue found", which says what the search actually established;
- a stale PR whose title names a red workflow is "possibly related, unverified" instead of "may fix" (3 of 4 such
  links were wrong);
- transient GitHub errors (5xx, timeouts) are retried.

Known defects found in eval-2 and not yet fixed are listed under "Known limitations" in the README.
