"""Launcher for `python3 -I .../honto/experiments/hx.py <command>`.

Isolated mode (-I) keeps the current directory, PYTHONPATH and user site-packages off sys.path, so a repository
under test can't shadow a module the harness imports. This file puts only the harness's own root back.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from honto.experiments.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
