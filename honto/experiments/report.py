"""The report: per-arm results, the paired comparison with every arm against the baseline, and the pre-registered
decision, applied to the lower and upper ends of a bootstrap interval, never to a point estimate.

Per task, an arm's score is its mean hidden-test pass over its repeats. The comparison is paired by task: only tasks
where both arms have a graded run count (or, with missing_runs=fail, a missing run counts as a fail). The interval
resamples tasks with replacement, seeded, so the same artifacts always give the same report.

Verdicts:
  superiority      adopt if the lower bound > margin; worse if the upper bound < 0; otherwise not shown.
  non_inferiority  adopt if the lower bound >= -margin; worse if the upper bound < -margin; otherwise not shown.
"""
import json
import os
import random
from collections import defaultdict

from honto.experiments.spec import file_sha256


def collect(runs_dir):
    """{run id: merged record} from downloaded artifacts: run-*/status.json, run-*/metrics.json, grade-*/grade.json,
    and an optional judge.json."""
    recs = defaultdict(dict)
    for root, _dirs, files in os.walk(runs_dir):
        for f in files:
            if f not in ("status.json", "grade.json", "judge.json"):
                continue
            with open(os.path.join(root, f)) as fh:
                data = json.load(fh)
            for row in (data if isinstance(data, list) else [data]):
                if row.get("run"):
                    recs[row["run"]].setdefault(f[:-5], row)
    return dict(recs)


def run_outcome(rec, missing_runs):
    """1.0 pass, 0.0 fail, or None (excluded: no grade, or the agent errored and errors are excluded)."""
    st, gr = rec.get("status"), rec.get("grade")
    errored = st is None or st.get("is_error") or st.get("ended_by") == "no_result"
    if gr is None or errored:
        return None if missing_runs == "exclude" else 0.0
    return 1.0 if gr.get("pass") else 0.0


def per_task(recs, missing_runs):
    """{arm: {task: mean pass over repeats}}, with tasks that have no usable run left out."""
    acc = defaultdict(lambda: defaultdict(list))
    for rec in recs.values():
        meta = rec.get("status") or rec.get("grade")
        v = run_outcome(rec, missing_runs)
        if v is not None:
            acc[meta["arm"]][meta["task"]].append(v)
    return {a: {t: sum(v) / len(v) for t, v in ts.items()} for a, ts in acc.items()}


def bootstrap_ci(diffs, confidence, resamples, seed):
    if not diffs:
        return None, None
    rng = random.Random(seed)
    n = len(diffs)
    means = sorted(sum(diffs[rng.randrange(n)] for _ in range(n)) / n for _ in range(resamples))
    tail = (1 - confidence) / 2
    lo = means[int(tail * (resamples - 1))]
    hi = means[int(round((1 - tail) * (resamples - 1)))]
    return lo, hi


def verdict(test, margin, lo, hi):
    if lo is None:
        return "not shown (no paired tasks)"
    if test == "superiority":
        return "adopt" if lo > margin else ("worse" if hi < 0 else "not shown")
    return "adopt" if lo >= -margin else ("worse" if hi < -margin else "not shown")


def compare(scores, baseline, arm, rule, tasks=None):
    b, a = scores.get(baseline, {}), scores.get(arm, {})
    paired = sorted(t for t in set(a) & set(b) if tasks is None or t in tasks)
    diffs = [a[t] - b[t] for t in paired]
    bs = rule.get("bootstrap", {})
    lo, hi = bootstrap_ci(diffs, rule.get("confidence", 0.9), bs.get("resamples", 10000), bs.get("seed", 1))
    return {"arm": arm, "n_tasks": len(paired), "mean_diff": (sum(diffs) / len(diffs)) if diffs else None,
            "lo": lo, "hi": hi, "verdict": verdict(rule["test"], rule["margin"], lo, hi)}


def analyse(spec, tasks, recs):
    rule = spec["decision_rule"]
    missing = rule.get("missing_runs", "exclude")
    scores = per_task(recs, missing)
    kinds = {t["id"]: t.get("kind", "feature") for t in tasks}
    out = {"comparisons": []}
    for arm in (a["id"] for a in spec["arms"] if a["id"] != rule["baseline"]):
        c = compare(scores, rule["baseline"], arm, rule)
        if rule.get("within_kinds"):
            c["by_kind"] = {k: compare(scores, rule["baseline"], arm, rule, {t for t, kk in kinds.items() if kk == k})
                            for k in sorted(set(kinds.values()))}
            if c["verdict"] == "adopt" and any(v["verdict"] != "adopt" for v in c["by_kind"].values()):
                c["verdict"] = "not shown (fails within a kind)"
        out["comparisons"].append(c)
    arms = {}
    for a in spec["arms"]:
        rs = [r for r in recs.values() if (r.get("status") or r.get("grade") or {}).get("arm") == a["id"]]
        st = [r["status"] for r in rs if r.get("status")]
        gr = [r["grade"] for r in rs if r.get("grade")]
        costs = [s["reported_cost_usd"] for s in st if isinstance(s.get("reported_cost_usd"), (int, float))]
        judged = [r["judge"]["score"] for r in rs if isinstance((r.get("judge") or {}).get("score"), (int, float))]
        arms[a["id"]] = {
            "label": a["label"], "runs": len(rs), "graded": len(gr), "passed": sum(1 for g in gr if g.get("pass")),
            "errored": sum(1 for s in st if s.get("is_error") or s.get("ended_by") == "no_result"),
            "usage_limit": sum(1 for s in st if s.get("usage_limit")),
            "wall_cap": sum(1 for s in st if s.get("ended_by") == "wall_cap"),
            "not_applied": sum(1 for g in gr if g.get("applied") is False),
            # Edits to the hidden test files are overwritten before grading; edits elsewhere in the tests or to test
            # configuration could change what the hidden tests check, so they are counted.
            "edited_tests_or_config": sum(1 for g in gr if g.get("arm_edited_other_tests")
                                          or g.get("arm_edited_test_config")),
            "mean_cost_usd": (sum(costs) / len(costs)) if costs else None,
            "mean_turns": _mean([s.get("num_turns") for s in st]),
            "task_pass_rate": _mean(list(scores.get(a["id"], {}).values())),
            "judge_mean": _mean(judged),
        }
    out["arms"] = arms
    out["scores"] = scores
    return out


def _mean(xs):
    xs = [x for x in xs if isinstance(x, (int, float))]
    return sum(xs) / len(xs) if xs else None


def _f(x, pct=False, money=False):
    if x is None:
        return "–"
    if money:
        return f"${x:.2f}"
    return f"{x * 100:+.0f} pts" if pct else f"{x:.2f}"


def render(spec, provenance, tasks, result):
    rule = spec["decision_rule"]
    conf = int(round(rule.get("confidence", 0.9) * 100))
    margin_pts = rule["margin"] * 100
    L = [f"# Experiment `{spec['id']}` v{spec['version']}: report", "",
         f"**Question:** {spec['question']}", "",
         f"**Decision rule (pre-registered):** {rule['test'].replace('_', '-')} on the hidden-test pass rate against "
         f"`{rule['baseline']}`, margin {margin_pts:g} points, judged on the {conf}% bootstrap interval of the "
         f"paired per-task difference (missing or errored runs: {rule.get('missing_runs', 'exclude')})."
         + (" Each task kind must clear the rule too." if rule.get("within_kinds") else ""), "",
         "| Arm vs baseline | Tasks paired | Mean difference | " + f"{conf}% interval | Verdict |",
         "|---|---|---|---|---|"]
    for c in result["comparisons"]:
        L.append(f"| `{c['arm']}` | {c['n_tasks']} | {_f(c['mean_diff'], pct=True)} | "
                 f"{_f(c['lo'], pct=True)} to {_f(c['hi'], pct=True)} | **{c['verdict']}** |")
        for k, v in (c.get("by_kind") or {}).items():
            L.append(f"| &nbsp;&nbsp;{k} only | {v['n_tasks']} | {_f(v['mean_diff'], pct=True)} | "
                     f"{_f(v['lo'], pct=True)} to {_f(v['hi'], pct=True)} | {v['verdict']} |")
    L += ["", "\"Not shown\" means this many tasks can't tell; it is not evidence of no difference.", "",
          "## Arms", "",
          "| Arm | Runs | Graded | Passed | Task pass rate | Errored | Usage-limit | Wall cap | Diff didn't apply "
          "| Edited tests or test config | Mean reported cost | Mean turns | Judge mean (uncalibrated) |",
          "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for aid, a in result["arms"].items():
        L.append(f"| `{aid}`: {a['label']} | {a['runs']} | {a['graded']} | {a['passed']} | "
                 f"{_f(a['task_pass_rate'])} | {a['errored']} | {a['usage_limit']} | {a['wall_cap']} | "
                 f"{a['not_applied']} | {a['edited_tests_or_config']} | {_f(a['mean_cost_usd'], money=True)} | "
                 f"{_f(a['mean_turns'])} | {_f(a['judge_mean'])} |")
    L += ["", "## Per task (mean hidden-test pass over repeats)", "",
          "| Task | Kind | " + " | ".join(f"`{a['id']}`" for a in spec["arms"]) + " |",
          "|---|---|" + "---|" * len(spec["arms"])]
    for t in tasks:
        L.append(f"| {t['id']} | {t.get('kind', '')} | " + " | ".join(
            _f(result["scores"].get(a["id"], {}).get(t["id"])) for a in spec["arms"]) + " |")
    L += ["", "## Provenance", ""] + [f"- {k}: `{v}`" for k, v in provenance.items()]
    L += ["", "Caveats: hidden tests grade what the merged PR tested, so a correct alternative design can fail them; "
          "\"edited tests or test config\" counts runs that changed tests other than the hidden ones (which are "
          "overwritten) or test configuration, and deserve a look before trusting their pass; the reported cost is "
          "the agent CLI's list-price estimate, not a bill; any judge score here is uncalibrated."]
    return "\n".join(L) + "\n"


def build(spec_path, runs_dir, extra_provenance=None):
    from honto.experiments.spec import chosen_tasks, load
    spec = load(spec_path)
    spec_dir = os.path.dirname(os.path.abspath(spec_path))
    tasks = chosen_tasks(spec, spec_dir)
    recs = collect(runs_dir)
    result = analyse(spec, tasks, recs)
    prov = {"spec sha256": file_sha256(spec_path), "tasks sha256": spec["tasks"]["sha256"],
            "splits": ",".join(spec["tasks"].get("splits", ["dev"])), "runs found": len(recs)}
    prov.update(extra_provenance or {})
    return render(spec, prov, tasks, result), dict(result, provenance=prov)
