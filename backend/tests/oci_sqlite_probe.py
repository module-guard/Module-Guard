"""Test-only probe: does a committed cancel reach another process's long-lived connection?

Roles are synchronised only by sentinel files (no sleeps decide the outcome):

  setup   create the DB, a claimed job, and ids.json
  holder  the "Worker": opens a pooled connection, heartbeats, signals ready, waits for go,
          then reads the job and heartbeats again, recording what it saw
  cancel  the "Supervisor": waits for ready, commits request_cancel, signals go
  race    setup + holder in a child process + cancel in the parent (one filesystem)

It imports no pytest so it can run inside the repository image. It never starts Terraform,
a model client or a subprocess.
"""

import json
import multiprocessing
import sys
import time
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.ai.storage import RunStore
from app.core.database import Base
from app.models import ai_worker_job  # noqa: F401  (registers the table)
from app.services.ai_budget import AIBudgetService
from app.services.ai_worker_lease import AILeaseStore, LeaseError

MODEL = "gpt-5-mini-2025-08-07"


def _store(directory):
    engine = create_engine(f"sqlite:///{Path(directory) / 'probe.sqlite'}")
    factory = sessionmaker(engine, expire_on_commit=False)
    return engine, factory, AILeaseStore(factory)


def _wait(path, seconds=60):
    deadline = time.monotonic() + seconds
    while not Path(path).exists():
        if time.monotonic() > deadline:
            raise SystemExit(f"timeout waiting for {path}")
        time.sleep(0.01)


def setup(directory):
    engine, factory, store = _store(directory)
    Base.metadata.create_all(engine)
    budget, owner = AIBudgetService(factory), uuid4()
    budget.create_account(owner, budget_limit=10000, request_limit=2, active_limit=1)
    with factory.begin() as session:
        run = RunStore(session).create(
            owner_id=owner, scan_id=uuid4(), module_id=uuid4(), version_id=uuid4(),
            source_digest="a" * 64, key="b" * 64, provider="test-probe", model=MODEL,
            prompt_version="1", harness_version="1", validation_version="1",
        )  # fmt: skip
    reservation = budget.reserve(
        owner_id=owner,
        run_id=run,
        request_key="probe",
        model=MODEL,
        input_limit=100,
        output_limit=10,
    )
    job, worker = store.enqueue(owner, run, reservation), uuid4()
    fence = store.claim(job, worker, ttl=120)
    ids = {k: str(v) for k, v in dict(owner=owner, job=job, worker=worker, fence=fence).items()}
    (Path(directory) / "ids.json").write_text(json.dumps(ids))
    engine.dispose()


def holder(directory):
    d = Path(directory)
    ids = {k: UUID(v) for k, v in json.loads((d / "ids.json").read_text()).items()}
    engine, _, store = _store(d)
    before = store.get(ids["owner"], ids["job"])["cancel_requested"]
    store.heartbeat(ids["job"], ids["worker"], ids["fence"], ttl=120)  # pooled connection is warm
    (d / "ready").write_text("1")
    _wait(d / "go")
    seen = store.get(ids["owner"], ids["job"])["cancel_requested"]
    try:
        store.heartbeat(ids["job"], ids["worker"], ids["fence"], ttl=120)
        heartbeat = "ACCEPTED"
    except LeaseError:
        heartbeat = "REJECTED"
    engine.dispose()
    (d / "result.json").write_text(
        json.dumps({"before": before, "saw_cancel": seen, "heartbeat": heartbeat})
    )


def cancel(directory):
    d = Path(directory)
    ids = {k: UUID(v) for k, v in json.loads((d / "ids.json").read_text()).items()}
    engine, _, store = _store(d)
    _wait(d / "ready")
    store.request_cancel(ids["owner"], ids["job"])
    assert (
        store.get(ids["owner"], ids["job"])["cancel_requested"] is True
    )  # committed and visible here
    engine.dispose()
    (d / "go").write_text("1")


def final_state(directory):
    ids = {k: UUID(v) for k, v in json.loads((Path(directory) / "ids.json").read_text()).items()}
    engine, _, store = _store(directory)
    state = store.get(ids["owner"], ids["job"])
    engine.dispose()
    return {"final_cancel_requested": state["cancel_requested"], "status": state["status"]}


def race(directory):
    setup(directory)
    child = multiprocessing.get_context("spawn").Process(target=holder, args=(str(directory),))
    child.start()
    cancel(directory)
    child.join(90)
    return {**json.loads((Path(directory) / "result.json").read_text()), **final_state(directory)}


if __name__ == "__main__":
    outcome = {"setup": setup, "holder": holder, "cancel": cancel, "race": race}[sys.argv[1]](
        sys.argv[2]
    )
    if outcome is not None:
        print(json.dumps(outcome))
