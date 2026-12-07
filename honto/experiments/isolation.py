"""What keeps the agent honest and its job safe: a pinned base with no later history, no credentials left by the
checkout, an environment holding nothing secret but the model token, and a budget gate on usage-limit errors.

The agent job runs these checks through the same wrapper (as_agent.sh) and with the same step environment as the
agent itself, so what they see is what the agent sees.
"""
import json
import os
import re
import subprocess

from honto.experiments.gitutil import git

# A run that failed for one of these reasons hit the account's limit, not the task.
LIMIT_RE = re.compile(r"usage limit|limit reached|hit your limit|limit will reset|rate_limit_error|out of extra usage|"
                      r"HTTP 429|status 429|weekly limit", re.I)

SECRET_NAME = re.compile(r"TOKEN|SECRET|PASSW|CREDENTIAL|PRIVATE|API_?KEY|ACCESS_?KEY|AUTH|COOKIE|SESSION|"
                         r"DEPLOY_?KEY|SSH_KEY|_KEY$|^KEY$", re.I)
SECRET_VALUE = re.compile(
    r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AIza[0-9A-Za-z_-]{30,}|sk-ant-[A-Za-z0-9_-]{10,}|"
    r"sk-[A-Za-z0-9_-]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|\bya29\.[A-Za-z0-9_-]{10,}|\bAKIA[0-9A-Z]{16}\b|"
    r"xox[abprs]-[A-Za-z0-9-]{10,}|\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}")
# Always forbidden in the agent's environment, whatever the value: runner and git plumbing that grants access.
FORBIDDEN = {"SSH_AUTH_SOCK", "SSH_AGENT_PID", "GIT_ASKPASS", "SSH_ASKPASS", "GIT_SSH", "GIT_SSH_COMMAND",
             "GIT_CONFIG_PARAMETERS", "ACTIONS_RUNTIME_TOKEN", "ACTIONS_ID_TOKEN_REQUEST_TOKEN",
             "ACTIONS_ID_TOKEN_REQUEST_URL", "ACTIONS_CACHE_URL", "ACTIONS_RESULTS_URL", "ACTIONS_RUNTIME_URL",
             "GITHUB_TOKEN", "GH_TOKEN", "GH_ENTERPRISE_TOKEN"}
GIT_AUTH = re.compile(r"extraheader|sshcommand|credential|askpass|insteadof\s*=\s*\S*@|url\s*=\s*\w+://[^/\s]*@", re.I)


def secret_shaped(env, allow=()):
    """Names (sorted) of variables that look like credentials, other than the allowed names. Values never leave."""
    return sorted(k for k, v in env.items()
                  if k not in allow and (k in FORBIDDEN or SECRET_NAME.search(k) or SECRET_VALUE.search(v or "")))


def git_config_problems(text, where):
    return [f"{where}: {line.strip().split('=')[0].strip()}" for line in text.splitlines() if GIT_AUTH.search(line)]


def ssh_agent_running(proc="/proc"):
    if not os.path.isdir(proc):
        return False
    for pid in os.listdir(proc):
        if pid.isdigit():
            try:
                with open(os.path.join(proc, pid, "comm")) as fh:
                    if fh.read().strip() == "ssh-agent":
                        return True
            except OSError:
                continue
    return False


def private_keys(root, skip=()):
    """Files under `root` holding a private key, outside the repository (whose own test keys are its business)."""
    hits = []
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if os.path.join(d, x) not in skip and x not in ("node_modules", ".git")
                   and (not x.startswith(".") or x == ".ssh")]
        for f in files:
            p = os.path.join(d, f)
            try:
                if os.path.getsize(p) > 20000:
                    continue
                with open(p, "rb") as fh:
                    if b"PRIVATE KEY-----" in fh.read():
                        hits.append(os.path.relpath(p, root))
            except OSError:
                continue
    return hits


def isolation_problems(home, repo, runner_home=None, env=None, proc="/proc", sudo_check=True):
    """Every credential or escape route the agent could reach. Empty means isolated."""
    env = os.environ if env is None else env
    problems = []
    cfg = os.path.join(repo, ".git", "config")
    if not os.path.exists(cfg):
        problems.append(f"{repo}: no .git/config (not the pinned repository)")
    else:
        with open(cfg) as fh:
            text = fh.read()
        problems += git_config_problems(text, "the repository's .git/config")
        if re.search(r'^\[remote "', text, re.M):
            problems.append("the repository still has a remote (the agent could fetch the merged fix)")
    gl = subprocess.run(["git", "config", "--global", "--list"], capture_output=True, text=True,
                        env=dict(env, HOME=home))
    problems += git_config_problems(gl.stdout, "global git config")
    if ssh_agent_running(proc):
        problems.append("an ssh-agent process is running")
    for k in ("SSH_AUTH_SOCK", "SSH_AGENT_PID"):
        if env.get(k):
            problems.append(f"{k} is set")
    problems += [f"private key material: {p}" for p in private_keys(home, skip={repo})]
    if runner_home and os.access(runner_home, os.R_OK | os.X_OK):
        problems.append(f"the runner's home {runner_home} is readable")
    if sudo_check and subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode == 0:
        problems.append("passwordless sudo is available")
    return problems


def checkout_credentials(repo, env=None, home=None, proc="/proc"):
    """Credentials a checkout left behind (persist-credentials must be false; no ssh-agent; no key on disk)."""
    env = os.environ if env is None else env
    with open(os.path.join(repo, ".git", "config")) as fh:
        problems = git_config_problems(fh.read(), f"{repo}/.git/config")
    if ssh_agent_running(proc) or env.get("SSH_AUTH_SOCK"):
        problems.append("an ssh-agent is running after the checkout")
    for root in (os.path.join(home or env.get("HOME", "/nonexistent"), ".ssh"), env.get("RUNNER_TEMP") or ""):
        if root and os.path.isdir(root):
            problems += [f"private key on disk: {os.path.join(root, p)}" for p in private_keys(root)]
    return problems


def pin(repo, base):
    """Check out `base`, delete every ref, remote and reflog, prune, and prove no commit outside base's ancestry
    survives in the object store. Returns the pinned sha. Raises on any survivor."""
    sha = git(repo, "rev-parse", "--verify", base + "^{commit}").strip()
    git(repo, "checkout", "-q", "-f", "--detach", sha)
    git(repo, "clean", "-ffdxq")
    for ref in git(repo, "for-each-ref", "--format=%(refname)").split():
        git(repo, "update-ref", "-d", ref)
    for remote in git(repo, "remote").split():
        git(repo, "remote", "remove", remote)
    for name in ("FETCH_HEAD", "ORIG_HEAD", "MERGE_HEAD", "packed-refs.lock"):
        p = os.path.join(repo, ".git", name)
        if os.path.exists(p):
            os.remove(p)
    git(repo, "reflog", "expire", "--expire=now", "--all")
    git(repo, "gc", "-q", "--prune=now")
    if git(repo, "rev-parse", "HEAD").strip() != sha:
        raise RuntimeError("HEAD moved while pinning")
    leftovers = later_commits(repo, sha)
    if leftovers:
        raise RuntimeError(f"{len(leftovers)} commit(s) outside the base's history survived the prune")
    return sha


def later_commits(repo, sha):
    """Commit objects in the store that are not `sha` or its ancestors (refs or not)."""
    objs = git(repo, "cat-file", "--batch-all-objects", "--batch-check=%(objectname) %(objecttype)").split("\n")
    commits = {line.split()[0] for line in objs if line.endswith(" commit")}
    return sorted(commits - set(git(repo, "rev-list", sha).split()))


def run_status(metrics, stderr_text, exit_code, run):
    result_text = metrics.get("final_text") or ""
    is_error = metrics.get("is_error") is True
    limit = bool(LIMIT_RE.search(stderr_text or "")) or (is_error and bool(LIMIT_RE.search(result_text)))
    ended = "wall_cap" if exit_code in (124, 137) else ("no_result" if metrics.get("is_error") is None else "result")
    return dict(run, is_error=is_error, usage_limit=limit, ended_by=ended, exit_code=exit_code,
                calls=metrics.get("calls"), num_turns=metrics.get("num_turns"),
                reported_cost_usd=metrics.get("reported_cost_usd"))


def limit_hits(statuses):
    return sum(1 for s in statuses if s.get("usage_limit"))


def read_statuses(d):
    out = []
    for root, _dirs, files in os.walk(d):
        for f in files:
            if f.endswith(".json"):
                with open(os.path.join(root, f)) as fh:
                    out.append(json.load(fh))
    return out
