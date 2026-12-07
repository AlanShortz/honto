"""Pick experiment tasks from a repository's recently merged pull requests that came with tests.

A task is a merged PR: the agent starts at the PR's base (the first parent of its merge or squash commit) and gets the
PR's title and description as its ask. The hidden grade is the PR's own test files, as merged. Local git reads only;
PR descriptions come from an optional `gh pr list --json ...` file the caller made (the selector never calls the
network). Selection is mechanical and seeded, so it can be written down before anyone looks at an outcome.

Squash merges ("Title (#12)") and merge commits ("Merge pull request #12 from ...") are recognised. Rebase merges and
direct pushes are skipped: their base is not one commit.
"""
import hashlib
import json
import re
from collections import Counter
from datetime import datetime, timezone

from honto.experiments.gitutil import exists_at, git, numstat

# The PR's test area: files the hidden grade restores from the merge (test files, conftest, fixtures under tests/).
TEST_AREA = (r"(^|/)(tests?|__tests__|specs?|testing)/|(^|/)test_[^/]*\.py$|_test\.(py|go)$|"
             r"\.(test|spec)\.[cm]?[jt]sx?$|(^|/)conftest\.py$|(^|/)src/test/")
# Files a test runner takes as an argument ({tests} in the test command).
RUNNABLE_TEST = (r"(^|/)test_[^/]*\.py$|[^/]_test\.(py|go)$|\.(test|spec)\.[cm]?[jt]sx?$|(^|/)[^/]*Tests?\.(java|kt)$|"
                 r"_spec\.rb$|(^|/)test_[^/]*\.rb$")
CODE = r"\.(py|pyi|js|jsx|mjs|cjs|ts|tsx|go|rs|java|kt|kts|rb|php|cs|swift|scala|c|cc|cpp|h|hpp)$"
# A PR touching these is left out: schema changes, CI, lock files, vendored or generated code.
EXCLUDE = (r"(^|/)migrations?/|(^|/)\.github/|(^|/)vendor/|(^|/)generated/|\.pb\.[a-z]+$|_pb2\.py$|(^|/)dist/|"
           r"(package-lock\.json|yarn\.lock|pnpm-lock\.yaml|poetry\.lock|uv\.lock|Cargo\.lock|go\.sum)$")
# Security-sensitive work stays out of experiments by default (matched on the title and on source paths).
SENSITIVE = (r"auth|oauth|token|secret|passw|credential|permission|login|session|jwt|api[-_]?key|encrypt|decrypt|"
             r"crypto|pii|gdpr|payment|billing")
FIX = re.compile(r"^\s*(fix|bug|hotfix|patch)\b|\bfix(es|ed)?\b|\bbug\b", re.I)
SQUASH = re.compile(r"^(?P<title>.*\S)\s+\(#(?P<pr>\d+)\)\s*$")
MERGE = re.compile(r"^Merge pull request #(?P<pr>\d+) from ")
REVERT = re.compile(r"^\s*revert\b", re.I)

HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)
CLOSING_LINE = re.compile(r"^\s*(fix(es|ed)?|close[sd]?|resolve[sd]?|refs?|see)\s*:?\s*#\d+[\s,.]*$", re.I | re.M)
GH_LINK = re.compile(r"https?://github\.com/[^\s)]+/(pull|issues|commit|compare)/[^\s)]+", re.I)
REF = re.compile(r"(?<![\w&/])(?:[\w.-]+/[\w.-]+)?#\d+\b")
# A description that explains the change (not the need) leaks the fix into the ask.
DESCRIBES_FIX = re.compile(r"^#+\s*(changes|solution|implementation|approach|the fix|how)\b|\bthe fix\b|"
                           r"\bthis (pr|change|patch) (adds|changes|replaces|fixes|updates|uses)\b|\binstead of\b",
                           re.I | re.M)
CODEY = re.compile(r"```|^@@ |^diff --git", re.M)

DEFAULTS = {"days": 90, "max": 12, "seed": 1, "heldout_fraction": 0.0, "max_source_lines": 400, "max_test_files": 6}


def _h(*parts):
    return hashlib.sha256(":".join(str(p) for p in parts).encode()).hexdigest()


def first_parent_commits(repo, until, days, now=None):
    """[(sha, [parents], committer_iso, subject, body)] newest first, on the first parent, within `days`."""
    now = now or datetime.now(timezone.utc)
    since = datetime.fromtimestamp(now.timestamp() - days * 86400, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    raw = git(repo, "log", "--first-parent", f"--since={since}", "--format=%H%x1f%P%x1f%cI%x1f%s%x1f%b%x1e", until)
    rows = []
    for rec in raw.split("\x1e"):
        rec = rec.strip("\n")
        if rec:
            sha, parents, cdate, subject, body = rec.split("\x1f")
            rows.append((sha, parents.split(), cdate, subject, body))
    return rows


def pr_of(commit, prs_by_merge):
    """(pr number, title, body) for a merged-PR commit, or None. gh's PR data wins over the commit message."""
    sha, parents, _cdate, subject, body = commit
    m, s = MERGE.match(subject), SQUASH.match(subject)
    if len(parents) > 1 and m:
        lines = body.strip().splitlines() or [""]
        pr, title, desc = int(m.group("pr")), lines[0], "\n".join(lines[1:])
    elif len(parents) == 1 and s:
        pr, title, desc = int(s.group("pr")), s.group("title"), body
    else:
        return None
    known = prs_by_merge.get(sha)
    if known:
        pr, title, desc = int(known["number"]), known.get("title") or title, known.get("body") or ""
    return pr, title.strip(), desc.strip()


def make_ask(title, body, hidden):
    """The agent's ask: the PR's title and description, minus links back to the PR and template comments.
    Returns (ask, warnings). Warnings are for the human who must read every ask for leaks before registering it."""
    warnings = []
    text = HTML_COMMENT.sub("", body or "")
    stripped = CLOSING_LINE.sub("", text)
    stripped = GH_LINK.sub("[link removed]", stripped)
    stripped = REF.sub("[ref removed]", stripped)
    t = REF.sub("[ref removed]", title)
    if stripped != text or t != title:
        warnings.append("links or #refs removed: check the ask still reads well")
    ask = (t + "\n\n" + re.sub(r"\n{3,}", "\n\n", stripped).strip()).strip()
    for p in hidden:
        base = p.rsplit("/", 1)[-1]
        if base in ask:
            warnings.append(f"names a hidden test file ({base})")
    if DESCRIBES_FIX.search(ask):
        warnings.append("describes the change: rewrite it as the symptom or the need")
    if CODEY.search(ask):
        warnings.append("contains code or a diff: make sure it states the need, not the fix")
    if len(ask) < 80:
        warnings.append("short ask: write a fuller one from the issue (the symptom or need, never the fix)")
    return ask, warnings


def classify(repo, commit, prs_by_merge, rx, limits):
    """(reason, task): reason is None when the commit becomes a candidate task."""
    found = pr_of(commit, prs_by_merge)
    if not found:
        return "not_a_pr_merge", None
    pr, title, body = found
    sha, parents = commit[0], commit[1]
    base = parents[0]
    if REVERT.match(title) or REVERT.match(commit[3]):
        return "revert", None
    files = numstat(repo, base, sha)
    paths = [p for p, _a, _r in files]
    test_area = [p for p in paths if rx["test_area"].search(p)]
    source = [(p, a + r) for p, a, r in files if rx["code"].search(p) and p not in test_area]
    if any(rx["exclude"].search(p) for p in paths):
        return "excluded_path", None
    if rx["sensitive"].search(title) or any(rx["sensitive"].search(p) for p, _n in source):
        return "sensitive", None
    present = [p for p in test_area if exists_at(repo, sha, p)]
    runnable = [p for p in present if rx["runnable"].search(p)]
    if not runnable:
        return "no_test", None
    if not source:
        return "test_only", None
    if sum(n for _p, n in source) > limits["max_source_lines"]:
        return "too_large", None
    if len(runnable) > limits["max_test_files"]:
        return "too_many_tests", None
    ask, warnings = make_ask(title, body, present)
    return None, {
        "id": f"pr{pr}", "pr": pr, "kind": "fix" if FIX.search(title) else "feature",
        "base": base, "merge": sha, "merged_at": commit[2], "ask": ask, "ask_warnings": warnings,
        "hidden_tests": runnable, "hidden_files": present,
        "deleted_tests": [p for p in test_area if p not in present],
        "source_files": len(source), "source_lines": sum(n for _p, n in source),
    }


def pick(cands, n, seed):
    """Seeded and stratified: alternate fixes and features (each in seeded order) until n are taken."""
    fixes = sorted((c for c in cands if c["kind"] == "fix"), key=lambda c: _h(seed, c["merge"]))
    feats = sorted((c for c in cands if c["kind"] == "feature"), key=lambda c: _h(seed, c["merge"]))
    out = []
    while len(out) < n and (fixes or feats):
        for lst in (fixes, feats):
            if lst and len(out) < n:
                out.append(lst.pop(0))
    return out


def assign_splits(tasks, fraction, seed):
    k = int(round(len(tasks) * fraction))
    held = {t["merge"] for t in sorted(tasks, key=lambda t: _h(seed, "split", t["merge"]))[:k]}
    for t in tasks:
        t["split"] = "heldout" if t["merge"] in held else "dev"
    return tasks


def compile_rx(test_area=None, runnable=None, code=None, exclude=None, sensitive=None):
    return {"test_area": re.compile(test_area or TEST_AREA), "runnable": re.compile(runnable or RUNNABLE_TEST),
            "code": re.compile(code or CODE), "exclude": re.compile(exclude or EXCLUDE),
            "sensitive": re.compile(sensitive or SENSITIVE, re.I)}


def select(repo, until="HEAD", prs=None, days=90, n=12, seed=1, heldout_fraction=0.0, max_source_lines=400,
           max_test_files=6, rx=None, now=None):
    """The tasks file (a dict): parameters, counts per reason, and the chosen tasks in a stable order."""
    rx = rx or compile_rx()
    by_merge = {(p.get("mergeCommit") or {}).get("oid"): p for p in (prs or []) if p.get("mergeCommit")}
    limits = {"max_source_lines": max_source_lines, "max_test_files": max_test_files}
    reasons, cands = Counter(), []
    for c in first_parent_commits(repo, until, days, now):
        reason, task = classify(repo, c, by_merge, rx, limits)
        reasons[reason or "candidate"] += 1
        if task:
            cands.append(task)
    chosen = assign_splits(pick(cands, n, seed), heldout_fraction, seed)
    chosen.sort(key=lambda t: (t["split"] != "dev", t["merged_at"]))
    return {
        "schema_version": 1,
        "head": git(repo, "rev-parse", until).strip(),
        "params": {"days": days, "max": n, "seed": seed, "heldout_fraction": heldout_fraction,
                   "max_source_lines": max_source_lines, "max_test_files": max_test_files,
                   "patterns": {k: v.pattern for k, v in rx.items()}, "pr_descriptions": bool(by_merge)},
        "counts": dict(sorted(reasons.items())),
        "tasks": chosen,
    }


def load_prs(path):
    """`gh pr list --state merged --json number,title,body,mergeCommit --limit 300` output."""
    with open(path) as fh:
        data = json.load(fh)
    if not isinstance(data, list):
        raise ValueError(f"{path}: expected a JSON list from `gh pr list --json`")
    return data
