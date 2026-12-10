from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.main import create_app
from app.services.ai_azure_supervisor import AzureSupervisor


def test_supervisor_readiness_and_shutdown(settings, monkeypatch):
    broker = SimpleNamespace(provider=lambda: "azure", runtime_identity=lambda: "runtime")
    monkeypatch.setattr(
        "app.services.ai_azure_supervisor.run",
        lambda settings, *, stop, **kwargs: stop.wait(2),
    )
    supervisor = AzureSupervisor(settings, broker)
    supervisor.start()
    assert supervisor.healthy.wait(2)
    assert supervisor.ready()
    broker.provider = lambda: "test-fake"
    assert not supervisor.ready()
    supervisor.close()
    assert not supervisor.thread.is_alive()


def test_application_starts_and_stops_azure_supervisor(settings, sessions, monkeypatch):
    state = []
    supervisor = SimpleNamespace(
        start=lambda: state.append("start"),
        close=lambda: state.append("close"),
    )
    monkeypatch.setattr(AzureSupervisor, "from_env", lambda settings: supervisor)
    app = create_app(settings, sessions)
    with TestClient(app):
        assert app.state.ai_azure_executor is supervisor
        assert state == ["start"]
    assert state == ["start", "close"]
