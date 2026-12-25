from collections.abc import AsyncIterator
from typing import Any, Protocol


class ProviderError(Exception):
    def __init__(self, provider: str, message: str, status_code: int = 502):
        super().__init__(message)
        self.provider = provider
        self.status_code = status_code


class ChatProvider(Protocol):
    name: str
    model: str

    async def complete(self, request: dict[str, Any]) -> dict[str, Any]: ...

    def stream(self, request: dict[str, Any]) -> AsyncIterator[dict[str, Any]]: ...
