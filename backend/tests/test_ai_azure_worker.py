from uuid import uuid4

import pytest

from app.services.ai_worker import run_azure_job


def test_azure_worker_refuses_unattested_execution(settings, monkeypatch):
    for name in (
        "AI_AZURE_GATEWAY_URL",
        "AZURE_AI_FOUNDRY_ENDPOINT",
        "AI_OCI_NONCE",
        "AI_OCI_START_SECRET",
    ):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ValueError):
        run_azure_job(settings, uuid4(), uuid4())
