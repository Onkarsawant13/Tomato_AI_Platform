import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from tomato_shared.providers.base import ProviderError, parse_retry_after


class OpenAICompatibleProvider:
    name = "openai-compatible"

    def __init__(
        self,
        api_key: str | None,
        base_url: str,
        model: str,
        client: httpx.AsyncClient,
    ):
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.client = client

    def _ensure_configured(self) -> None:
        if not self.api_key or not self.model:
            raise ProviderError(self.name, f"{self.name} provider is not configured", 503)

    def _payload(self, request: dict[str, Any], stream: bool) -> dict[str, Any]:
        payload = dict(request)
        payload["model"] = self.model
        payload["stream"] = stream
        return payload

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"}

    def _error_message(self, operation: str) -> str:
        return f"{self.name} {operation} failed"

    async def complete(self, request: dict[str, Any]) -> dict[str, Any]:
        self._ensure_configured()
        try:
            response = await self.client.post(
                f"{self.base_url}/chat/completions",
                headers=self._headers(),
                json=self._payload(request, False),
            )
        except httpx.TimeoutException as exc:
            raise ProviderError(self.name, self._error_message("request timed out"), 504) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(self.name, self._error_message("request"), 502) from exc
        if response.is_error:
            raise ProviderError(
                self.name,
                self._error_message("request"),
                response.status_code,
                parse_retry_after(response.headers.get("Retry-After")),
            )
        try:
            return response.json()
        except ValueError as exc:
            raise ProviderError(self.name, f"{self.name} returned invalid JSON") from exc

    async def stream(self, request: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        self._ensure_configured()
        try:
            async with self.client.stream(
                "POST",
                f"{self.base_url}/chat/completions",
                headers=self._headers(),
                json=self._payload(request, True),
            ) as response:
                if response.is_error:
                    await response.aread()
                    raise ProviderError(
                        self.name,
                        self._error_message("stream"),
                        response.status_code,
                        parse_retry_after(response.headers.get("Retry-After")),
                    )
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        return
                    try:
                        chunk = json.loads(data)
                    except json.JSONDecodeError as exc:
                        raise ProviderError(
                            self.name, f"{self.name} returned an invalid stream event"
                        ) from exc
                    yield chunk
        except httpx.TimeoutException as exc:
            raise ProviderError(self.name, self._error_message("stream timed out"), 504) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(self.name, self._error_message("stream"), 502) from exc
