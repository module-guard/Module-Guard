"""Worker-side egress: the ONLY way an OCI Worker is allowed to reach the model provider.

`GatewayTransport` is an httpx transport for `OpenAIProvider(transport=...)`. It refuses every
request except the two exact OpenAI calls the provider makes, rewrites them to the in-network egress
gateway, never follows redirects, and never forwards credentials: the Worker holds no API key (the
gateway adds it), so nothing secret can leak through this process's environment, logs or inspect.
"""

from urllib.parse import urlsplit

import httpx

from app.ai.provider import azure_base_url

# The provider (app/ai/provider.py) calls exactly these two; nothing else is ever permitted.
ALLOWED = {
    ("POST", "/v1/responses"),
    ("POST", "/v1/responses/input_tokens"),
}
PROVIDER_HOST = "api.openai.com"


class EgressDenied(Exception):
    pass


class GatewayTransport(httpx.BaseTransport):
    def __init__(self, gateway_url: str, *, timeout: float = 30.0, inner=None, azure_endpoint=None):
        if not gateway_url.startswith("http://") or gateway_url.count("/") != 2:
            raise EgressDenied("gateway url")
        self.gateway_url = gateway_url
        self.azure = azure_endpoint is not None
        self.provider_host = (
            urlsplit(azure_base_url(azure_endpoint)).hostname if self.azure else PROVIDER_HOST
        )
        self.allowed = {("POST", "/openai/v1/responses")} if self.azure else ALLOWED
        self._inner = inner or httpx.HTTPTransport(retries=0, trust_env=False)
        self.timeout = timeout

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        if (
            url.scheme != "https"
            or url.host != self.provider_host
            or url.port not in (None, 443)
            or url.query
            or url.fragment
            or url.userinfo
            or (request.method, url.path) not in self.allowed
        ):
            raise EgressDenied("destination not allowed")
        forwarded = httpx.Request(
            request.method,
            f"{self.gateway_url}{url.path}",
            headers={"Content-Type": "application/json"},  # no Authorization, no cookies
            content=request.content,
            extensions={
                "timeout": {
                    "connect": self.timeout,
                    "read": self.timeout,
                    "write": self.timeout,
                    "pool": self.timeout,
                }
            },  # fmt: skip
        )
        response = self._inner.handle_request(forwarded)
        if 300 <= response.status_code < 400 or "location" in response.headers:
            response.close()
            raise EgressDenied("redirects are never followed")
        return response

    def close(self):
        self._inner.close()
