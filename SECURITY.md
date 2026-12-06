# Security policy

## Reporting a vulnerability

Please report security problems privately, not in a public issue.

- **Preferred:** use GitHub's private vulnerability reporting on this repository: the **Security** tab, then
  **Report a vulnerability**. Only the maintainers can see the report.
- **Alternative contact:** _[maintainer contact to be added before publication]_

Please include the version (`pip show honto`), what you ran, and what you saw. We aim to acknowledge a report
within 7 days. This is an experimental 0.x project maintained by one person, so there is no bug bounty and no
guaranteed fix time; we will tell you what we plan to do and credit you if you wish.

## Supported versions

Only the latest release receives fixes.

## What counts

honto is meant to be read-only and local. Reports we especially want:

- it writes, deletes or changes anything other than its one report file;
- it runs a command, or sends a request, that is not listed in the README or in `honto audit --dry-run-access`;
- it puts something into the report that the README says it never includes (your prompts, code, file contents,
  keys or tokens), or that `--no-excerpts` should have left out;
- it reads a credential, or lets `gh`'s token reach its own process.
