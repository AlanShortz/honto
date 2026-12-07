"""Git plumbing shared by the selector, the grader and the isolation step. Hooks are never run."""
import os
import subprocess


def git(repo, *args, check=True, binary=False, input=None):
    """Run git in `repo` with hooks disabled and no system or global config; return stdout (text or bytes)."""
    env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
               GIT_AUTHOR_NAME="honto", GIT_AUTHOR_EMAIL="honto@localhost", GIT_COMMITTER_NAME="honto",
               GIT_COMMITTER_EMAIL="honto@localhost")
    r = subprocess.run(["git", "-C", repo, "-c", "core.hooksPath=" + os.devnull, "-c", "core.quotepath=off", *args],
                       capture_output=True, env=env, input=input)
    if check and r.returncode:
        raise RuntimeError(f"git {' '.join(args[:3])}: {r.stderr.decode(errors='replace').strip()[:300]}")
    return r.stdout if binary else r.stdout.decode("utf-8", "replace")


def numstat(repo, a, b):
    """[(path, added, removed)] for a..b, renames off (a rename is a delete plus an add)."""
    out = []
    for line in git(repo, "diff", "--numstat", "--no-renames", a, b).splitlines():
        add, rem, path = line.split("\t", 2)
        out.append((path, 0 if add == "-" else int(add), 0 if rem == "-" else int(rem)))
    return out


def exists_at(repo, rev, path):
    return bool(git(repo, "ls-tree", "--name-only", rev, "--", path).strip())
