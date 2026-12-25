import pytest

from gateway_app.main import app as gateway_app
from gateway_app import routes
from tomato_shared.models import ApiKey, RoutingPolicy, Team
from tomato_shared.security import create_api_key


class FakeProvider:
    def __init__(self, name, model="configured-model", completion=None, stream_chunks=None, error=None):
        self.name = name
        self.model = model
        self.completion = completion or {
            "id": f"cmpl-{name}",
            "object": "chat.completion",
            "model": model,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "actual fake-test value"}, "finish_reason": "stop"}],
        }
        self.stream_chunks = stream_chunks or [{
            "id": f"cmpl-{name}",
            "object": "chat.completion.chunk",
            "model": model,
            "choices": [{"index": 0, "delta": {"content": "test chunk"}, "finish_reason": None}],
        }]
        self.error = error
        self.calls = 0
        self.received = []

    async def complete(self, request):
        self.calls += 1
        self.received.append(request)
        if self.error:
            raise self.error
        return self.completion

    async def stream(self, request):
        self.calls += 1
        self.received.append(request)
        if self.error:
            raise self.error
        for chunk in self.stream_chunks:
            yield chunk


class FakeRegistry:
    def __init__(self, providers):
        self.providers = providers

    def configured(self):
        return self.providers


@pytest.mark.asyncio
async def test_gateway_requires_bearer_key(clients):
    _, gateway, _ = clients
    response = await gateway.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "hello"}]},
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_api_key"


async def _create_key(control, sessions):
    response = await control.post("/api/eval/team", json={})
    async with sessions() as session:
        team = (await session.scalars(select(Team))).one()
    return response.json()["api_key"], team


from sqlalchemy import select


@pytest.mark.asyncio
async def test_authenticated_completion_routes_unknown_model_by_team_policy(clients, monkeypatch):
    control, gateway, sessions = clients
    api_key, team = await _create_key(control, sessions)
    first = FakeProvider("groq")
    second = FakeProvider("gemini")
    gateway_app.state.providers = FakeRegistry([first, second])

    response = await gateway.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json={"model": "auto", "messages": [{"role": "user", "content": "hello"}]},
    )

    assert response.status_code == 200
    assert response.json()["choices"][0]["message"]["content"] == "actual fake-test value"
    assert first.calls == 1
    assert second.calls == 0
    assert first.received[0]["model"] == "auto"


@pytest.mark.asyncio
async def test_streaming_is_sse_and_preserves_tool_call_deltas(clients):
    control, gateway, sessions = clients
    api_key, _ = await _create_key(control, sessions)
    provider = FakeProvider(
        "groq",
        stream_chunks=[{
            "choices": [{
                "index": 0,
                "delta": {"tool_calls": [{
                    "index": 0,
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "lookup", "arguments": "{\"id\":"},
                }]},
                "finish_reason": None,
            }],
        }],
    )
    gateway_app.state.providers = FakeRegistry([provider])
    response = await gateway.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json={
            "model": "auto",
            "stream": True,
            "messages": [{"role": "user", "content": "lookup"}],
            "tools": [{"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}],
        },
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert '"tool_calls"' in response.text
    assert "data: [DONE]" in response.text
    assert provider.received[0]["tools"][0]["function"]["name"] == "lookup"


@pytest.mark.asyncio
@pytest.mark.parametrize(("failed_name", "fallback_name"), [("gemini", "groq"), ("groq", "gemini")])
async def test_evaluator_chaos_skips_named_provider_and_falls_back(
    clients, monkeypatch, failed_name, fallback_name
):
    control, gateway, sessions = clients
    api_key, _ = await _create_key(control, sessions)
    failed = FakeProvider(failed_name)
    fallback = FakeProvider(fallback_name)
    gateway_app.state.providers = FakeRegistry([failed, fallback])
    monkeypatch.setattr(routes, "get_settings", lambda: type("S", (), {"enable_eval_hooks": True, "api_key_pepper": ""})())

    response = await gateway.post(
        "/v1/chat/completions",
        headers={
            "Authorization": f"Bearer {api_key}",
            "X-Tomato-Chaos": f"fail-provider={failed_name}",
        },
        json={"model": "auto", "messages": [{"role": "user", "content": "hello"}]},
    )

    assert response.status_code == 200
    assert failed.calls == 0
    assert fallback.calls == 1


@pytest.mark.asyncio
async def test_stream_fallback_occurs_before_first_chunk(clients):
    control, gateway, sessions = clients
    api_key, _ = await _create_key(control, sessions)
    from tomato_shared.providers.base import ProviderError

    failed = FakeProvider("gemini", error=ProviderError("gemini", "temporarily unavailable", 503))
    fallback = FakeProvider("gemini")
    gateway_app.state.providers = FakeRegistry([failed, fallback])
    response = await gateway.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json={"model": "auto", "stream": True, "messages": [{"role": "user", "content": "hello"}]},
    )

    assert response.status_code == 200
    assert failed.calls == fallback.calls == 1
    assert "test chunk" in response.text
