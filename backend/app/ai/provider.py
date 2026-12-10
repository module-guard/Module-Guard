"""Responses API transport; no network request is made until explicitly invoked.

Two backends share one request flow: OpenAI (default) and Azure AI Foundry's
OpenAI-compatible v1 endpoint, selected with ``LLM_PROVIDER``.
"""

import json
import os
import time
from dataclasses import dataclass, field
from typing import Protocol
from urllib.parse import urlsplit

import httpx
from dotenv import dotenv_values

OPENAI_BASE_URL = "https://api.openai.com/v1"
# Hosts of Azure AI Foundry / Azure OpenAI resources. The API key is sent only here.
AZURE_HOST_SUFFIXES = (
    ".openai.azure.com",
    ".services.ai.azure.com",
    ".cognitiveservices.azure.com",
)
# Azure does not serve /responses/input_tokens (404). Its input is bounded locally instead:
# every token covers at least one UTF-8 byte of the serialized request, plus a margin for
# the model's own prompt framing of instructions, tools and schema.
LOCAL_COUNT_MARGIN = 1024


class ProviderError(Exception):
    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        # Upstream HTTP status only; the upstream body is never kept.
        self.status_code = status_code


class Provider(Protocol):
    def respond(self, payload: dict, timeout: float) -> dict: ...


def _env(name: str, values: dict) -> str:
    # Match Settings' working-directory .env convention without mutating
    # process environment; explicit environment variables take precedence.
    return os.environ.get(name, values.get(name) or "")


def azure_base_url(endpoint: str) -> str:
    """Normalize a Foundry resource endpoint to its ``/openai/v1`` base URL."""
    parts = urlsplit(endpoint.strip())
    host = (parts.hostname or "").lower()
    path = parts.path.rstrip("/")
    if (
        parts.scheme != "https"
        or parts.username
        or parts.password
        or parts.port not in (None, 443)
        or parts.query
        or parts.fragment
        or not host.endswith(AZURE_HOST_SUFFIXES)
        or path not in ("", "/openai/v1")
    ):
        raise ProviderError(
            "AZURE_AI_FOUNDRY_ENDPOINT는 https://<리소스>.openai.azure.com 또는 "
            "https://<리소스>.services.ai.azure.com 형식의 리소스 엔드포인트여야 합니다."
        )
    return f"https://{host}/openai/v1"


def _azure_first_turn(request: dict) -> dict:
    """Make gpt-oss call a graph tool before it may write the report.

    The harness rejects a report written without graph exploration. On Azure,
    gpt-oss-120b skips tool calls (even with tool_choice=required) while a
    json_schema text format is present. Until the conversation holds a tool
    result, the request therefore forces a tool call and leaves out the text
    format; every later request keeps the harness's structured-output schema.
    An explicit tool_choice from the caller is never overridden.
    """
    if not request.get("tools") or "tool_choice" in request:
        return request
    items = request.get("input")
    if isinstance(items, list) and any(
        isinstance(item, dict) and item.get("type") == "function_call_output" for item in items
    ):
        return request
    adjusted = {key: value for key, value in request.items() if key != "text"}
    adjusted["tool_choice"] = "required"
    return adjusted


@dataclass(frozen=True)
class OpenAIConfig:
    model: str
    api_key: str = field(repr=False)
    retries: int = 2
    max_input_tokens: int = 12000
    max_output_tokens: int = 4000
    base_url: str = OPENAI_BASE_URL
    # "openai": Authorization Bearer and server-side input token count.
    # "azure": api-key header and a local upper bound for input tokens.
    flavor: str = "openai"

    @classmethod
    def from_env(cls):
        """Select the provider with LLM_PROVIDER (openai by default, or azure)."""
        values = dotenv_values(".env", interpolate=False)
        name = _env("LLM_PROVIDER", values).strip().lower() or "openai"
        if name == "azure":
            return cls.azure_from_env(values)
        if name != "openai":
            raise ProviderError("LLM_PROVIDER는 openai 또는 azure여야 합니다.")
        key = _env("OPENAI_API_KEY", values)
        model = _env("LLM_MODEL", values)
        if not key:
            raise ProviderError("AI 분석 기능을 사용하려면 LLM API 키 설정이 필요합니다.")
        if not model:
            raise ProviderError("LLM_MODEL 설정이 필요합니다.")
        return cls(model=model, api_key=key)

    @classmethod
    def azure_from_env(cls, values: dict | None = None):
        values = dotenv_values(".env", interpolate=False) if values is None else values
        endpoint = _env("AZURE_AI_FOUNDRY_ENDPOINT", values)
        key = _env("AZURE_AI_FOUNDRY_API_KEY", values)
        model = _env("AZURE_AI_FOUNDRY_MODEL", values)
        if not endpoint:
            raise ProviderError("AZURE_AI_FOUNDRY_ENDPOINT 설정이 필요합니다.")
        if not key:
            raise ProviderError("AI 분석 기능을 사용하려면 LLM API 키 설정이 필요합니다.")
        if not model:
            raise ProviderError("AZURE_AI_FOUNDRY_MODEL(배포 이름) 설정이 필요합니다.")
        return cls(model=model, api_key=key, base_url=azure_base_url(endpoint), flavor="azure")


class OpenAIProvider:
    def __init__(self, config: OpenAIConfig, transport=None):
        if config.flavor not in ("openai", "azure"):
            raise ProviderError("지원하지 않는 LLM Provider입니다.")
        self.config = config
        self.transport = transport

    def _headers(self) -> dict:
        if self.config.flavor == "azure":
            return {"api-key": self.config.api_key}
        return {"Authorization": f"Bearer {self.config.api_key}"}

    def _count_input_tokens(self, count_request: dict, timeout: float) -> int:
        if self.config.flavor == "azure":
            serialized = json.dumps(count_request, ensure_ascii=False, separators=(",", ":"))
            return len(serialized.encode("utf-8")) + LOCAL_COUNT_MARGIN
        with httpx.Client(transport=self.transport, timeout=timeout) as client:
            count_response = client.post(
                f"{self.config.base_url}/responses/input_tokens",
                headers=self._headers(),
                json=count_request,
            )
        count_response.raise_for_status()
        return count_response.json().get("input_tokens")

    def respond(self, payload: dict, timeout: float) -> dict:
        return self.respond_with_guard(payload, timeout, lambda _input, _output: None)

    def respond_with_guard(self, payload: dict, timeout: float, guard) -> dict:
        if timeout <= 0:
            raise ProviderError("AI 분석 시간이 초과되었습니다.")
        output_limit = payload.get("max_output_tokens")
        if (
            type(output_limit) is not int
            or not 1 <= output_limit <= self.config.max_output_tokens
            or self.config.max_input_tokens < 1
        ):
            raise ProviderError("LLM 토큰 한도 설정이 올바르지 않습니다.")
        request = {**payload, "model": self.config.model, "store": False}
        if self.config.flavor == "azure":
            request = _azure_first_turn(request)
        deadline = time.monotonic() + timeout
        # Count the same instructions, input, tool and structured-output schema
        # as the subsequent response request. Never use server-side conversation
        # state: an implicit context could invalidate the measured budget.
        allowed = {"instructions", "input", "tools", "tool_choice", "text", "reasoning"}
        if set(payload) - allowed - {"max_output_tokens"}:
            raise ProviderError("허용되지 않은 LLM 요청 옵션입니다.")
        count_request = {key: value for key, value in payload.items() if key in allowed}
        count_request["model"] = self.config.model
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ProviderError("AI 분석 시간이 초과되었습니다.")
            count = self._count_input_tokens(count_request, remaining)
            if type(count) is not int or count < 0 or count > self.config.max_input_tokens:
                raise ProviderError("LLM 입력 토큰 한도를 초과했거나 확인할 수 없습니다.")
            guard(count, output_limit)
        except (httpx.HTTPError, ValueError, AttributeError) as error:
            status = (
                error.response.status_code if isinstance(error, httpx.HTTPStatusError) else None
            )
            raise ProviderError("LLM 입력 토큰 수를 확인하지 못했습니다.", status) from None
        for attempt in range(min(max(self.config.retries, 0), 2) + 1):
            try:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ProviderError("AI 분석 시간이 초과되었습니다.")
                with httpx.Client(transport=self.transport, timeout=remaining) as client:
                    response = client.post(
                        f"{self.config.base_url}/responses",
                        headers=self._headers(),
                        json=request,
                    )
                # Only retry an explicit rate-limit rejection. A timeout, network
                # error or 5xx may follow a billable execution; retrying could
                # duplicate both work and charges.
                if response.status_code == 429 and attempt < self.config.retries:
                    continue
                response.raise_for_status()
                result = response.json()
                if not isinstance(result, dict):
                    raise ValueError()
                return result
            except (httpx.HTTPError, ValueError) as error:
                status = (
                    error.response.status_code if isinstance(error, httpx.HTTPStatusError) else None
                )
                raise ProviderError(
                    "LLM 요청에 실패했습니다. 설정과 서비스 상태를 확인하세요.", status
                ) from None
        raise ProviderError("LLM 요청에 실패했습니다.")
