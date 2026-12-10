"""Lifecycle for the Azure OCI supervisor; the API never owns Docker credentials."""

import logging
import os
from pathlib import Path
from threading import Event, Thread
from uuid import UUID

from app.services.ai_oci_broker_client import BrokerRuntime
from app.services.ai_oci_test_supervisor import run

logger = logging.getLogger(__name__)


class AzureSupervisor:
    def __init__(self, settings, broker):
        self.settings = settings
        self.broker = broker
        self.stop = Event()
        self.healthy = Event()
        self.thread = Thread(target=self._run, name="azure-oci-supervisor", daemon=True)

    @classmethod
    def from_env(cls, settings):
        if os.getenv("AI_AZURE_EXECUTOR_ENABLED") != "1":
            return None
        path = Path(os.environ["AI_AZURE_BROKER_KEY_FILE"])
        stat = path.stat()
        if stat.st_mode & 0o077 or stat.st_uid != os.getuid():
            raise ValueError("Invalid broker key permissions.")
        broker = BrokerRuntime(
            Path(os.environ["AI_AZURE_BROKER_SOCKET"]),
            UUID(os.environ["AI_AZURE_SUPERVISOR_ID"]),
            path.read_text().strip(),
        )
        return cls(settings, broker)

    def start(self):
        self.thread.start()

    def _run(self):
        while not self.stop.is_set():
            try:
                if self.broker.provider() != "azure":
                    raise ValueError("Broker provider mismatch.")
                self.healthy.set()
                run(
                    self.settings, broker=self.broker, launch=True, stop=self.stop, provider="azure"
                )
            except Exception as error:
                self.healthy.clear()
                logger.error("action=azure_supervisor_failed error_type=%s", type(error).__name__)
                self.stop.wait(2)

    def ready(self):
        if not self.thread.is_alive() or self.stop.is_set() or not self.healthy.is_set():
            return False
        try:
            self.broker.runtime_identity()
            return self.broker.provider() == "azure"
        except Exception:
            return False

    def close(self):
        self.stop.set()
        self.healthy.clear()
        self.thread.join(timeout=30)
