"""Lint and format checks, run the same way CI runs them.

Both checks shell out to ruff as a subprocess instead of importing it, so the
failure output looks exactly like what a developer sees on the command line.
"""

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _run_ruff(*args):
    return subprocess.run(
        [sys.executable, "-m", "ruff", *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )


def test_ruff_check():
    result = _run_ruff("check", ".")
    assert result.returncode == 0, (
        f"ruff check failed:\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )


def test_ruff_format_check():
    result = _run_ruff("format", "--check", ".")
    assert result.returncode == 0, (
        f"ruff format --check failed:\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
