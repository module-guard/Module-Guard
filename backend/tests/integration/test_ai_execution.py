import json
import time

from app.services.ai_execution import MockAIExecutor
from tests.conftest import publish, sign_in


class EvidenceMock:
    def __init__(self, context):
        self.context = context
        self.calls = 0

    def respond(self, payload, timeout):
        self.calls += 1
        finding = next(f for f in self.context.findings if f.scanner == "checkov" and f.resource)
        node = next(n for n in self.context.graph.nodes if n.address == finding.resource)
        if self.calls == 1:
            output = [
                {
                    "type": "function_call",
                    "name": "get_resource",
                    "call_id": "call",
                    "arguments": json.dumps({"node_id": node.id}),
                }
            ]
        else:
            risk = {
                "risk_id": "mock-risk",
                "title": "Mock risk",
                "path": [node.id],
                "source_file": node.file_path,
                "line_start": node.line_start,
                "line_end": node.line_start,
                "finding_ids": [str(finding.id)],
                "condition": "mock condition",
                "reasoning": "mock inference",
                "recommendation": "review",
            }
            output = [
                {
                    "type": "message",
                    "content": [
                        {
                            "type": "output_text",
                            "text": json.dumps({"summary": "Mock result", "risks": [risk]}),
                        }
                    ],
                }
            ]
        return {"status": "completed", "usage": {"total_tokens": 10}, "output": output}


def test_post_worker_harness_db_get(stack, sessions, settings):
    from fastapi.testclient import TestClient

    from app.main import create_app

    initial = stack()
    sign_in(initial, sessions)
    created, _ = publish(initial, visibility="PRIVATE")
    app = create_app(
        settings,
        sessions,
        initial.scans,
        publish_service=initial.publish,
        ai_mock_provider_factory=EvidenceMock,
    )
    path = f"/api/scans/{created['scan_id']}/ai-analyses"
    with TestClient(app) as client:
        sign_in(client, sessions)
        response = client.post(path, headers={"Origin": "http://localhost:3000"})
        assert response.status_code == 202, response.text
        assert response.json()["mode"] == "MOCK"
        run_id = response.json()["id"]
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            result = client.get(f"{path}/{run_id}")
            assert result.status_code == 200
            data = result.json()
            if data["status"] != "RUNNING":
                break
            time.sleep(0.01)
        assert data["status"] == "COMPLETED", data
        assert data["provider"] == "mock"
        assert data["report"]["analysis_mode"] == "MOCK"
        assert data["report"]["tool_calls"] == ["get_resource"]
        assert data["report"]["risks"][0]["evidence_status"] == "VERIFIED"
        assert data["total_tokens"] == 20
        sign_in(client, sessions, "bob", 2)
        assert client.get(f"{path}/{run_id}").status_code == 404


def test_concurrent_duplicate_and_failure(stack, sessions):
    from threading import Event

    started, release = Event(), Event()

    class BlockingFailure:
        def respond(self, payload, timeout):
            started.set()
            if not release.wait(5):
                raise RuntimeError("mock timeout")
            raise RuntimeError("private upstream details")

    client = stack()
    sign_in(client, sessions)
    created, _ = publish(client, visibility="PRIVATE")
    executor = MockAIExecutor(sessions, client.scans.snapshot_store, lambda ctx: BlockingFailure())
    competing = MockAIExecutor(sessions, client.scans.snapshot_store, lambda ctx: BlockingFailure())
    client.app.state.ai_mock_executor = executor
    path = f"/api/scans/{created['scan_id']}/ai-analyses"
    try:
        first = client.post(path, headers={"Origin": "http://localhost:3000"})
        assert first.status_code == 202
        assert started.wait(3)
        assert client.post(path, headers={"Origin": "http://localhost:3000"}).status_code == 503
        client.app.state.ai_mock_executor = competing
        assert client.post(path, headers={"Origin": "http://localhost:3000"}).status_code == 409
        release.set()
        executor.close()
        result = client.get(f"{path}/{first.json()['id']}").json()
        assert result["status"] == "FAILED"
        assert result["error_code"] == "MOCK_ANALYSIS_FAILED"
        assert "private upstream" not in str(result)
    finally:
        release.set()
        competing.close()
        del client.app.state.ai_mock_executor


def test_recovery_marks_recent_mock_jobs_failed(sessions, settings):
    from uuid import uuid4

    from fastapi.testclient import TestClient

    from app.ai.storage import RunStore
    from app.main import create_app

    owner, scan = uuid4(), uuid4()
    with sessions.begin() as session:
        run = RunStore(session).create(
            owner_id=owner,
            scan_id=scan,
            module_id=uuid4(),
            version_id=uuid4(),
            source_digest="a" * 64,
            key="b" * 64,
            provider="mock",
            model="mock-test-only",
            prompt_version="1",
            harness_version="1",
            validation_version="1",
        )
    app = create_app(settings, sessions, ai_mock_provider_factory=lambda ctx: None)
    with TestClient(app):
        with sessions() as session:
            recovered = RunStore(session).get(owner, scan, run)
            assert recovered["status"] == "FAILED"
            assert recovered["error_code"] == "INTERRUPTED"


def test_mock_provider_rejected_in_production(settings, sessions):
    import pytest

    from app.main import create_app

    production = settings.model_copy(update={"app_environment": "production"})
    with pytest.raises(ValueError, match="only available"):
        create_app(production, sessions, ai_mock_provider_factory=lambda ctx: EvidenceMock(ctx))


def test_mock_timeout_marks_failure_and_releases_slot(stack, sessions):
    class TimedOut:
        def respond(self, payload, timeout):
            raise TimeoutError("simulated timeout")

    client = stack()
    sign_in(client, sessions)
    created, _ = publish(client, visibility="PRIVATE")
    executor = MockAIExecutor(sessions, client.scans.snapshot_store, lambda ctx: TimedOut())
    client.app.state.ai_mock_executor = executor
    path = f"/api/scans/{created['scan_id']}/ai-analyses"
    try:
        first = client.post(path, headers={"Origin": "http://localhost:3000"})
        assert first.status_code == 202
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            data = client.get(f"{path}/{first.json()['id']}").json()
            if data["status"] != "RUNNING":
                break
            time.sleep(0.01)
        assert data["status"] == "FAILED"
        second = client.post(path, headers={"Origin": "http://localhost:3000"})
        assert second.status_code == 202
    finally:
        executor.close()
        del client.app.state.ai_mock_executor


def test_real_provider_is_never_run_by_mock_worker(stack, sessions, monkeypatch):
    from app.ai.provider import OpenAIConfig, OpenAIProvider

    called = []
    monkeypatch.setattr(OpenAIProvider, "respond", lambda *args: called.append(True))
    client = stack()
    sign_in(client, sessions)
    created, _ = publish(client, visibility="PRIVATE")
    provider = OpenAIProvider(OpenAIConfig("example-model", "example-placeholder"))
    executor = MockAIExecutor(sessions, client.scans.snapshot_store, lambda ctx: provider)
    client.app.state.ai_mock_executor = executor
    path = f"/api/scans/{created['scan_id']}/ai-analyses"
    try:
        response = client.post(path, headers={"Origin": "http://localhost:3000"})
        assert response.status_code == 202
        executor.close()
        result = client.get(f"{path}/{response.json()['id']}").json()
        assert result["status"] == "FAILED"
        assert called == []
    finally:
        del client.app.state.ai_mock_executor
