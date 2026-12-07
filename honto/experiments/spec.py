"""The experiment spec: one JSON file, committed before any run, that pre-registers the question, the tasks (by the
sha256 of the tasks file), the arms, the repeats, the budget and the decision rule. See docs/experiments.md.

A simplified form of the schema Honto uses for its own research: one surface (an agent run graded by hidden tests),
N arms that each overlay files, a model or flags on a shared control, and one confidence-bound decision rule.
"""
import hashlib
import json
import os
import re
import shutil

from honto.experiments import providers
from honto.experiments.gitutil import git

ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
MAX_MATRIX = 256          # GitHub Actions' limit on one job's matrix
TASK_KEYS = ("id", "kind", "split", "base", "merge", "ask", "hidden_tests", "hidden_files")


def file_sha256(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def load(path):
    with open(path) as fh:
        return json.load(fh)


def safe_rel(p):
    """A repository-relative path that can't escape the checkout or touch .git."""
    if not isinstance(p, str) or not p or os.path.isabs(p) or "\\" in p:
        return False
    parts = p.split("/")
    return ".." not in parts and "" not in parts and parts[0] != ".git"


def _int(v, lo, hi):
    return isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi


def _num(v, lo, hi):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and lo <= v <= hi


def validate(spec, spec_dir, check_files=True, require_calibrated=True):
    """A list of problems (empty when the spec is valid). Reads the tasks file to check its hash and its tasks."""
    e = []
    need = lambda cond, msg: None if cond else e.append(msg)
    need(spec.get("schema_version") == 1, "schema_version must be 1")
    need(isinstance(spec.get("id"), str) and bool(ID.match(spec["id"])), "id: lowercase letters, digits and '-'")
    need(_int(spec.get("version"), 1, 10**6), "version: an integer >= 1 (bump it on any change after a result)")
    for k in ("question", "hypothesis"):
        need(isinstance(spec.get(k), str) and spec[k].strip(), f"{k}: required text")
    ce = spec.get("competing_explanations")
    need(isinstance(ce, list) and ce and all(isinstance(x, str) and x.strip() for x in ce),
         "competing_explanations: at least one")

    t = spec.get("tasks") or {}
    need(isinstance(t.get("file"), str), "tasks.file: the tasks file, relative to the spec")
    need(isinstance(t.get("sha256"), str) and bool(SHA256.match(t.get("sha256", ""))),
         "tasks.sha256: the tasks file's sha256 (pre-registration)")
    splits = t.get("splits", ["dev"])
    need(isinstance(splits, list) and splits and set(splits) <= {"dev", "heldout"}, "tasks.splits: dev and/or heldout")

    r = spec.get("repository") or {}
    need(isinstance(r.get("test_command"), str) and r["test_command"].strip(), "repository.test_command: required")
    need(r.get("setup_command") is None or isinstance(r["setup_command"], str), "repository.setup_command: text")
    need(_int(r.get("test_timeout_minutes", 15), 1, 180), "repository.test_timeout_minutes: 1 to 180")
    for k in ("python_version", "node_version"):
        need(isinstance(r.get(k, ""), str), f"repository.{k}: text ('' for the runner's default)")

    a = spec.get("agent") or {}
    prov = None
    try:
        prov = providers.get(a.get("provider", "claude-code"))
    except ValueError as x:
        e.append(f"agent.provider: {x}")
    need(isinstance(a.get("version"), str) and a.get("version") not in ("", "latest"),
         "agent.version: pin the agent CLI's version (not 'latest'), the same for every arm")
    need(isinstance(a.get("model"), str) and a["model"].strip(), "agent.model: the default model")
    if prov:
        need(a.get("token_env") in prov.token_envs, f"agent.token_env: one of {', '.join(prov.token_envs)}")
    need(_int(a.get("max_turns", 100), 1, 1000), "agent.max_turns: 1 to 1000")
    need(_int(a.get("timeout_minutes", 45), 1, 300), "agent.timeout_minutes: 1 to 300")
    need("{ask}" in a.get("prompt_template", "{ask}"), "agent.prompt_template must contain {ask}")

    arms = spec.get("arms")
    need(isinstance(arms, list) and len(arms) >= 2, "arms: at least two")
    ids = []
    for i, arm in enumerate(arms if isinstance(arms, list) else []):
        where = f"arms[{i}]"
        aid = arm.get("id") if isinstance(arm, dict) else None
        need(isinstance(aid, str) and bool(ID.match(aid)), f"{where}.id: lowercase letters, digits and '-'")
        ids.append(aid)
        if not isinstance(arm, dict):
            continue
        need(isinstance(arm.get("label"), str) and arm["label"].strip(), f"{where}.label: required")
        files = arm.get("files", {})
        need(isinstance(files, dict), f"{where}.files: {{repo path: file relative to the spec}}")
        for dest, src in (files.items() if isinstance(files, dict) else []):
            need(safe_rel(dest), f"{where}.files: {dest!r} must be a relative path inside the repository")
            need(safe_rel(src), f"{where}.files[{dest!r}]: {src!r} must be relative to the spec")
            if check_files and safe_rel(src):
                need(os.path.isfile(os.path.join(spec_dir, src)), f"{where}.files[{dest!r}]: {src} not found")
        dels = arm.get("delete", [])
        need(isinstance(dels, list) and all(safe_rel(d) for d in dels), f"{where}.delete: relative repo paths")
        need(arm.get("model") is None or (isinstance(arm["model"], str) and arm["model"].strip()),
             f"{where}.model: a model id, or leave it out for agent.model")
        flags = arm.get("flags", [])
        need(isinstance(flags, list), f"{where}.flags: a list of separate arguments")
        if prov and isinstance(flags, list):
            e.extend(f"{where}.flags: {p}" for p in providers.flag_problems(prov, flags))
    need(len(set(ids)) == len(ids), "arms: ids must be distinct")

    need(_int(spec.get("repeats"), 1, 10), "repeats: 1 to 10 runs per task and arm (2 or more recommended)")
    b = spec.get("budget") or {}
    need(_int(b.get("max_agent_runs"), 1, MAX_MATRIX), f"budget.max_agent_runs: 1 to {MAX_MATRIX}")
    need(_int(b.get("max_parallel", 2), 1, 8), "budget.max_parallel: 1 to 8 (2 protects a shared subscription)")
    need(_int(b.get("stop_after_usage_limits", 2), 1, 100), "budget.stop_after_usage_limits: >= 1")

    d = spec.get("decision_rule") or {}
    need(d.get("baseline") in ids, "decision_rule.baseline: an arm id")
    need(d.get("metric", "hidden_pass") == "hidden_pass", "decision_rule.metric: hidden_pass (the only one so far)")
    need(d.get("test") in ("superiority", "non_inferiority"), "decision_rule.test: superiority or non_inferiority")
    need(_num(d.get("margin"), 0, 1), "decision_rule.margin: 0 to 1, in pass-rate points (0.1 = 10 points)")
    need(_num(d.get("confidence", 0.9), 0.5, 0.999), "decision_rule.confidence: e.g. 0.9")
    bs = d.get("bootstrap", {})
    need(_int(bs.get("resamples", 10000), 1000, 10**6) and _int(bs.get("seed", 1), 0, 2**31),
         "decision_rule.bootstrap: resamples >= 1000 and an integer seed")
    need(d.get("missing_runs", "exclude") in ("exclude", "fail"), "decision_rule.missing_runs: exclude or fail")
    need(isinstance(d.get("within_kinds", False), bool), "decision_rule.within_kinds: true or false")

    j = spec.get("judge")
    need(j is None or (isinstance(j, dict) and isinstance(j.get("command"), str) and j["command"].strip()),
         "judge: leave it out, or give a command")

    if not e and check_files:
        e += tasks_problems(spec, spec_dir, require_calibrated)
    return e


def tasks_path(spec, spec_dir):
    return os.path.join(spec_dir, spec["tasks"]["file"])


def tasks_problems(spec, spec_dir, require_calibrated=True):
    p = tasks_path(spec, spec_dir)
    if not os.path.isfile(p):
        return [f"tasks.file: {spec['tasks']['file']} not found"]
    got = file_sha256(p)
    if got != spec["tasks"]["sha256"]:
        return [f"tasks.sha256 does not match {spec['tasks']['file']} (it is {got}): the tasks changed after "
                f"registration; register a new version"]
    e = []
    tasks = load(p).get("tasks", [])
    chosen = [t for t in tasks if t.get("split") in spec["tasks"].get("splits", ["dev"])]
    if not chosen:
        e.append("no task in the chosen splits")
    for t in tasks:
        missing = [k for k in TASK_KEYS if k not in t]
        if missing:
            e.append(f"task {t.get('id')}: missing {', '.join(missing)}")
        elif require_calibrated and t.get("calibrated") is not True:
            e.append(f"task {t['id']}: not calibrated (run `calibrate` and keep only tasks whose hidden tests fail "
                     f"at base and pass at merge)")
    if len({t.get("id") for t in tasks}) != len(tasks):
        e.append("task ids must be distinct")
    runs = len(chosen) * len(spec["arms"]) * spec["repeats"]
    if runs > spec["budget"]["max_agent_runs"]:
        e.append(f"{runs} agent runs ({len(chosen)} tasks x {len(spec['arms'])} arms x {spec['repeats']} repeats) "
                 f"exceed budget.max_agent_runs ({spec['budget']['max_agent_runs']})")
    return e


def chosen_tasks(spec, spec_dir):
    return [t for t in load(tasks_path(spec, spec_dir))["tasks"] if t["split"] in spec["tasks"].get("splits", ["dev"])]


def matrix(spec, spec_dir):
    return {"include": [{"run": f"{t['id']}-{a['id']}-r{r}", "task": t["id"], "arm": a["id"], "rep": r}
                        for t in chosen_tasks(spec, spec_dir) for a in spec["arms"]
                        for r in range(1, spec["repeats"] + 1)]}


def agent_settings(spec):
    a = spec["agent"]
    return {"provider": a.get("provider", "claude-code"), "version": a["version"], "model": a["model"],
            "token_env": a["token_env"], "max_turns": a.get("max_turns", 100),
            "timeout_minutes": a.get("timeout_minutes", 45),
            "prompt_template": a.get("prompt_template", providers.DEFAULT_PROMPT),
            "setup_command": spec["repository"].get("setup_command") or ""}


def write_bundles(spec, spec_dir, out):
    """agent-inputs/ holds only what agents may see: each task's base and ask (never the merge commit or the hidden
    test paths) and each arm's overlay. grade-inputs/ holds the full tasks and the repository commands."""
    agent_dir, grade_dir = os.path.join(out, "agent-inputs"), os.path.join(out, "grade-inputs")
    os.makedirs(os.path.join(agent_dir, "tasks"))
    os.makedirs(grade_dir)
    tasks = chosen_tasks(spec, spec_dir)
    for t in tasks:
        with open(os.path.join(agent_dir, "tasks", t["id"] + ".json"), "w") as fh:
            json.dump({"id": t["id"], "base": t["base"], "ask": t["ask"]}, fh, indent=1)
    for arm in spec["arms"]:
        d = os.path.join(agent_dir, "arms", arm["id"])
        os.makedirs(os.path.join(d, "files"))
        for dest, src in arm.get("files", {}).items():
            os.makedirs(os.path.dirname(os.path.join(d, "files", dest)) or d, exist_ok=True)
            shutil.copyfile(os.path.join(spec_dir, src), os.path.join(d, "files", dest))
        with open(os.path.join(d, "arm.json"), "w") as fh:
            json.dump({"id": arm["id"], "model": arm.get("model") or spec["agent"]["model"],
                       "flags": arm.get("flags", []), "files": sorted(arm.get("files", {})),
                       "delete": arm.get("delete", [])}, fh, indent=1)
    with open(os.path.join(agent_dir, "agent.json"), "w") as fh:
        json.dump(agent_settings(spec), fh, indent=1)
    with open(os.path.join(grade_dir, "tasks.json"), "w") as fh:
        json.dump({"tasks": tasks}, fh, indent=1)
    r = spec["repository"]
    with open(os.path.join(grade_dir, "repository.json"), "w") as fh:
        json.dump({"setup_command": r.get("setup_command"), "test_command": r["test_command"],
                   "test_timeout_minutes": r.get("test_timeout_minutes", 15)}, fh, indent=1)
    return len(tasks)


# ---------------------------------------------------------------- the arm overlay

def _arm(arm_dir):
    a = load(os.path.join(arm_dir, "arm.json"))
    for p in a.get("files", []) + a.get("delete", []):
        if not safe_rel(p):
            raise ValueError(f"unsafe overlay path {p!r}")
    return a


def apply_overlay(repo, arm_dir):
    """Write the arm's files, delete its deletions and commit the result as one "experiment setup" commit (empty for
    an arm without files, so every arm's history has the same shape). Committed, the overlay survives an agent's
    `git checkout .` or `git stash`, and `git diff` shows the agent nothing of the experiment. Returns the commit."""
    a = _arm(arm_dir)
    for dest in a.get("files", []):
        target = os.path.join(repo, dest)
        os.makedirs(os.path.dirname(target) or repo, exist_ok=True)
        if os.path.lexists(target):
            os.remove(target)
        shutil.copyfile(os.path.join(arm_dir, "files", dest), target)
    for p in a.get("delete", []):
        if os.path.lexists(os.path.join(repo, p)):
            os.remove(os.path.join(repo, p))
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "--no-verify", "-m", "experiment setup")
    return git(repo, "rev-parse", "HEAD").strip()


def collect_diff(repo, start, arm_dir):
    """Everything the agent changed since the setup commit, its own commits included, as a binary-safe patch that
    applies to the base. The arm's overlaid and deleted paths are left out, so the arm's edits never reach the grade."""
    a = _arm(arm_dir)
    git(repo, "add", "-A")
    excludes = [f":(exclude,literal){p}" for p in a.get("files", []) + a.get("delete", [])]
    return git(repo, "diff", "--cached", "--binary", start, "--", ".", *excludes, binary=True)
