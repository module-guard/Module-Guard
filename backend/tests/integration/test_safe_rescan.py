from uuid import UUID

from conftest import prepare, register, sign_in
from sqlalchemy import select
from test_scan_retry import ManualDispatcher

from app.core.exceptions import ScanQueueFullError
from app.models import Finding, ModuleVersion, Scan, User
from app.models.enums import ScanStatus, Severity


def ready(stack, sessions):
    dispatcher = ManualDispatcher()
    client = stack(dispatcher=dispatcher)
    sign_in(client, sessions)
    result = register(client, prepare(client)["upload_id"], "rescan-demo")
    assert result.status_code == 201, result.text
    old_id = UUID(result.json()["scan_id"])
    client.scans.run(old_id)
    with sessions() as session:
        old = session.get(Scan, old_id)
        assert old.status == ScanStatus.COMPLETED
        version = session.get(ModuleVersion, old.module_version_id)
        old.commit_hash = version.commit_hash = "a" * 40
        session.add(Finding(scan_id=old_id, rule_id="OLD", severity=Severity.HIGH, title="old"))
        session.add(
            Scan(module_id=old.module_id, module_version_id=version.id, status=ScanStatus.FAILED)
        )
        session.commit()
    return client, old_id


def test_rescan_preserves_version_and_recomputes(stack, sessions, monkeypatch):
    client, old_id = ready(stack, sessions)
    with sessions() as session:
        old = session.get(Scan, old_id)
        version = session.get(ModuleVersion, old.module_version_id)
        before = (
            version.id,
            version.scan_id,
            version.commit_hash,
            version.critical_rules,
            version.high_rules,
            version.snapshot_sha256,
            version.manifest_sha256,
            version.manifest,
        )
        old_analysis = old.analysis
        count = len(session.scalars(select(Scan)).all())
    calls = []
    run = client.scans.analysis_service.run

    def tracked(*args, **kwargs):
        calls.append(True)
        return run(*args, **kwargs)

    monkeypatch.setattr(client.scans.analysis_service, "run", tracked)

    def forbidden(*args, **kwargs):
        raise AssertionError("rescan reused cached results")

    monkeypatch.setattr("app.services.scan_service.try_reuse", forbidden)
    response = client.post(f"/api/scans/{old_id}/rescan")
    assert response.status_code == 202, response.text
    new_id = UUID(response.json()["scan_id"])
    assert new_id != old_id
    assert client.post(f"/api/scans/{old_id}/rescan").json()["scan_id"] == str(new_id)
    client.scans.run(new_id)
    assert calls == [True]
    with sessions() as session:
        analysis = session.get(Scan, new_id).analysis
        assert analysis["stages"]["data_flow"]["status"] in ("COMPLETED", "PARTIAL")
    assert client.get(f"/api/scans/{new_id}").json()["status"] == "COMPLETED"
    assert client.get(f"/api/scans/{old_id}").status_code == 200
    with sessions() as session:
        old = session.get(Scan, old_id)
        version = session.get(ModuleVersion, old.module_version_id)
        assert (
            version.id,
            version.scan_id,
            version.commit_hash,
            version.critical_rules,
            version.high_rules,
            version.snapshot_sha256,
            version.manifest_sha256,
            version.manifest,
        ) == before
        assert old.analysis == old_analysis
        assert session.get(Scan, new_id).module_version_id == version.id
        assert len(session.scalars(select(Scan)).all()) == count + 1
        assert session.scalar(
            select(Finding).where(Finding.scan_id == old_id, Finding.rule_id == "OLD")
        )


def test_rescan_refuses_tampered_snapshot_and_nonowner(stack, sessions):
    client, old_id = ready(stack, sessions)
    sign_in(client, sessions, login="bob", github_id=2)
    assert client.post(f"/api/scans/{old_id}/rescan").status_code == 404
    sign_in(client, sessions)
    with sessions() as session:
        old = session.get(Scan, old_id)
        version = session.get(ModuleVersion, old.module_version_id)
        path = client.scans.snapshot_store.path(version.snapshot_sha256)
    path.write_bytes(b"tampered")
    assert client.post(f"/api/scans/{old_id}/rescan").status_code == 409


def test_concurrent_requests_return_same_scan(stack, sessions):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from app.models import User

    client, old_id = ready(stack, sessions)
    with sessions() as session:
        user = session.scalar(select(User).where(User.login == "alice"))
    barrier = Barrier(2)

    def invoke():
        barrier.wait()
        return client.scans.rescan(user, old_id)[0].scan_id

    with ThreadPoolExecutor(max_workers=2) as pool:
        ids = list(pool.map(lambda _: invoke(), range(2)))
    assert ids[0] == ids[1]
    with sessions() as session:
        scans = session.scalars(select(Scan)).all()
        assert sum((s.analysis or {}).get("rescan_of") == str(old_id) for s in scans) == 1


def test_failure_preserves_original_and_origin_is_checked(stack, sessions, monkeypatch):
    client, old_id = ready(stack, sessions)
    assert (
        client.post(
            f"/api/scans/{old_id}/rescan", headers={"Origin": "https://evil.invalid"}
        ).status_code
        == 403
    )
    with sessions() as session:
        old = session.get(Scan, old_id)
        version = session.get(ModuleVersion, old.module_version_id)
        before = (version.scan_id, version.integrity_status, version.high_rules, old.analysis)
    new_id = UUID(client.post(f"/api/scans/{old_id}/rescan").json()["scan_id"])
    with sessions() as session:
        version = session.get(ModuleVersion, session.get(Scan, old_id).module_version_id)
        client.scans.snapshot_store.path(version.snapshot_sha256).write_bytes(b"corrupt")
    client.scans.run(new_id)
    with sessions() as session:
        old = session.get(Scan, old_id)
        version = session.get(ModuleVersion, old.module_version_id)
        assert (
            version.scan_id,
            version.integrity_status,
            version.high_rules,
            old.analysis,
        ) == before
        assert session.get(Scan, new_id).status == ScanStatus.FAILED


def test_new_key_retries_failed_and_preserves_history(stack, sessions):
    client, old_id = ready(stack, sessions)
    endpoint = f"/api/scans/{old_id}/rescan"
    first = client.post(endpoint, headers={"Idempotency-Key": "one"})
    assert first.status_code == 202
    first_id = UUID(first.json()["scan_id"])
    assert client.post(endpoint, headers={"Idempotency-Key": "two"}).status_code == 409
    client.scans.mark_failed(first_id, "test failure", code="Interrupted")
    second = client.post(endpoint, headers={"Idempotency-Key": "two"})
    assert second.status_code == 202
    second_id = UUID(second.json()["scan_id"])
    assert second_id != first_id
    assert client.post(endpoint, headers={"Idempotency-Key": "one"}).json()["scan_id"] == str(
        first_id
    )
    client.scans.run(second_id)
    with sessions() as session:
        assert session.get(Scan, first_id).status == ScanStatus.FAILED
        assert session.get(Scan, second_id).status == ScanStatus.COMPLETED
        assert session.get(Scan, old_id).status == ScanStatus.COMPLETED


def test_full_queue_refused_without_record(stack, sessions):
    client, old_id = ready(stack, sessions)
    with sessions() as session:
        count = len(session.scalars(select(Scan)).all())
    client.app.state.dispatcher.full = True
    endpoint = f"/api/scans/{old_id}/rescan"
    assert client.post(endpoint, headers={"Idempotency-Key": "full"}).status_code == 503
    with sessions() as session:
        assert len(session.scalars(select(Scan)).all()) == count
    client.app.state.dispatcher.full = False
    assert client.post(endpoint, headers={"Idempotency-Key": "full"}).status_code == 202


def test_submit_failure_after_commit_is_marked_and_retryable(stack, sessions, monkeypatch):
    client, old_id = ready(stack, sessions)
    dispatcher = client.app.state.dispatcher

    def shut_down(*args, **kwargs):
        raise ScanQueueFullError("shutting down")

    monkeypatch.setattr(dispatcher, "submit", shut_down)
    endpoint = f"/api/scans/{old_id}/rescan"
    assert client.post(endpoint, headers={"Idempotency-Key": "lost"}).status_code == 503
    response = client.post(endpoint, headers={"Idempotency-Key": "lost"})
    assert response.status_code == 202
    failed_id = UUID(response.json()["scan_id"])
    with sessions() as session:
        scan = session.get(Scan, failed_id)
        assert scan.status == ScanStatus.FAILED
        assert scan.analysis["failure"]["code"] == "QueueUnavailable"
    monkeypatch.undo()
    fresh = client.post(endpoint, headers={"Idempotency-Key": "next"})
    assert fresh.status_code == 202 and fresh.json()["scan_id"] != str(failed_id)


def test_invalid_key_is_rejected_without_record(stack, sessions):
    client, old_id = ready(stack, sessions)
    with sessions() as session:
        count = len(session.scalars(select(Scan)).all())
    for key in ("x" * 129, "has space"):
        response = client.post(f"/api/scans/{old_id}/rescan", headers={"Idempotency-Key": key})
        assert response.status_code == 422
    with sessions() as session:
        assert len(session.scalars(select(Scan)).all()) == count


def test_unsubmitted_rescan_requeued_by_startup_recovery(stack, sessions):
    # The request died after commit, before dispatch: startup recovery must requeue it.
    client, old_id = ready(stack, sessions)
    with sessions() as session:
        user = session.scalar(select(User).where(User.login == "alice"))
    new_id = client.scans.rescan(user, old_id, "lost")[0].scan_id
    submitted = []
    client.scans.recover_interrupted(submitted.append)
    assert new_id in submitted
    assert client.post(f"/api/scans/{old_id}/rescan", headers={"Idempotency-Key": "lost"}).json()[
        "scan_id"
    ] == str(new_id)
    client.scans.run(new_id)
    with sessions() as session:
        assert session.get(Scan, new_id).status == ScanStatus.COMPLETED
        assert session.get(Scan, old_id).status == ScanStatus.COMPLETED
