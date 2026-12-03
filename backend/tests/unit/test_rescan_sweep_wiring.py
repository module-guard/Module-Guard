from threading import Event

import app.services.dispatcher as dispatcher_module
from app.services.dispatcher import InProcessScanDispatcher
from app.services.scan_service import ScanService


def test_production_dispatcher_sweeps_until_closed(sessions, settings, monkeypatch):
    monkeypatch.setattr(dispatcher_module, "RESCAN_SWEEP_SECONDS", 0.01)
    service = ScanService(sessions, settings.model_copy(update={"app_environment": "production"}))
    swept = Event()
    calls = []

    def sweep(submit, held):
        calls.append(held)
        swept.set()

    monkeypatch.setattr(service, "recover_lost_rescans", sweep)
    dispatcher = InProcessScanDispatcher(service.run, workers=1, queue_size=1)
    try:
        assert swept.wait(5)
    finally:
        dispatcher.close()
    count = len(calls)
    assert not dispatcher._sweeper.is_alive()
    assert len(calls) == count


def test_non_production_dispatcher_has_no_sweeper(sessions, settings):
    dispatcher = InProcessScanDispatcher(ScanService(sessions, settings).run, 1, 1)
    try:
        assert dispatcher._sweeper is None
    finally:
        dispatcher.close()
