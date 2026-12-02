"""A leader's death does not prove a process tree has exited."""

import os
import select
import sys
from pathlib import Path
from uuid import uuid4

import pytest

from app.services.ai_worker_lease import LeaseError
from app.utils.subprocess import ProcessRunner

pytest_plugins = ["tests.test_ai_worker_lease"]


@pytest.mark.skipif(sys.platform != "linux", reason="pidfd assertion requires Linux")
def test_escaped_descendants_prevent_budget_release(prepared, tmp_path):
    store, owner, job, reservation, budget, _ = prepared
    worker = uuid4()
    token = store.claim(job, worker)
    root = Path(__file__).resolve().parents[1]
    fixture = root / "tests" / "fixtures" / "ai_tree_escape_process.py"
    result = ProcessRunner().run(
        [sys.executable, str(fixture), str(tmp_path)],
        cwd=root,
        timeout=10,
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(root)},
        output_limit=10000,
    )
    assert result.returncode == 0
    child = int((tmp_path / "child.pid").read_text())
    grandchild = int((tmp_path / "grandchild.pid").read_text())
    descriptors = [os.pidfd_open(pid) for pid in (child, grandchild)]
    try:
        assert not select.select(descriptors, [], [], 0)[0]
        store.quarantine_unconfirmed(job, worker, token=token)
        assert store.get(owner, job)["status"] == "UNKNOWN"
        assert budget.reservation(owner, reservation)["status"] == "RESERVED"
        assert budget.usage(owner)["active"] == 1
        with pytest.raises(LeaseError):
            store.claim(job, uuid4())
        with pytest.raises(LeaseError):
            store.finish_result(job, worker, token, {"total_tokens": 0}, 1)
        for fd in descriptors:
            assert select.select([fd], [], [], 12)[0] == [fd]
    finally:
        for fd in descriptors:
            os.close(fd)
