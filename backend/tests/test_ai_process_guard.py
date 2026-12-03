"""Checks Python audit events, not native process creation or OS isolation."""

import sys
from pathlib import Path

from app.utils.subprocess import ProcessRunner


def test_python_process_creation_events_are_blocked():
    root = Path(__file__).resolve().parents[1]
    result = ProcessRunner().run(
        [sys.executable, str(root / "tests/fixtures/ai_audit_guard_process.py")],
        cwd=root,
        timeout=10,
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(root)},
        output_limit=1000,
    )
    assert result.returncode == 0 and result.stdout.strip() == "blocked"
