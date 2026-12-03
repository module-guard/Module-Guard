"""Responses API transport; no network request is made until explicitly invoked."""

import os
import time
from dataclasses import dataclass, field
from typing import Protocol

import httpx
from dotenv import dotenv_values


class ProviderError(Exception):
    pass


class Provider(Protocol):
    def respond(self, payload: dict, timeout: float) -> dict: ...


@dataclass(frozen=True)
class OpenAIConfig:
    model: str
    api_key: str = field(repr=False)
    retries: int = 2
    max_input_tokens: int = 12000
    max_output_tokens: int = 4000

    @classmethod
    def from_env(cls):
        # Match Settings' working-directory .env convention without mutating
        # process environment; explicit environment variables take precedence.
        values = dotenv_values(".env", interpolate=False)
        key = os.environ.get("OPENAI_API_KEY", values.get("OPENAI_API_KEY") or "")
        model = os.environ.get("LLM_MODEL", values.get("LLM_MODEL") or "")
        if not key:
            raise ProviderError("AI 분석 기능을 사용하려면 LLM API 키 설정이 필요합니다.")
        if not model:
            raise ProviderError("LLM_MODEL 설정이 필요합니다.")
        return cls(model=model, api_key=key)


class OpenAIProvider:
    def __init__(self, config: OpenAIConfig, transport=None):
        self.config = config
        self.transport = transport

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
            with httpx.Client(transport=self.transport, timeout=remaining) as client:
                count_response = client.post(
                    "https://api.openai.com/v1/responses/input_tokens",
                    headers={"Authorization": f"Bearer {self.config.api_key}"},
                    json=count_request,
                )
            count_response.raise_for_status()
            count = count_response.json().get("input_tokens")
            if type(count) is not int or count < 0 or count > self.config.max_input_tokens:
                raise ProviderError("LLM 입력 토큰 한도를 초과했거나 확인할 수 없습니다.")
            guard(count, output_limit)
        except (httpx.HTTPError, ValueError, AttributeError):
            raise ProviderError("LLM 입력 토큰 수를 확인하지 못했습니다.") from None
        for attempt in range(min(max(self.config.retries, 0), 2) + 1):
            try:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ProviderError("AI 분석 시간이 초과되었습니다.")
                with httpx.Client(transport=self.transport, timeout=remaining) as client:
                    response = client.post(
                        "https://api.openai.com/v1/responses",
                        headers={"Authorization": f"Bearer {self.config.api_key}"},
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
            except (httpx.HTTPError, ValueError):
                raise ProviderError(
                    "LLM 요청에 실패했습니다. 설정과 서비스 상태를 확인하세요."
                ) from None
        raise ProviderError("LLM 요청에 실패했습니다.")
