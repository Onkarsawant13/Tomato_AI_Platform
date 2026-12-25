import asyncio
import uuid

import pytest

from gateway_app.main import app as gateway_app
from gateway_app.routes import authenticate_team
from tomato_shared.db import get_session
from tomato_shared.models import Team


class ControlledStreamingProvider:
    name = "groq"
    model = "openai/gpt-oss-20b"

    def __init__(self):
        self.calls = 0
        self.active = 0
        self.max_active = 0

    async def complete(self, request):
        raise AssertionError("The load test should exercise streaming only")

    async def stream(self, request):
        self.calls += 1
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            await asyncio.sleep(0.002)
            yield {
                "id": f"load-{self.calls}",
                "object": "chat.completion.chunk",
                "model": self.model,
                "choices": [{"index": 0, "delta": {"content": "controlled"}, "finish_reason": None}],
            }
            await asyncio.sleep(0.002)
            yield {
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            }
        finally:
            self.active -= 1


class ControlledRegistry:
    def __init__(self, provider):
        self.provider = provider

    def configured(self):
        return [self.provider]


class NoPolicyResult:
    def scalar_one_or_none(self):
        return None


class NoDatabaseSession:
    async def execute(self, _):
        return NoPolicyResult()


@pytest.mark.asyncio
async def test_gateway_handles_concurrent_streams_with_controlled_provider(clients, monkeypatch):
    _, gateway, _ = clients
    team = Team(id=uuid.uuid4(), name="controlled-load-test")

    async def fake_team():
        return team

    async def fake_session():
        yield NoDatabaseSession()

    monkeypatch.setitem(gateway_app.dependency_overrides, authenticate_team, fake_team)
    monkeypatch.setitem(gateway_app.dependency_overrides, get_session, fake_session)

    provider = ControlledStreamingProvider()
    monkeypatch.setattr(gateway_app.state, "providers", ControlledRegistry(provider))
    headers = {"Authorization": "Bearer controlled-test-key"}
    payload = {
        "model": "auto",
        "stream": True,
        "messages": [{"role": "user", "content": "load test"}],
    }

    responses = await asyncio.gather(*[
        gateway.post("/v1/chat/completions", headers=headers, json=payload)
        for _ in range(24)
    ])

    assert all(response.status_code == 200 for response in responses)
    assert all("controlled" in response.text and "data: [DONE]" in response.text for response in responses)
    assert provider.calls == 24
    assert provider.max_active > 1
    assert provider.active == 0
