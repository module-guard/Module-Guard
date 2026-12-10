"""Azure AI Foundry (OpenAI v1 Responses) transport, tested without network access."""

import json

import httpx
import pytest

from app.ai.harness import run_analysis
from app.ai.provider import OpenAIConfig, OpenAIProvider, ProviderError, azure_base_url
from tests.test_ai_harness import MockProvider, context, risk

ENV = (
    "LLM_PROVIDER",
    "AZURE_AI_FOUNDRY_ENDPOINT",
    "AZURE_AI_FOUNDRY_API_KEY",
    "AZURE_AI_FOUNDRY_MODEL",
    "OPENAI_API_KEY",
    "LLM_MODEL",
)


@pytest.fixture
def clean_env(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in ENV:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def azure_config(**overrides):
    values = {
        "model": "gpt-oss-120b",
        "api_key": "example-azure-key",
        "base_url": "https://example.openai.azure.com/openai/v1",
        "flavor": "azure",
        "retries": 0,
    }
    return OpenAIConfig(**{**values, **overrides})


def test_azure_config_from_env(clean_env, tmp_path):
    clean_env.setenv("LLM_PROVIDER", "azure")
    (tmp_path / ".env").write_text(
        "AZURE_AI_FOUNDRY_ENDPOINT=https://example.services.ai.azure.com/\n"
        "AZURE_AI_FOUNDRY_API_KEY=example-azure-key\n"
        "AZURE_AI_FOUNDRY_MODEL=gpt-oss-120b\n"
    )
    config = OpenAIConfig.from_env()
    assert config.flavor == "azure"
    assert config.model == "gpt-oss-120b"
    assert config.base_url == "https://example.services.ai.azure.com/openai/v1"
    assert "example-azure-key" not in repr(config)
    clean_env.setenv("AZURE_AI_FOUNDRY_MODEL", "other-deployment")
    assert OpenAIConfig.from_env().model == "other-deployment"


@pytest.mark.parametrize(
    "missing,message",
    [
        ("AZURE_AI_FOUNDRY_ENDPOINT", "ENDPOINT"),
        ("AZURE_AI_FOUNDRY_API_KEY", "API 키"),
        ("AZURE_AI_FOUNDRY_MODEL", "MODEL"),
    ],
)
def test_azure_config_requires_each_variable(clean_env, missing, message):
    clean_env.setenv("LLM_PROVIDER", "azure")
    clean_env.setenv("AZURE_AI_FOUNDRY_ENDPOINT", "https://example.openai.azure.com")
    clean_env.setenv("AZURE_AI_FOUNDRY_API_KEY", "example-azure-key")
    clean_env.setenv("AZURE_AI_FOUNDRY_MODEL", "gpt-oss-120b")
    clean_env.setenv(missing, "")
    with pytest.raises(ProviderError, match=message):
        OpenAIConfig.from_env()


def test_default_provider_is_still_openai(clean_env):
    clean_env.setenv("OPENAI_API_KEY", "example-value")
    clean_env.setenv("LLM_MODEL", "example-model")
    config = OpenAIConfig.from_env()
    assert (config.flavor, config.base_url) == ("openai", "https://api.openai.com/v1")
    clean_env.setenv("LLM_PROVIDER", "other")
    with pytest.raises(ProviderError, match="LLM_PROVIDER"):
        OpenAIConfig.from_env()


@pytest.mark.parametrize(
    "endpoint,expected",
    [
        ("https://example.openai.azure.com", "https://example.openai.azure.com/openai/v1"),
        (
            "https://Example.openai.azure.com/openai/v1/",
            "https://example.openai.azure.com/openai/v1",
        ),
        (
            "https://example.cognitiveservices.azure.com/",
            "https://example.cognitiveservices.azure.com/openai/v1",
        ),
    ],
)
def test_azure_endpoint_normalized(endpoint, expected):
    assert azure_base_url(endpoint) == expected


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://example.openai.azure.com",
        "https://api.openai.com/v1",
        "https://example.openai.azure.com.evil.example",
        "https://user:pw@example.openai.azure.com",
        "https://example.openai.azure.com:8443",
        "https://example.services.ai.azure.com/api/projects/demo",
        "https://example.openai.azure.com/openai/v1?x=1",
    ],
)
def test_azure_endpoint_rejects_other_destinations(endpoint):
    with pytest.raises(ProviderError):
        azure_base_url(endpoint)


def test_azure_request_shape_and_no_token_count_call():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"status": "completed", "output": [], "usage": {}})

    provider = OpenAIProvider(azure_config(), transport=httpx.MockTransport(handler))
    provider.respond({"input": "hi", "max_output_tokens": 10}, 5)
    assert len(seen) == 1
    request = seen[0]
    assert str(request.url) == "https://example.openai.azure.com/openai/v1/responses"
    assert request.headers["api-key"] == "example-azure-key"
    assert "authorization" not in request.headers
    body = json.loads(request.content)
    assert body["model"] == "gpt-oss-120b" and body["store"] is False


def test_azure_local_input_bound_blocks_before_sending():
    def handler(request):
        raise AssertionError("must not send")

    provider = OpenAIProvider(
        azure_config(max_input_tokens=1100), transport=httpx.MockTransport(handler)
    )
    with pytest.raises(ProviderError, match="입력 토큰"):
        provider.respond({"input": "x" * 200, "max_output_tokens": 10}, 5)


def test_azure_guard_receives_local_upper_bound():
    payload = {"input": "hello", "max_output_tokens": 10}
    observed = []

    def handler(request):
        return httpx.Response(200, json={"status": "completed", "output": [], "usage": {}})

    provider = OpenAIProvider(azure_config(), transport=httpx.MockTransport(handler))
    provider.respond_with_guard(payload, 5, lambda tokens, output: observed.append(tokens))
    serialized = json.dumps(
        {"input": "hello", "model": "gpt-oss-120b"}, ensure_ascii=False, separators=(",", ":")
    )
    assert observed == [len(serialized.encode()) + 1024]


def test_azure_http_error_keeps_status_but_not_body():
    def handler(request):
        return httpx.Response(404, text="sensitive upstream body")

    provider = OpenAIProvider(azure_config(), transport=httpx.MockTransport(handler))
    with pytest.raises(ProviderError) as error:
        provider.respond({"input": "hi", "max_output_tokens": 10}, 5)
    assert error.value.status_code == 404
    assert "sensitive" not in str(error.value)


def test_harness_runs_unchanged_through_azure_transport(tmp_path):
    ctx, finding = context(tmp_path)
    fake = MockProvider(risk(finding))

    def handler(request):
        assert request.url.host == "example.openai.azure.com"
        payload = json.loads(request.content)
        payload.pop("model")
        payload.pop("store")
        return httpx.Response(200, json=fake.respond(payload, 5))

    provider = OpenAIProvider(azure_config(), transport=httpx.MockTransport(handler))
    report = run_analysis(ctx, provider)
    assert report["tool_calls"] == ["get_neighbors"]
    assert report["risks"][0]["evidence_status"] == "VERIFIED"
    assert report["events"][-1] == "COMPLETED"


def _sent_bodies(payload):
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"status": "completed", "output": [], "usage": {}})

    provider = OpenAIProvider(azure_config(), transport=httpx.MockTransport(handler))
    provider.respond(payload, 5)
    return bodies[0]


def test_azure_requires_tool_until_a_tool_result_exists():
    tools = [{"type": "function", "name": "get_resource", "parameters": {}}]
    text = {"format": {"type": "json_schema", "name": "r", "strict": True, "schema": {}}}
    first = _sent_bodies({"input": [], "tools": tools, "text": text, "max_output_tokens": 10})
    assert first["tool_choice"] == "required"
    assert "text" not in first
    later = _sent_bodies(
        {
            "input": [{"type": "function_call_output", "call_id": "1", "output": "{}"}],
            "tools": tools,
            "text": text,
            "max_output_tokens": 10,
        }
    )
    assert "tool_choice" not in later
    assert later["text"] == text
    explicit = _sent_bodies(
        {"input": [], "tools": tools, "tool_choice": "auto", "max_output_tokens": 10}
    )
    assert explicit["tool_choice"] == "auto"
    assert "tool_choice" not in _sent_bodies({"input": "hi", "max_output_tokens": 10})


def test_openai_flavor_request_is_unchanged():
    bodies = []

    def handler(request):
        if request.url.path.endswith("/input_tokens"):
            return httpx.Response(200, json={"input_tokens": 5})
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"status": "completed", "output": [], "usage": {}})

    config = OpenAIConfig(model="m", api_key="k", retries=0)
    tools = [{"type": "function", "name": "get_resource", "parameters": {}}]
    OpenAIProvider(config, transport=httpx.MockTransport(handler)).respond(
        {"input": [], "tools": tools, "max_output_tokens": 10}, 5
    )
    assert "tool_choice" not in bodies[0]
