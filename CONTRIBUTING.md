# Contributing

Thanks for helping. honto is experimental and maintained by one person, so please open an issue before a large
change.

## Tests

Standard library only, for the package and the tests:

```sh
python3 -m unittest            # from the repository root; needs git on PATH, no network
```

CI runs the same command on Python 3.9 to 3.13. A change that touches behaviour comes with a test.

## Every diagnostic needs a negative control

A diagnostic that reports a problem must be tested three ways:

1. **Positive case:** evidence with the problem produces the finding.
2. **Negative control:** the closest healthy evidence (the same shape without the problem: a job that skips
   nothing, a streak one day under the threshold, a tracker that does exist) produces no finding, or a lower one.
3. **Mutation check:** if the detection logic is broken, the positive case must fail. `tests/helpers.py` has
   `assert_mutation_kills` for this.

Most past false positives came from a missing negative control, for example telemetry lines ("… not set,
skipping") read as skipped tests. If you fix a false positive or a miss seen on a real repository, quote the
evidence (repo, run or log line) in the test.

## Rules for the tool itself

- Read-only and local. No new write, network call or command without updating the README's access table and
  `honto audit --dry-run-access`.
- No runtime dependencies beyond the Python standard library.
- No LLM calls, telemetry or upload.

## Sign-off (DCO), no CLA

We use the [Developer Certificate of Origin](https://developercertificate.org/) instead of a contributor licence
agreement. Sign off each commit to certify that you wrote it or have the right to submit it under the project's
licence:

```sh
git commit -s
```

This adds a `Signed-off-by: Your Name <you@example.com>` line. Contributions are licensed under Apache-2.0, the
project's licence.
