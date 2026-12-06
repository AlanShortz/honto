"""Git adapter: repo identity, default branch, and SZZ fix->cause links. Read-only (log, diff, blame).

Never fetches: the audit reads the default branch as it is locally, and reports how old its newest commit is.
"""
import os
import re
import subprocess
from collections import Counter
from datetime import datetime, timezone
from functools import lru_cache

from honto.records import FixLink, GitHistory

# "fix: x", "fix(scope): x", "Fix x", and a short scope before it: "Cloud capture: fix the restart loop".
FIX = re.compile(r"^(?:[\w./ -]{1,40}:\s*)?(fix|fixes|fixed|hotfix|bugfix)\b", re.I)
MERGE_PR = re.compile(r"^Merge pull request #(\d+) from ")
PR_SUFFIX = re.compile(r"\(#(\d+)\)\s*$")
# Lines in these files are not "the cause" of a bug: tests, docs, lockfiles, snapshots, data.
SKIP_PATH = re.compile(
    r"(\.spec\.|\.test\.|_test\.(go|py|rb)$|(^|/)test_[^/]*\.py$|\.e2e-spec\.|\.dom-spec\.|(^|/)(e2e|tests?|__tests__)/|"
    r"\.md$|\.lock$|lock\.ya?ml$|-lock\.json$|\.snap$|\.json$|\.svg$|\.csv$)")
MAX_HUNK = 300          # a hunk deleting more lines than this is a move or rewrite, not a targeted fix
MAX_FIXES = 300         # blame cost cap per repo; the report says when it was hit


def git(path, *args, check=True):
    r = subprocess.run(["git", "-C", path, *args], capture_output=True, text=True, errors="replace")
    if check and r.returncode != 0:
        raise subprocess.CalledProcessError(r.returncode, args, r.stdout, r.stderr)
    return r.stdout


def normalize_remote(url):
    """git@github.com:Owner/Repo.git, https://github.com/Owner/Repo -> github.com/owner/repo."""
    url = url.strip()
    m = re.match(r"^(?:\w+://)?(?:[^@/]+@)?([^/:]+)[:/](.+?)(?:\.git)?/?$", url)
    return f"{m.group(1).lower()}/{m.group(2).lower()}" if m else url


@lru_cache(maxsize=None)
def identity(path):
    """A stable key for the repository that contains `path`: its origin remote, else its main worktree.

    Worktrees of one clone share an identity, so sessions run in different worktrees are pooled.
    Returns (identity, main_worktree_path) or (None, None) if `path` is not inside a git repo.
    """
    if not path or not os.path.isdir(path):
        return None, None
    r = subprocess.run(["git", "-C", path, "rev-parse", "--path-format=absolute", "--git-common-dir"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        return None, None
    common = r.stdout.strip()
    main = os.path.dirname(common) if os.path.basename(common) == ".git" else common
    url = subprocess.run(["git", "-C", path, "config", "--get", "remote.origin.url"],
                         capture_output=True, text=True).stdout.strip()
    return (normalize_remote(url) if url else main), main


def github_slug(ident):
    """'github.com/owner/name' -> 'owner/name', else None."""
    if ident and ident.startswith("github.com/"):
        return ident[len("github.com/"):]
    return None


def default_branch(path):
    r = subprocess.run(["git", "-C", path, "symbolic-ref", "--short", "refs/remotes/origin/HEAD"],
                       capture_output=True, text=True)
    cands = [r.stdout.strip()] if r.returncode == 0 else []
    cands += ["origin/main", "origin/master", "main", "master", "HEAD"]
    for c in cands:
        if c and subprocess.run(["git", "-C", path, "rev-parse", "--verify", "-q", c + "^{commit}"],
                                capture_output=True).returncode == 0:
            return c
    return "HEAD"


def _changed_hunks(path, h):
    diff = git(path, "diff", "-U0", "--no-color", "--no-ext-diff", f"{h}^1", h)
    hunks, f = [], None
    for line in diff.splitlines():
        if line.startswith("--- "):
            f = line[6:] if line.startswith("--- a/") else None
        m = re.match(r"^@@ -(\d+)(?:,(\d+))? ", line)
        if m and f and not SKIP_PATH.search(f):
            start, n = int(m.group(1)), int(m.group(2) or 1)
            if 0 < n <= MAX_HUNK:
                hunks.append((f, start, start + n - 1))
    return hunks


def history(path, since_ts, ident=None):
    """SZZ over the default branch since `since_ts` (unix seconds).

    A fix is a first-parent commit whose subject (or, for a merge commit, PR title) starts with fix/hotfix/bugfix.
    For each, blame the lines it deletes or modifies (on its first parent) in non-test source files; the earlier
    in-window commits those lines came from are candidate causes. Candidates are NOT confirmed regressions.
    """
    branch = default_branch(path)
    since = f"@{int(since_ts)}"
    fp = git(path, "log", branch, f"--since={since}", "--first-parent", "--format=%H%x00%ct%x00%s%x00%b%x1e")
    allc = git(path, "log", branch, f"--since={since}", "--format=%H%x00%ct%x00%s")
    info = {}
    for l in allc.splitlines():
        h, ts, s = (l.split("\x00") + ["", ""])[:3]
        info[h] = (int(ts), s)
    head = git(path, "log", "-1", "--format=%ct", branch).strip()
    fixes = []
    for rec in fp.split("\x1e"):
        parts = rec.strip("\n").split("\x00")
        if len(parts) < 3:
            continue
        h, ts, s = parts[0].strip(), int(parts[1]), parts[2]
        body = parts[3] if len(parts) > 3 else ""
        m = MERGE_PR.match(s)
        title, pr = s, (PR_SUFFIX.search(s) or [None, None])[1]
        if m:
            pr, title = m.group(1), (body.strip().splitlines() or [""])[0]
        info[h] = (ts, title)
        if FIX.match(title):
            fixes.append((h, ts, title, pr))
    links = []
    for h, ts, title, pr in fixes[:MAX_FIXES]:
        blamed = Counter()
        try:
            hunks = _changed_hunks(path, h)
        except subprocess.CalledProcessError:
            continue
        for f, a, b in hunks:
            try:
                out = git(path, "blame", "--porcelain", "-w", f"-L{a},{b}", f"{h}^1", "--", f)
            except subprocess.CalledProcessError:
                continue
            for l in out.splitlines():
                m = re.match(r"^([0-9a-f]{40}) \d+ \d+", l)
                if m:
                    blamed[m.group(1)] += 1
        causes = [{"commit": c[:10], "pr": (PR_SUFFIX.search(info[c][1]) or [None, None])[1], "lines": n,
                   "subject": info[c][1][:100], "ts": info[c][0]}
                  for c, n in blamed.most_common() if c in info and c != h and info[c][0] <= ts]
        links.append(FixLink(repo=ident or path, fix=h[:10], fix_ts=datetime.fromtimestamp(ts, timezone.utc),
                             subject=title[:120], pr=pr, causes=causes[:5]))
    return GitHistory(repo=ident or path, path=path, branch=branch,
                      head_ts=datetime.fromtimestamp(int(head), timezone.utc) if head else None,
                      commits_in_window=sum(1 for _ in fp.split("\x1e") if _.strip()), fix_commits=len(fixes),
                      links=links, truncated=len(fixes) > MAX_FIXES)


def _fs_read(p):
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return None


def tree_reader(path, branch):
    """Reads repo-relative paths from the default branch, not the working tree (a main checkout can be far behind)."""
    def read(rel):
        r = subprocess.run(["git", "-C", path, "show", f"{branch}:{rel}"], capture_output=True)
        return r.stdout.decode("utf-8", "replace") if r.returncode == 0 else None
    return read


# Instruction files each agent loads at session start, at the repo root. CLAUDE.local.md is usually untracked, so it
# is found only if committed.
ROOT_INSTRUCTIONS = [("CLAUDE.md", "Claude Code"), ("CLAUDE.local.md", "Claude Code"), (".claude/CLAUDE.md", "Claude Code"),
                     ("AGENTS.md", "AGENTS.md readers (Codex, …)"), ("GEMINI.md", "Gemini CLI"),
                     (".github/copilot-instructions.md", "GitHub Copilot"), (".cursorrules", "Cursor")]
# The same names in subdirectories load only when the agent works there (Claude Code: on reading files in that
# directory; Codex: from the root down to its working directory).
NESTED_AGENT = {"CLAUDE.md": "Claude Code", "AGENTS.md": "AGENTS.md readers (Codex, …)", "GEMINI.md": "Gemini CLI"}
MAX_NESTED = 30
ALWAYS_APPLY = re.compile(r"^alwaysApply:\s*true\b", re.M)


def instruction_files(path, ident=None, branch=None):
    """Every agent instruction file on the default branch, with its @imports.

    Root files (ROOT_INSTRUCTIONS) load at session start. Cursor's .cursor/rules/* load at start only with
    `alwaysApply: true`. Nested CLAUDE.md / AGENTS.md / GEMINI.md are listed with startup=False.
    """
    branch = branch or default_branch(path)
    read = tree_reader(path, branch)
    label = os.path.basename(path.rstrip("/")) + "/"
    out = []
    for n, agent in ROOT_INSTRUCTIONS:
        node = scan_instruction_file(n, ident, read, label=label)
        if node:
            node.agent = agent
            out.append(node)
    tree = git(path, "ls-tree", "-r", "--name-only", branch, check=False).splitlines()
    nested = 0
    for rel in tree:
        name = rel.rsplit("/", 1)[-1]
        if rel.startswith(".cursor/rules/") and name.endswith((".mdc", ".md")):
            node = scan_instruction_file(rel, ident, read, label=label)
            if node:
                node.agent, node.startup = "Cursor", bool(ALWAYS_APPLY.search((read(rel) or "")[:1000]))
                out.append(node)
        elif "/" in rel and name in NESTED_AGENT and rel != ".claude/CLAUDE.md" and nested < MAX_NESTED:
            node = scan_instruction_file(rel, ident, read, label=label)
            if node:
                nested += 1
                node.agent, node.startup = NESTED_AGENT[name], False
                out.append(node)
    return out


IMPORT = re.compile(r"(?:^|\s)@((?:~|\.{1,2})?/?[\w.\-/]+\.[\w]+|(?:~|\.{1,2})?/[\w.\-/]+)")


def scan_instruction_file(ref, repo, read=_fs_read, label="", depth=0, seen=None):
    """Static scan: size, and every @import (outside code fences) resolved relative to the file, recursively.

    `ref` is a path understood by `read` (repo-relative for a git tree, absolute for the filesystem). Claude Code
    inlines @imports into the context of every session, so their bytes are paid on every call.
    Returns None if the file doesn't exist.
    """
    from honto.records import InstructionFile
    seen = seen if seen is not None else set()
    seen.add((read, ref))
    text = read(ref)
    if text is None:
        return None
    node = InstructionFile(repo=repo, path=label + ref, bytes=len(text.encode("utf-8")))
    if depth >= 5:
        return node
    fenced = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
            continue
        if fenced:
            continue
        for m in IMPORT.finditer(re.sub(r"`[^`]*`", "", line)):
            child = m.group(1)
            if child.startswith(("~", "/")):
                c_read, c_ref, c_label = _fs_read, os.path.expanduser(child), ""
            else:
                c_read, c_ref, c_label = read, os.path.normpath(os.path.join(os.path.dirname(ref), child)), label
            if (c_read, c_ref) in seen:
                continue
            sub = scan_instruction_file(c_ref, repo, c_read, c_label, depth + 1, seen)
            if sub:
                node.imports.append(sub)
            elif child.endswith(".md"):
                node.missing_imports.append(child)
    return node
