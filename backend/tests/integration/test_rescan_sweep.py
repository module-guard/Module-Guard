"""Lost-rescan recovery while the server runs: a rescan committed but never handed to a worker."""

import copy
import time
from uuid import UUID

from sqlalchemy import select
from test_safe_rescan import ready

from app.core.exceptions import ScanQueueFullError
from app.models import ModuleVersion, Scan, User
from app.models.enums import ScanStatus
from app.services.scan_service import RESCAN_LEASE_SECONDS, RESCAN_MAX_REQUEUES

LAPSED = RESCAN_LEASE_SECONDS + 1


def lost(stack, sessions, key="lost"):
    """A rescan whose request committed the record and died before dispatch."""
    client, old_id = ready(stack, sessions)
    with sessions() as session:
        user = session.scalar(select(User).where(User.login == "alice"))
    new_id = client.scans.rescan(user, old_id, key)[0].scan_id
    return client, old_id, new_id


def snapshot(sessions, old_id):
    with sessions() as session:
        old = session.get(Scan, old_id)
        version = session.get(ModuleVersion, old.module_version_id)
        failed = session.scalars(
            select(Scan).where(Scan.module_version_id == version.id, Scan.id != old_id)
        ).all()
        return (
            version.scan_id,
            version.commit_hash,
            version.high_rules,
            version.manifest,
            old.status,
            old.analysis,
            sorted((str(s.id), s.status) for s in failed if s.status == ScanStatus.FAILED),
        )


def dispatch(sessions, scan_id):
    with sessions() as session:
        scan = session.get(Scan, scan_id)
        return scan.status, (scan.analysis or {}).get("dispatch")


def test_lost_rescan_is_requeued_with_same_id_and_key(stack, sessions):
    client, old_id, new_id = lost(stack, sessions)
    before = snapshot(sessions, old_id)
    submitted = []
    client.scans.recover_lost_rescans(submitted.append, set(), now=time.time())
    assert submitted == []  # a fresh lease is never reaped
    client.scans.recover_lost_rescans(submitted.append, set(), now=time.time() + LAPSED)
    assert submitted == [new_id]
    assert dispatch(sessions, new_id)[1]["requeues"] == 1
    endpoint = f"/api/scans/{old_id}/rescan"
    replay = client.post(endpoint, headers={"Idempotency-Key": "lost"})
    assert replay.json()["scan_id"] == str(new_id)
    client.scans.run(new_id)
    assert dispatch(sessions, new_id)[0] == ScanStatus.COMPLETED
    assert "dispatch" not in client.get(f"/api/scans/{new_id}").text
    after = snapshot(sessions, old_id)
    assert after[:6] == before[:6] and set(before[6]) <= set(after[6])


def test_held_rescan_is_renewed_not_reaped(stack, sessions):
    client, _, new_id = lost(stack, sessions)
    other = copy.copy(client.scans)
    other.worker_id = "other-process"
    later = time.time() + LAPSED
    client.scans.recover_lost_rescans(lambda _: None, {new_id}, now=later)
    lease = dispatch(sessions, new_id)[1]
    assert lease["at"] == later and lease["owner"] == client.scans.worker_id
    submitted = []
    other.recover_lost_rescans(submitted.append, set(), now=later + 1)
    assert submitted == []


def test_running_rescan_is_never_touched(stack, sessions):
    client, _, new_id = lost(stack, sessions)
    with sessions() as session:
        scan = session.get(Scan, new_id)
        scan.status = ScanStatus.SCANNING
        scan.analysis = {**scan.analysis, "runtime": {"owner": "dead", "heartbeat": 1.0}}
        session.commit()
    before = dispatch(sessions, new_id)
    submitted = []
    client.scans.recover_lost_rescans(submitted.append, set(), now=time.time() + 10**6)
    assert submitted == [] and dispatch(sessions, new_id) == before


def test_duplicate_submission_runs_analysis_once(stack, sessions, monkeypatch):
    client, _, new_id = lost(stack, sessions)
    calls = []
    run = client.scans.analysis_service.run

    def tracked(*args, **kwargs):
        calls.append(True)
        return run(*args, **kwargs)

    monkeypatch.setattr(client.scans.analysis_service, "run", tracked)
    client.scans.run(new_id)  # the original submit
    client.scans.run(new_id)  # a sweep's requeue arriving late
    assert len(calls) == 1
    assert dispatch(sessions, new_id)[0] == ScanStatus.COMPLETED


def test_full_queue_keeps_scan_then_fails_out(stack, sessions):
    client, old_id, new_id = lost(stack, sessions)
    before = snapshot(sessions, old_id)

    def full(_):
        raise ScanQueueFullError("full")

    now = time.time()
    for attempt in range(1, RESCAN_MAX_REQUEUES + 1):
        now += LAPSED
        client.scans.recover_lost_rescans(full, set(), now=now)
        status, lease = dispatch(sessions, new_id)
        assert status == ScanStatus.QUEUED and lease["requeues"] == attempt
    endpoint = f"/api/scans/{old_id}/rescan"
    assert client.post(endpoint, headers={"Idempotency-Key": "next"}).status_code == 409
    client.scans.recover_lost_rescans(full, set(), now=now + LAPSED)
    with sessions() as session:
        scan = session.get(Scan, new_id)
        assert scan.status == ScanStatus.FAILED
        assert scan.analysis["failure"]["code"] == "QueueUnavailable"
    fresh = client.post(endpoint, headers={"Idempotency-Key": "next"})
    assert fresh.status_code == 202 and fresh.json()["scan_id"] != str(new_id)
    replay = client.post(endpoint, headers={"Idempotency-Key": "lost"})
    assert replay.json()["scan_id"] == str(new_id)
    after = snapshot(sessions, old_id)
    assert after[:6] == before[:6] and (str(new_id), ScanStatus.FAILED) in after[6]


def test_rescan_without_lease_falls_back_to_creation_time(stack, sessions):
    client, _, new_id = lost(stack, sessions)
    with sessions() as session:
        scan = session.get(Scan, new_id)
        scan.analysis = {k: v for k, v in scan.analysis.items() if k != "dispatch"}
        session.commit()
    submitted = []
    client.scans.recover_lost_rescans(submitted.append, set(), now=time.time())
    assert submitted == []
    client.scans.recover_lost_rescans(submitted.append, set(), now=time.time() + LAPSED)
    assert submitted == [new_id]


def test_non_rescan_queued_scan_is_ignored(stack, sessions):
    client, old_id, _ = lost(stack, sessions)
    with sessions() as session:
        old = session.get(Scan, old_id)
        plain = Scan(module_id=old.module_id, status=ScanStatus.QUEUED)
        session.add(plain)
        session.commit()
        plain_id = plain.id
    submitted = []
    client.scans.recover_lost_rescans(submitted.append, set(), now=time.time() + 10**6)
    assert UUID(str(plain_id)) not in submitted
