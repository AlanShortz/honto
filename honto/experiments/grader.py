"""The hidden-test grader: run the merged PR's own tests, with your test command, against one tree.

  mode=arm    base + the arm's diff, then the PR's test files restored from the merge     (grading)
  mode=base   base + the PR's test files                                                  (calibration: must FAIL)
  mode=merge  the merge commit as merged                                                  (calibration: must PASS)

A task is usable only when it calibrates: its hidden tests fail at base and pass at merge. The arm's own edits to the
hidden test files are overwritten, and edits to other tests or to test configuration are reported, not trusted.

The test command is any shell command; `{tests}` becomes the hidden test files, shell-quoted. Agent-written code runs
here, so the grade job holds no secrets and runs the command through the unprivileged wrapper when one is given.
Exit status 0 is a pass; anything else, a timeout included, is a fail.
"""
import os
import re
import shlex
import signal
import subprocess
import tempfile
import time

from honto.experiments.gitutil import git

TEST_CONFIG = re.compile(r"(^|/)(conftest\.py|pytest\.ini|tox\.ini|setup\.cfg|pyproject\.toml|noxfile\.py|"
                         r"package\.json|(jest|vitest|playwright)\.config\.[a-z]+|karma\.conf\.[a-z]+|Makefile|"
                         r"\.mocharc[^/]*|babel\.config\.[a-z]+|tsconfig[^/]*\.json)$|(^|/)\.github/")


def render_command(template, tests):
    if "{tests}" in template:
        if not tests:
            raise ValueError("the test command uses {tests} but the task has no runnable hidden test")
        return template.replace("{tests}", " ".join(shlex.quote(t) for t in tests))
    return template


def scrubbed_env(home):
    """A minimal environment for test runs outside the CI wrapper: no tokens, a throwaway HOME."""
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": home, "LANG": "C.UTF-8", "CI": "true",
            "PYTHONDONTWRITEBYTECODE": "1", "TMPDIR": home}


def run_shell(cmd, cwd, timeout_s, log, wrapper=(), home=None):
    """(exit_code, timed_out, seconds). The whole process group is killed on timeout."""
    argv = [*wrapper, "bash", "-c", cmd] if wrapper else ["bash", "-c", cmd]
    env = None if wrapper else scrubbed_env(home or tempfile.mkdtemp(prefix="honto-grade-home-"))
    t0 = time.time()
    with open(log, "ab") as out:
        out.write(f"\n$ {cmd}\n".encode())
        out.flush()
        p = subprocess.Popen(argv, cwd=None if wrapper else cwd, env=env, stdout=out, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, start_new_session=True)
        try:
            return p.wait(timeout=timeout_s), False, round(time.time() - t0, 1)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                pass
            p.wait()
            return 124, True, round(time.time() - t0, 1)


def diff_paths(repo, diff):
    if not diff_has_changes(diff):
        return []
    out = git(repo, "apply", "--numstat", diff)
    return [line.split("\t", 2)[2] for line in out.splitlines() if line.count("\t") >= 2]


def diff_has_changes(diff):
    with open(diff, "rb") as fh:
        return bool(fh.read().strip())


def restore_hidden(repo, task):
    for p in task["hidden_files"]:
        dest = os.path.join(repo, p)
        os.makedirs(os.path.dirname(dest) or repo, exist_ok=True)
        with open(dest, "wb") as fh:
            fh.write(git(repo, "show", f"{task['merge']}:{p}", binary=True))
    for p in task.get("deleted_tests", []):
        dest = os.path.join(repo, p)
        if os.path.isfile(dest):
            os.remove(dest)


def grade(repo, task, mode, test_command, diff=None, setup_command=None, timeout_s=900, wrapper=(), log=None,
          test_area=None):
    """One grade (a dict). `wrapper` (e.g. ["as_agent.sh", "-C", repo]) runs commands as the unprivileged user."""
    if mode not in ("arm", "base", "merge"):
        raise ValueError(f"mode must be arm, base or merge, not {mode!r}")
    log = log or os.path.join(tempfile.mkdtemp(prefix="honto-grade-"), f"{mode}.log")
    out = {"task": task["id"], "mode": mode, "applied": True, "pass": False, "exit_code": None, "timed_out": False,
           "seconds": None, "hidden_tests": task["hidden_tests"]}
    git(repo, "checkout", "-q", "-f", "--detach", task["merge"] if mode == "merge" else task["base"])
    git(repo, "clean", "-ffdxq")
    if mode == "arm":
        if diff is None:
            raise ValueError("mode=arm needs the arm's diff")
        paths = diff_paths(repo, diff)
        hidden = set(task["hidden_files"])
        area = re.compile(test_area) if test_area else None
        out["arm_paths"] = len(paths)
        out["arm_edited_hidden_tests"] = sorted(p for p in paths if p in hidden)
        out["arm_edited_other_tests"] = sorted(p for p in paths if p not in hidden and area and area.search(p))
        out["arm_edited_test_config"] = sorted(p for p in paths if TEST_CONFIG.search(p))
        if paths:
            r = subprocess.run(["git", "-C", repo, "-c", "core.hooksPath=" + os.devnull, "apply", "--binary",
                                "--whitespace=nowarn", diff], capture_output=True)
            if r.returncode:
                with open(log, "ab") as fh:
                    fh.write(b"git apply failed:\n" + r.stderr)
                out["applied"] = False
                return out
    if mode != "merge":
        restore_hidden(repo, task)
    if setup_command:
        code, timed_out, secs = run_shell(setup_command, repo, timeout_s, log, wrapper)
        if code:
            out.update(exit_code=code, timed_out=timed_out, seconds=secs, setup_failed=True)
            return out
    code, timed_out, secs = run_shell(render_command(test_command, task["hidden_tests"]), repo, timeout_s, log,
                                      wrapper)
    out.update(**{"pass": code == 0, "exit_code": code, "timed_out": timed_out, "seconds": secs})
    return out


def calibrate(repo, task, test_command, setup_command=None, timeout_s=900, wrapper=(), log_dir=None):
    """The hidden tests must fail at base and pass at merge, or the task can't tell a fix from no change."""
    log_dir = log_dir or tempfile.mkdtemp(prefix="honto-calibrate-")
    base = grade(repo, task, "base", test_command, setup_command=setup_command, timeout_s=timeout_s, wrapper=wrapper,
                 log=os.path.join(log_dir, f"{task['id']}-base.log"))
    merge = grade(repo, task, "merge", test_command, setup_command=setup_command, timeout_s=timeout_s,
                  wrapper=wrapper, log=os.path.join(log_dir, f"{task['id']}-merge.log"))
    return {"task": task["id"], "base_pass": base["pass"], "merge_pass": merge["pass"],
            "calibrated": (not base["pass"]) and merge["pass"] and not base.get("setup_failed"),
            "base": base, "merge": merge}
