"""`python3 -m honto.experiments <command>`: the steps of an experiment, each usable locally or from the workflow.

Before any run (locally, on your clone):
  select      pick candidate tasks from recently merged PRs with tests          -> tasks.json (read every ask!)
  calibrate   keep tasks whose hidden tests fail at base and pass at merge      -> marks tasks.json
  check       validate the spec, the tasks file's hash and the budget            (also emits the workflow matrix)

Inside the (withdrawn, see docs/experiments.md) experiment workflow:
  bundle, isolate, overlay, envcheck, isolation, run-agent, collect, status, gate, grade, judge-prep, judge-unblind,
  report
"""
import argparse
import json
import os
import random
import shutil
import subprocess
import sys

from honto.experiments import grader, isolation, providers, report, selector, spec as specmod


def _print(obj):
    print(json.dumps(obj, indent=1))


def _write_json(path, obj):
    with open(path, "w") as fh:
        json.dump(obj, fh, indent=1)
        fh.write("\n")


# ---------------------------------------------------------------- before any run

def cmd_select(a):
    rx = selector.compile_rx(a.test_area, a.runnable, a.code, a.exclude, a.sensitive)
    prs = selector.load_prs(a.prs_json) if a.prs_json else None
    out = selector.select(a.repo, a.until, prs, a.days, a.max, a.seed, a.heldout_fraction, a.max_source_lines,
                          a.max_test_files, rx)
    _write_json(a.out, out)
    _print({"counts": out["counts"], "selected": len(out["tasks"]),
            "asks_with_warnings": sum(1 for t in out["tasks"] if t["ask_warnings"]), "out": a.out})
    print("Next: read every ask for leaks of the fix, edit where needed, then run `calibrate`.", file=sys.stderr)
    return 0


def cmd_calibrate(a):
    data = specmod.load(a.tasks)
    timeout = a.timeout_minutes * 60
    from_ci = calibration_results(a.from_results) if a.from_results else None
    if from_ci is None and not (a.repo and a.test_command):
        print("give --repo and --test-command, or --from-results", file=sys.stderr)
        return 2
    results = []
    for t in data["tasks"]:
        if a.only and t["id"] not in a.only:
            continue
        if from_ci is not None:
            c = from_ci.get(t["id"], {"task": t["id"], "base_pass": None, "merge_pass": None, "calibrated": False})
        else:
            c = grader.calibrate(a.repo, t, a.test_command, a.setup_command, timeout, log_dir=a.logs)
        t["calibrated"] = c["calibrated"]
        results.append({k: c[k] for k in ("task", "base_pass", "merge_pass", "calibrated")})
        print(json.dumps(results[-1]), file=sys.stderr)
    if a.drop:
        data["tasks"] = [t for t in data["tasks"] if t.get("calibrated")]
    if a.write:
        data.setdefault("calibration", {}).update(test_command=a.test_command, setup_command=a.setup_command,
                                                  source="workflow artifacts" if from_ci is not None else "local run")
        _write_json(a.tasks, data)
    _print({"calibrated": sum(1 for r in results if r["calibrated"]), "of": len(results), "results": results})
    return 0


def calibration_results(d):
    """{task: calibration} from the workflow's calibrate-mode artifacts (calibrate-*/base.json and merge.json)."""
    by = {}
    for root, _dirs, files in os.walk(d):
        for f in files:
            if f in ("base.json", "merge.json"):
                g = specmod.load(os.path.join(root, f))
                by.setdefault(g["task"], {})[g["mode"]] = g
    out = {}
    for task, g in by.items():
        base, merge = g.get("base", {}), g.get("merge", {})
        out[task] = {"task": task, "base_pass": base.get("pass"), "merge_pass": merge.get("pass"),
                     "calibrated": base.get("pass") is False and not base.get("setup_failed")
                     and merge.get("pass") is True}
    return out


def cmd_check(a):
    spec = specmod.load(a.spec)
    sdir = os.path.dirname(os.path.abspath(a.spec))
    problems = specmod.validate(spec, sdir, require_calibrated=not a.allow_uncalibrated)
    if problems:
        _print({"valid": False, "problems": problems})
        return 1
    m = specmod.matrix(spec, sdir)
    info = {"valid": True, "spec_sha256": specmod.file_sha256(a.spec), "tasks_sha256": spec["tasks"]["sha256"],
            "agent_runs": len(m["include"]), "arms": [x["id"] for x in spec["arms"]]}
    _print(info)
    if a.github_output:
        r = spec["repository"]
        with open(a.github_output, "a") as fh:
            fh.write(f"matrix={json.dumps(m)}\n")
            fh.write(f"max_parallel={spec['budget'].get('max_parallel', 2)}\n")
            fh.write(f"max_hits={spec['budget'].get('stop_after_usage_limits', 2)}\n")
            # Job caps: the agent's wall cap plus checkout, setup and install; two test-command runs plus setup.
            fh.write(f"agent_job_timeout={spec['agent'].get('timeout_minutes', 45) + 40}\n")
            fh.write(f"grade_job_timeout={3 * r.get('test_timeout_minutes', 15) + 20}\n")
            fh.write(f"python_version={r.get('python_version', '')}\n")
            fh.write(f"node_version={r.get('node_version', '') or '22'}\n")
            fh.write(f"judge={'true' if spec.get('judge') else 'false'}\n")
            fh.write(f"tasks={json.dumps({'task': sorted({x['task'] for x in m['include']})})}\n")
            fh.write(f"spec_sha256={info['spec_sha256']}\n")
    return 0


# ---------------------------------------------------------------- the workflow's steps

def cmd_bundle(a):
    spec = specmod.load(a.spec)
    sdir = os.path.dirname(os.path.abspath(a.spec))
    problems = specmod.validate(spec, sdir, require_calibrated=not a.allow_uncalibrated)
    if problems:
        _print({"valid": False, "problems": problems})
        return 1
    n = specmod.write_bundles(spec, sdir, a.out)
    if spec.get("judge"):
        _write_json(os.path.join(a.out, "grade-inputs", "judge.json"), spec["judge"])
    _print({"tasks": n, "arms": len(spec["arms"]), "out": a.out})
    return 0


def cmd_isolate(a):
    problems = isolation.checkout_credentials(a.repo)
    if problems:
        _print({"problems": problems})
        return 1
    sha = isolation.pin(a.repo, a.base)
    _print({"pinned": sha, "later_commits": 0, "remotes": 0})
    return 0


def cmd_overlay(a):
    start = specmod.apply_overlay(a.repo, a.arm_dir)
    if a.start_file:
        with open(a.start_file, "w") as fh:
            fh.write(start + "\n")
    _print({"start": start})
    return 0


def cmd_envcheck(a):
    bad = isolation.secret_shaped(os.environ, set(a.allow))
    missing = [n for n in a.require if not os.environ.get(n)]
    _print({"variables": len(os.environ), "secret_shaped": bad, "required_missing": missing})
    return 1 if bad or missing else 0


def cmd_isolation(a):
    problems = isolation.isolation_problems(a.home, a.repo, a.runner_home, sudo_check=not a.no_sudo_check)
    _print({"problems": problems})
    return 1 if problems else 0


def cmd_run_agent(a):
    agent = specmod.load(a.agent)
    arm = specmod.load(os.path.join(a.arm_dir, "arm.json"))
    task = specmod.load(a.task)
    prov = providers.get(agent["provider"])
    prompt = providers.render_prompt(agent["prompt_template"], task["ask"])
    argv = prov.argv(prompt, arm["model"], agent["max_turns"], arm.get("flags", []))
    cmd = ["timeout", "--kill-after=60", f"{int(agent['timeout_minutes'])}m", a.wrapper, "-C", a.workdir, *argv]
    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "transcript.jsonl"), "wb") as out, \
            open(os.path.join(a.out, "agent.stderr"), "wb") as err:
        code = subprocess.run(cmd, stdout=out, stderr=err, stdin=subprocess.DEVNULL).returncode
    with open(os.path.join(a.out, "exit_code"), "w") as fh:
        fh.write(str(code))
    print(f"agent exit {code}", file=sys.stderr)
    return 0


def cmd_collect(a):
    sys.stdout.buffer.write(specmod.collect_diff(a.repo, a.start, a.arm_dir))
    return 0


def cmd_status(a):
    prov = providers.get(a.provider)
    m = prov.summarize_file(a.transcript) if os.path.exists(a.transcript) else {}
    _write_json(a.metrics_out, m)
    err = ""
    if os.path.exists(a.stderr):
        with open(a.stderr, errors="replace") as fh:
            err = fh.read()
    run = {"run": a.run, "task": a.task, "arm": a.arm, "rep": a.rep}
    _print(isolation.run_status(m, err, a.exit_code, run))
    return 0


def cmd_gate(a):
    statuses = isolation.read_statuses(a.dir) if os.path.isdir(a.dir) else []
    if not statuses:
        print("no status files: the setup job's status must always be present", file=sys.stderr)
        return 1
    hits = isolation.limit_hits(statuses)
    _print({"status_files": len(statuses), "usage_limit_hits": hits, "max": a.max_hits})
    if hits >= a.max_hits:
        print(f"stopped: {hits} usage-limit errors so far; this run does not start", file=sys.stderr)
        return 1
    return 0


def cmd_grade(a):
    tasks = {t["id"]: t for t in specmod.load(a.tasks)["tasks"]}
    repo_cfg = specmod.load(a.repository) if a.repository else {}
    test_cmd = a.test_command or repo_cfg.get("test_command")
    setup_cmd = a.setup_command if a.setup_command is not None else repo_cfg.get("setup_command")
    minutes = a.timeout_minutes or repo_cfg.get("test_timeout_minutes", 15)
    if not test_cmd:
        print("no test command (--test-command or --repository)", file=sys.stderr)
        return 2
    diff = a.diff
    if a.mode == "arm" and diff and not os.path.exists(diff):
        diff = None
    t = tasks[a.task]
    if a.mode == "arm" and diff is None:
        g = {"task": t["id"], "mode": "arm", "applied": False, "pass": False, "missing_diff": True}
    else:
        g = grader.grade(a.repo, t, a.mode, test_cmd, diff, setup_cmd, minutes * 60, log=a.log,
                         test_area=selector.TEST_AREA)
    if a.run:
        g.update(run=a.run, arm=a.arm, rep=a.rep)
    _print(g)
    return 0


def cmd_judge_prep(a):
    """Blind one task's diffs for a judge: shuffled labels, no arm names, the ask only (never the hidden tests)."""
    os.makedirs(os.path.join(a.out, "input", "diffs"))
    runs = []
    for d in sorted(os.listdir(a.runs)):
        st = os.path.join(a.runs, d, "status.json")
        if os.path.exists(st):
            s = specmod.load(st)
            if s.get("task") == a.task:
                runs.append((s, os.path.join(a.runs, d, "arm.diff")))
    labels = [f"d{i + 1}" for i in range(len(runs))]
    random.SystemRandom().shuffle(labels)
    mapping = {}
    for label, (s, diff) in zip(labels, runs):
        mapping[label] = {k: s[k] for k in ("run", "task", "arm", "rep")}
        dest = os.path.join(a.out, "input", "diffs", label + ".diff")
        if os.path.exists(diff):
            shutil.copyfile(diff, dest)
        else:
            open(dest, "w").close()
    task = specmod.load(a.task_file)
    _write_json(os.path.join(a.out, "input", "task.json"), {"id": task["id"], "ask": task["ask"]})
    _write_json(os.path.join(a.out, "blind-map.json"), mapping)
    _print({"task": a.task, "diffs": len(runs)})
    return 0


def cmd_judge_unblind(a):
    mapping, verdicts = specmod.load(a.map), specmod.load(a.verdicts)
    rows = []
    for label, meta in mapping.items():
        v = verdicts.get(label)
        score = v.get("score") if isinstance(v, dict) else v
        rows.append(dict(meta, score=score if isinstance(score, (int, float)) else None))
    _print(rows)
    return 0


def cmd_report(a):
    prov = dict(p.split("=", 1) for p in a.provenance)
    md, result = report.build(a.spec, a.runs, prov)
    with open(a.out, "w") as fh:
        fh.write(md)
    if a.json:
        _write_json(a.json, result)
    print(md)
    return 0


def parse(argv):
    p = argparse.ArgumentParser(prog="python3 -m honto.experiments", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("select", help="candidate tasks from recently merged PRs with tests")
    s.add_argument("--repo", required=True)
    s.add_argument("--until", default="HEAD", help="the branch PRs merge into (default HEAD)")
    s.add_argument("--prs-json", help="`gh pr list --state merged --json number,title,body,mergeCommit` output, "
                                      "for full PR descriptions (else the commit message is the ask)")
    for k, v in selector.DEFAULTS.items():
        s.add_argument("--" + k.replace("_", "-"), type=type(v), default=v)
    s.add_argument("--test-area", help="regex: the PR's test files and fixtures (restored for grading)")
    s.add_argument("--runnable", help="regex: test files passed to the test command as {tests}")
    s.add_argument("--code", help="regex: source files")
    s.add_argument("--exclude", help="regex: a PR touching a matching path is left out")
    s.add_argument("--sensitive", help="regex: a PR whose title or source paths match is left out")
    s.add_argument("--out", required=True)
    s.set_defaults(func=cmd_select)

    c = sub.add_parser("calibrate", help="hidden tests must fail at base and pass at merge")
    c.add_argument("--repo")
    c.add_argument("--tasks", required=True)
    c.add_argument("--test-command", help="shell command; {tests} becomes the hidden test files")
    c.add_argument("--from-results", help="read the workflow's calibrate-mode artifacts instead of running tests")
    c.add_argument("--setup-command")
    c.add_argument("--timeout-minutes", type=int, default=15)
    c.add_argument("--only", action="append", default=[])
    c.add_argument("--logs")
    c.add_argument("--write", action="store_true", help="record `calibrated` in the tasks file")
    c.add_argument("--drop", action="store_true", help="with --write: remove tasks that don't calibrate")
    c.set_defaults(func=cmd_calibrate)

    k = sub.add_parser("check", help="validate a spec (and emit the workflow matrix)")
    k.add_argument("--spec", required=True)
    k.add_argument("--github-output")
    k.add_argument("--allow-uncalibrated", action="store_true", help="for the workflow's calibrate mode")
    k.set_defaults(func=cmd_check)

    b = sub.add_parser("bundle")
    b.add_argument("--spec", required=True)
    b.add_argument("--out", required=True)
    b.add_argument("--allow-uncalibrated", action="store_true")
    b.set_defaults(func=cmd_bundle)

    i = sub.add_parser("isolate", help="check the checkout left no credentials, then pin the base")
    i.add_argument("--repo", required=True)
    i.add_argument("--base", required=True)
    i.set_defaults(func=cmd_isolate)

    o = sub.add_parser("overlay", help="apply an arm's files as one setup commit")
    o.add_argument("--repo", required=True)
    o.add_argument("--arm-dir", required=True)
    o.add_argument("--start-file", help="write the setup commit's sha here")
    o.set_defaults(func=cmd_overlay)

    e = sub.add_parser("envcheck")
    e.add_argument("--allow", action="append", default=[])
    e.add_argument("--require", action="append", default=[])
    e.set_defaults(func=cmd_envcheck)

    n = sub.add_parser("isolation")
    n.add_argument("--home", required=True)
    n.add_argument("--repo", required=True)
    n.add_argument("--runner-home")
    n.add_argument("--no-sudo-check", action="store_true")
    n.set_defaults(func=cmd_isolation)

    r = sub.add_parser("run-agent")
    r.add_argument("--agent", required=True)
    r.add_argument("--arm-dir", required=True)
    r.add_argument("--task", required=True)
    r.add_argument("--workdir", required=True)
    r.add_argument("--wrapper", required=True)
    r.add_argument("--out", required=True)
    r.set_defaults(func=cmd_run_agent)

    cl = sub.add_parser("collect")
    cl.add_argument("--repo", required=True)
    cl.add_argument("--arm-dir", required=True)
    cl.add_argument("--start", required=True, help="the setup commit (from `overlay`)")
    cl.set_defaults(func=cmd_collect)

    st = sub.add_parser("status")
    st.add_argument("--provider", default="claude-code")
    st.add_argument("--transcript", required=True)
    st.add_argument("--stderr", required=True)
    st.add_argument("--exit-code", type=int, required=True)
    st.add_argument("--metrics-out", required=True)
    for x in ("run", "task", "arm"):
        st.add_argument("--" + x, required=True)
    st.add_argument("--rep", type=int, required=True)
    st.set_defaults(func=cmd_status)

    g = sub.add_parser("gate")
    g.add_argument("--dir", required=True)
    g.add_argument("--max-hits", type=int, required=True)
    g.set_defaults(func=cmd_gate)

    gr = sub.add_parser("grade")
    gr.add_argument("--repo", required=True)
    gr.add_argument("--tasks", required=True)
    gr.add_argument("--task", required=True)
    gr.add_argument("--mode", choices=["arm", "base", "merge"], default="arm")
    gr.add_argument("--diff")
    gr.add_argument("--repository", help="grade-inputs/repository.json (test and setup commands)")
    gr.add_argument("--test-command")
    gr.add_argument("--setup-command")
    gr.add_argument("--timeout-minutes", type=int)
    gr.add_argument("--log")
    gr.add_argument("--run")
    gr.add_argument("--arm")
    gr.add_argument("--rep", type=int)
    gr.set_defaults(func=cmd_grade)

    jp = sub.add_parser("judge-prep")
    jp.add_argument("--runs", required=True)
    jp.add_argument("--task", required=True)
    jp.add_argument("--task-file", required=True)
    jp.add_argument("--out", required=True)
    jp.set_defaults(func=cmd_judge_prep)

    ju = sub.add_parser("judge-unblind")
    ju.add_argument("--map", required=True)
    ju.add_argument("--verdicts", required=True)
    ju.set_defaults(func=cmd_judge_unblind)

    rp = sub.add_parser("report")
    rp.add_argument("--spec", required=True)
    rp.add_argument("--runs", required=True)
    rp.add_argument("--out", required=True)
    rp.add_argument("--json")
    rp.add_argument("--provenance", action="append", default=[], help="key=value lines for the report")
    rp.set_defaults(func=cmd_report)
    return p.parse_args(argv)


def main(argv=None):
    a = parse(argv if argv is not None else sys.argv[1:])
    return a.func(a)
