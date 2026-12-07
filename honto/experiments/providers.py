"""Agent providers: how to install the agent CLI, which one environment variable holds its model token, and the
headless command line. Claude Code is the only provider so far; another one is a new class with the same four
members, plus its own transcript summariser.
"""
import shlex

from honto.experiments import metrics

DEFAULT_PROMPT = ("You are working in a git repository, checked out at a past commit. Complete this task:\n\n"
                  "{ask}\n\n"
                  "Change the code in the working tree, and add or update tests as the change needs. You cannot push "
                  "or open a pull request: your working tree is collected when you finish.")


class ClaudeCode:
    name = "claude-code"
    # A subscription token from `claude setup-token`, or an API key. The agent job sees exactly one of them.
    token_envs = ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY")
    # Flags the harness owns: output parsing, permissions, isolation from the merged PR on the web, sessions.
    reserved_flags = {"-p", "--print", "--output-format", "--input-format", "--verbose", "--model", "--max-turns",
                      "--dangerously-skip-permissions", "--permission-mode", "--disallowedTools", "--disallowed-tools",
                      "--allowedTools", "--allowed-tools", "--add-dir", "--mcp-config", "--resume", "-r",
                      "--continue", "-c", "--session-id", "--settings", "--plugin-dir"}
    # The merged fix is on the web for any repository the agent can reach: no web tools.
    disallowed = ("WebFetch", "WebSearch")

    @staticmethod
    def install(version):
        return ["npm", "install", "--global", f"@anthropic-ai/claude-code@{version}"]

    @classmethod
    def argv(cls, prompt, model, max_turns, flags=()):
        return ["claude", "-p", prompt, "--model", model, "--max-turns", str(int(max_turns)),
                "--output-format", "stream-json", "--verbose", "--dangerously-skip-permissions",
                "--disallowedTools", *cls.disallowed, *flags]

    summarize_file = staticmethod(metrics.summarize_file)


PROVIDERS = {ClaudeCode.name: ClaudeCode}


def get(name):
    if name not in PROVIDERS:
        raise ValueError(f"unknown agent provider {name!r}; known: {', '.join(sorted(PROVIDERS))}")
    return PROVIDERS[name]


def flag_problems(provider, flags):
    """Arm flags that would break the harness. Flags are separate argv items, e.g. ["--effort", "high"]."""
    bad = []
    for f in flags:
        if not isinstance(f, str):
            bad.append(f"flag {f!r} is not a string")
            continue
        name = f.split("=", 1)[0]
        if name in provider.reserved_flags:
            bad.append(f"flag {name} is set by the harness")
    return bad


def render_prompt(template, ask):
    if "{ask}" not in template:
        raise ValueError("agent.prompt_template must contain {ask}")
    return template.replace("{ask}", ask)


def shell_line(argv):
    return " ".join(shlex.quote(a) for a in argv)
