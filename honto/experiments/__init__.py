"""Bounded A/B experiments on your own recent pull requests, run in your own CI under your own model account.

Experimental (milestone 1). Standard library only, like the audit. Nothing in this package calls a model or the
network: it selects tasks from local git history, writes the agent job's inputs, checks isolation, grades with your
test command and writes the report. The agent itself runs in your GitHub Actions (see docs/experiments.md).

    python3 -m honto.experiments --help
"""
