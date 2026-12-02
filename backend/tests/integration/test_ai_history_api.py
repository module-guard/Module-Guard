from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.ai.storage import RunStore, metadata
from app.api.dependencies import get_session
from app.api.routes import ai_analysis
from app.auth.dependencies import current_user, verify_origin


def test_ai_preflight_allows_required_headers_only_from_allowed_origin(stack):
    client = stack()
    path = f"/api/scans/{uuid4()}/ai-analyses"
    headers = {
        "Origin": "http://localhost:3000",
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type,idempotency-key",
    }
    response = client.options(path, headers=headers)
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == headers["Origin"]
    allowed = response.headers["access-control-allow-headers"].lower()
    assert "content-type" in allowed and "idempotency-key" in allowed
    denied = client.options(path, headers={**headers, "Origin": "http://untrusted.invalid"})
    assert denied.status_code == 400
    assert "access-control-allow-origin" not in denied.headers
    assert (
        client.options(
            path, headers={**headers, "Access-Control-Request-Headers": "x-unapproved"}
        ).status_code
        == 400
    )


def test_history_detail_and_start_disabled(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    metadata.create_all(engine)
    owner, scan = uuid4(), uuid4()
    with Session(engine) as session:
        store = RunStore(session)
        run = store.create(
            owner_id=owner,
            scan_id=scan,
            module_id=uuid4(),
            version_id=uuid4(),
            source_digest="a" * 64,
            key="b" * 64,
            provider="test",
            model="mock",
            prompt_version="1",
            harness_version="1",
            validation_version="1",
        )
        store.complete(owner, run, {"total_tokens": 3, "risks": []}, 10)
        session.commit()
    app = FastAPI()
    app.include_router(ai_analysis.router)

    def db():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = db
    app.dependency_overrides[current_user] = lambda: SimpleNamespace(id=owner)
    app.dependency_overrides[verify_origin] = lambda: None
    monkeypatch.setattr(ai_analysis, "_visible", lambda *args: None)
    with TestClient(app) as client:
        path = f"/scans/{scan}/ai-analyses"
        assert client.get(path).json()[0]["id"] == str(run)
        assert client.get(f"{path}/{run}").json()["report"]["total_tokens"] == 3
        assert client.post(path).status_code == 503
        app.dependency_overrides[current_user] = lambda: SimpleNamespace(id=uuid4())
        assert client.get(f"{path}/{run}").status_code == 404


def test_private_scan_visibility_and_csrf(stack, sessions):
    from tests.conftest import publish, sign_in

    client = stack()
    metadata.create_all(sessions.kw["bind"])
    sign_in(client, sessions)
    created, _ = publish(client, visibility="PRIVATE")
    path = f"/api/scans/{created['scan_id']}/ai-analyses"
    assert client.get(path).status_code == 200
    assert client.post(path, headers={"Origin": "http://untrusted.invalid"}).status_code == 403
    assert client.post(path, headers={"Origin": "http://localhost:3000"}).status_code == 503
    sign_in(client, sessions, "bob", 2)
    assert client.get(path).status_code == 404
    assert client.post(path, headers={"Origin": "http://localhost:3000"}).status_code == 404
