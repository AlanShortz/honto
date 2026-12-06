# Pre-publication checklist (honto 0.1.0)

Staged privately on 2026-12-06. **Do not make this repository public until item 1 is confirmed by the owner.**
Delete this file in the commit that publishes, or keep it as the record; it contains nothing private.

| # | Item | Status |
|---|---|---|
| 1 | Rights and authorship | green: the owner confirmed ownership on 2026-12-06 (see the publication record) |
| 2 | Secret, private-data and employer-name scan | green: 0 secrets; 7 private references found and fixed |
| 3 | Dependency licences, LICENSE, NOTICE | green: no dependencies |
| 4 | Clean install, run, uninstall | green, with one documented macOS quirk |
| 5 | SECURITY.md | green: reports go through GitHub private vulnerability reporting (enabled at publication); no personal contact published (see 5) |
| 6 | CONTRIBUTING.md | green |
| 7 | README.md | green |
| 8 | Example report | green |
| 9 | Tests and CI | green locally on 3.9, 3.13, 3.14; CI workflow added |

## 1. Rights

**Open question for the owner (blocks publication):** honto was developed while working on, and measured against,
the systems of the company the author works for (its repositories, CI and agent sessions were the first test
subject). Before publishing, the author must confirm in writing that **he, not the company, owns this code, or that
the company consents to publishing it under Apache-2.0**. If the company is the owner, change the copyright line in
`NOTICE` and `authors` in `pyproject.toml` accordingly.

Every file, with its origin. "Private dev repo" means the author's private development repository; the PR numbers
are that repository's. Every commit there is authored by Alan Shortz (37 merged through GitHub, 1 direct), each with
a `Co-Authored-By: Claude Opus 5.5` trailer (AI-assisted). No other human author. No third-party code: a search for
copyright, licence, "adapted from", "taken from", Stack Overflow and gist markers found none, and the code uses only
the Python standard library.

| File | Origin |
|---|---|
| `honto/__init__.py`, `__main__.py`, `adapters/__init__.py`, `adapters/claude_code.py` | private dev repo #11; `claude_code.py` docstring edited here (see 2) |
| `honto/adapters/git_repo.py` | private dev repo #11, #29 |
| `honto/adapters/github.py` | private dev repo #11, #21, #29, #31, #33; edited here: the `gh` login check now discards the token (see 7) |
| `honto/audit.py`, `records.py`, `report.py` | private dev repo #11, #21, #29, #31 |
| `honto/diagnostics.py` | private dev repo #11, #21, #29, #31, #32, #33; edited here: the C1 measurement is labelled as one private codebase |
| `tests/__init__.py`, `test_git.py`, `test_sessions.py` | private dev repo #11 |
| `tests/helpers.py`, `test_github.py` | private dev repo #11, #21, #31; fixture names neutralised here (see 2) |
| `tests/test_audit_cli.py` | private dev repo #11, #21, #29 |
| `tests/test_audit_v1.py` | private dev repo #31, #32, #33; docstring path and a fixture name changed here |
| `tests/test_package.py` | private dev repo #29, #31; packaging test updated, token-discard test added here |
| `tests/fixtures/**` | private dev repo #11 (synthetic); two PR titles and a time zone neutralised here |
| `pyproject.toml` | private dev repo #29; rewritten here (licence, readme, classifiers, verifier exclusions removed) |
| `.gitignore` | private dev repo #11, #18; trimmed here |
| `README.md` | new; the install, access and data-handling text is adapted from the private dev repo's `docs/partners/INSTALL.md` (#29) |
| `docs/EVALUATION.md` | new; summarises the two evaluations recorded in the private dev repo (#30, #31, #34) |
| `docs/example-report.md` | new; output of this release on public repository react/react (facts about a public repo, no copied code) |
| `LICENSE` | Apache License 2.0, verbatim from GitHub's licence API (`gh api /licenses/apache-2.0`), sha256 `c95bae1d…efe2c` |
| `NOTICE`, `SECURITY.md`, `CONTRIBUTING.md`, `.github/workflows/ci.yml`, this file | new, written for publication |

Left out on purpose (stay private): the change verifier `honto/verify.py`, `verify_metrics.py`, `verify_pipeline.py`
and their tests and fixtures (an internal research tool that calls an external LLM API; not part of the audit and
not reviewed for publication); all research notes, experiment and policy directories, internal tools and skills,
the evidence ledger, the partner documents, internal CI workflows, and the whole private history. This repository
starts from a single commit.

## 2. Secret, private-data and employer-name scan

Tools: **gitleaks 8.30.1** (`gitleaks dir`, all default rules) on the staged tree and on the source `honto/` and
`tests/` it came from: **no leaks found**. Then a regex sweep of every staged file for: AWS, GitHub, Google, Slack,
Stripe, SendGrid, OpenAI and Anthropic key formats; private keys; JWTs; generic `key/secret/token/password =`
assignments; GCP project ids (including the employer's project id); internal hostnames, private IPs, `*.run.app`,
`cloudfunctions.net`, cluster DNS; email addresses; local user paths; the employer's and its products' names,
internal repo and tool names, customer and store terms; references to private repository paths.

Hits in the source, all fixed before the first commit:

| Hit | Where | Fix |
|---|---|---|
| a vendor secret name from the employer's CI (`…-template-read-key`) and the matching job name | `tests/helpers.py`, `test_github.py`, `test_package.py`, `test_audit_v1.py` | renamed to a neutral `mailer` job and `mailer-template-read-key` |
| two internal feature names as PR titles | `tests/fixtures/gh_pr_lists.json` | "feat: big rewrite", "feat: settings page" |
| the author's local time zone in a limit message | `tests/fixtures/claude_projects/-work-repo-a/s-a.jsonl` | "UTC" |
| "the founder's first message" | `honto/adapters/claude_code.py` docstring | "the user's first message" |
| a private repository path (`phase0/reports/…`) | `tests/test_audit_v1.py` docstring | points to `docs/EVALUATION.md` |
| the private repo's install URL | `docs/partners/INSTALL.md` (not copied) | README uses the public URL |
| a cost measurement taken on the employer's codebase, quoted in the report's context advice | `honto/diagnostics.py` `C1_EVIDENCE` | kept, but now says it is one private codebase, a single data point, not reproducible here (also a README limitation). **The owner should confirm that quoting this unnamed measurement is acceptable.** |

Remaining hits, reviewed and intentional: `example.com` addresses and `git@github.com` URLs in tests; `.local` from
the file name `CLAUDE.local.md`; the author's name in `NOTICE` and `pyproject.toml` and `AlanShortz/honto` install
URLs; "Conductor" (a public product whose log format the parser handles); "grant" in licence text and in generic
advice. No employer, product, customer, store, hostname, project id or email address remains.

## 3. Dependency licences

Runtime dependencies: **none** (`dependencies = []`; standard library only; asserted by
`tests/test_package.py`). External programs it calls: `git` and, optionally, the GitHub CLI `gh`, both installed by
the user and not distributed. Build backend: `hatchling` (MIT), fetched by the installer at build time, not shipped.
Test dependencies: none (`unittest`). CI uses `actions/checkout` and `actions/setup-python` (both MIT).
`LICENSE` (Apache-2.0) and a short `NOTICE` are added; the wheel ships both.

## 4. Clean install, run, uninstall (2026-12-06)

1. Fresh virtualenv on Python 3.9.6 (`/usr/bin/python3`), `pip install /tmp/honto-public`: installed `honto-0.1.0`,
   no dependencies; the wheel holds only `honto/` plus `LICENSE` (the verifier is absent).
2. `honto audit --help`: prints usage. `honto audit --dry-run-access --repo <path>`: prints the access plan, exit 0,
   and wrote no file.
3. Real run: `git clone --shallow-since=2026-08-18 --single-branch --no-tags https://github.com/react/react`
   (73 MB) into `/tmp`, then `honto audit --repo … --days 90 --no-sessions`: exit 0, 198 s, 132 read-only API calls,
   two high findings that match the blind re-score of the same repo earlier that day; hand-checked with `gh`. The
   only file written was the report. The clone was deleted.
4. `pip uninstall -y honto`: `pip freeze` identical before and after, no `honto` script, nothing named honto left in
   the virtualenv, nothing in `~/.honto`, `~/.config/honto` or `~/.cache/honto`.
   **Quirk:** Apple's `/usr/bin/python3` writes bytecode to `~/Library/Caches/com.apple.python/`, which pip does not
   remove. Documented in the README; deleted by hand. The same cycle on Homebrew Python 3.13 left nothing at all.

## 5. SECURITY.md

Reporting through GitHub private vulnerability reporting, plus a placeholder contact the owner must fill (no address
invented). GitHub offers private vulnerability reporting only on public repositories, so it must be switched on
right after the repository is made public (Settings, Code security, Private vulnerability reporting, or
`gh api -X PUT repos/AlanShortz/honto/private-vulnerability-reporting`).

## 6. CONTRIBUTING.md

Covers running the tests, the positive case + negative control + mutation check required for every diagnostic, the
read-only rules, and **DCO sign-off (`git commit -s`) with no CLA**: recommended because it is lightweight for a
one-maintainer project and leaves a per-commit record of the right to contribute.

## 7. README.md

Covers what it does; exactly what it reads, executes, transmits and writes; install, usage and uninstall;
confirmed / suspected / unknown; known limitations; both evaluations with numbers, the independent re-score and its
caveats; and a link to the example report. Version 0.1.0 is marked experimental in the README and in
`pyproject.toml` (description and `Development Status :: 2 - Pre-Alpha`). Not published to PyPI.

While checking the README's claim that honto never sees `gh`'s token, the login check was found to run
`gh auth token` and capture its output (unused, but in memory). It now sends that output to `/dev/null`; a test
asserts it.

## 8. Example report

`docs/example-report.md`: react/react, one of the eval-2 repositories, regenerated with this release (item 4).

## 9. Tests and CI

`python3 -m unittest`: 110 tests, OK on Python 3.9.6 (1 skip: the `tomllib` packaging test needs 3.11+), 3.13.3 and
3.14.7. Negative controls and mutation checks: 21 `assert_mutation_kills` uses and 16 explicitly marked controls,
concentrated in `test_audit_v1.py`, `test_sessions.py`, `test_github.py` and `test_git.py`.
`.github/workflows/ci.yml` runs the tests and a CLI smoke test (`--help`, `--dry-run-access` with no network) on
Ubuntu 24.04 for Python 3.9, 3.10, 3.11, 3.12 and 3.13, with read-only `contents` permission. It is pinned to
24.04 because `ubuntu-latest` (26.04) has no Python 3.9 build: the first private run failed only on that (the other
four versions passed). It runs on every push, so it already runs while the repository is private.


## Publication record (2026-12-06)

- **Rights:** the owner (AlanShortz) confirmed on 2026-12-06 that he owns Honto's code. Item 1 is green.
- **Private-experiment figures:** C1 numbers are removed from the README and the tool until approved for publication.
- **Security:** GitHub private vulnerability reporting is enabled at publication; there is no separate contact.
- Made public as an experimental 0.1.0 release.
