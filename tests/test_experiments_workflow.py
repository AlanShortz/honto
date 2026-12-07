"""The reusable experiment workflow's security properties, checked on its text (no YAML parser in the stdlib)."""
import os
import re
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKFLOW = os.path.join(HERE, ".github", "workflows", "experiment.yml")


def jobs(text):
    body = text.split("\njobs:\n", 1)[1]
    parts = re.split(r"^  ([a-z_-]+):\n", body, flags=re.M)
    return dict(zip(parts[1::2], parts[2::2]))


def steps(job_text):
    return re.split(r"^      - ", job_text, flags=re.M)[1:]


def step_named(job_text, prefix):
    found = [s for s in steps(job_text) if s.startswith(f"name: {prefix}")]
    assert len(found) == 1, prefix
    return found[0]


def env_block(step):
    m = re.search(r"^        env:\n((?:          .*\n)+)", step, re.M)
    return m.group(1) if m else ""


def read(path):
    with open(path) as fh:
        return fh.read()


class WorkflowTest(unittest.TestCase):
    text = read(WORKFLOW)
    J = jobs(text)

    def test_reusable_only(self):
        on = self.text.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
        self.assertEqual(re.findall(r"^  (\w+):", on, flags=re.M), ["workflow_call"])
        self.assertIn("\npermissions:\n  contents: read\n", self.text)
        self.assertNotIn("id-token", self.text)
        self.assertNotIn("write", re.sub(r"\n\s*#.*", "", self.text.split("\njobs:\n")[0].split("permissions:")[1]))

    def test_every_checkout_drops_credentials(self):
        checkouts = re.findall(r"uses: actions/checkout@v4\n\s+with: \{(.*)\}$", self.text, re.M)
        self.assertEqual(len(checkouts), len(re.findall(r"uses: actions/checkout@", self.text)))
        for c in checkouts:
            self.assertIn("persist-credentials: false", c)
        for c in (c for c in checkouts if "AlanShortz/honto" in c):
            self.assertIn('ref: "${{ inputs.harness_ref }}"', c)

    def test_secrets_only_where_needed(self):
        where = {name: re.findall(r"secrets\.(\w+)", body) for name, body in self.J.items()}
        self.assertEqual({k: v for k, v in where.items() if v},
                         {"agent": ["model_token", "model_token"], "judge": ["judge_key"]})
        agent = self.J["agent"]
        holders = [s.split("\n", 1)[0] for s in steps(agent) if "secrets." in s]
        self.assertEqual(holders, ["name: Isolation check (fails on any secret-shaped variable but the model token, "
                                   "or a credential or escape route)",
                                   "name: Run the agent (the model token only; turn and wall caps from the spec)"])

    def test_isolation_check_sees_the_agents_environment(self):
        agent = self.J["agent"]
        check = step_named(agent, "Isolation check")
        run = step_named(agent, "Run the agent")
        self.assertEqual(env_block(check), env_block(run))
        self.assertEqual(env_block(run).strip(), "HONTO_MODEL_TOKEN: ${{ secrets.model_token }}")
        self.assertIn("with_token.sh /opt/hx-run/agent.json $X/as_agent.sh python3 -I $X/hx.py envcheck", check)
        self.assertIn("with_token.sh /opt/hx-run/agent.json python3 -I $X/hx.py envcheck", check)
        self.assertIn("hx.py isolation --home /home/hxagent", check)
        self.assertIn("--wrapper $X/as_agent.sh", run)
        # The check runs before the agent, after everything that writes to the agent's home.
        order = [s.split("\n", 1)[0] for s in steps(agent)]
        self.assertLess(order.index(check.split("\n", 1)[0]), order.index(run.split("\n", 1)[0]))
        self.assertEqual(order.index(check.split("\n", 1)[0]) + 1, order.index(run.split("\n", 1)[0]))

    def test_agent_job_never_holds_the_answer(self):
        agent = self.J["agent"]
        self.assertNotIn("grade-inputs", agent)
        self.assertIn("name: agent-inputs", agent)
        pin = step_named(agent, "Pin the base")
        self.assertIn("hx.py isolate --repo target --base", pin)
        self.assertLess(pin.index("isolate"), pin.index("overlay"))
        self.assertLess(self.text.index("Budget gate"), self.text.index("Run the agent"))

    def test_agent_code_runs_as_the_experiment_user(self):
        for job in ("grade", "calibrate"):
            body = self.J[job]
            self.assertIn("as_agent.sh --create", body)
            self.assertRegex(body, r"\$X/as_agent\.sh -C /srv/hx python3 -I \$X/hx\.py grade")
        self.assertIn("as_agent.sh -C /home/hxagent/work/repo bash -c \"$SETUP\"", self.J["agent"])

    def test_judge_never_sees_the_blind_map(self):
        judge = self.J["judge"]
        run = step_named(judge, "Judge")
        self.assertIn("rm -rf map runs", run)
        self.assertIn("mv judge/blind-map.json map/", step_named(judge, "Blind the diffs"))

    def test_harness_runs_isolated(self):
        calls = re.findall(r"python3 (-I )?\S*hx\.py", self.text)
        self.assertTrue(calls)
        self.assertTrue(all(c == "-I " for c in calls))


if __name__ == "__main__":
    unittest.main()
