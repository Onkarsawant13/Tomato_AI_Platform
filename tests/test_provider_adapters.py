import json

import httpx
import pytest

from tomato_shared.providers.gemini import GeminiProvider
from tomato_shared.providers.groq import GroqProvider
from tomato_shared.providers.openai import OpenAIProvider
from tomato_shared.providers.base import ProviderError
from gateway_app.provider_registry import ProviderRegistry
from tomato_shared.settings import Settings


@pytest.mark.asyncio
async def test_openai_adapter_calls_chat_completions_and_preserves_tool_request():
    observed = {}

    def handler(request):
        observed["url"] = str(request.url)
        observed["authorization"] = request.headers["authorization"]
        observed["payload"] = json.loads(request.content)
        return httpx.Response(200, json={
            "id": "chatcmpl-real-shape",
            "object": "chat.completion",
            "model": "configured-openai-model",
            "choices": [{"index": 0, "message": {"role": "assistant", "tool_calls": []}, "finish_reason": "stop"}],
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = OpenAIProvider("test-secret", "https://provider.test/v1", "configured-openai-model", client)
        response = await provider.complete({
            "model": "auto",
            "messages": [{"role": "user", "content": "invoke tool"}],
            "tools": [{"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}],
        })

    assert response["object"] == "chat.completion"
    assert observed["url"] == "https://provider.test/v1/chat/completions"
    assert observed["authorization"] == "Bearer test-secret"
    assert observed["payload"]["model"] == "configured-openai-model"
    assert observed["payload"]["tools"][0]["function"]["name"] == "lookup"


@pytest.mark.asyncio
async def test_gemini_adapter_uses_generate_content_endpoint_and_maps_function_calls():
    observed = {}

    def handler(request):
        observed["url"] = str(request.url)
        observed["api_key_header"] = request.headers.get("x-goog-api-key")
        observed["payload"] = json.loads(request.content)
        return httpx.Response(200, json={
            "responseId": "gemini-response",
            "modelVersion": "provider-returned-version",
            "candidates": [{
                "content": {
                    "role": "model",
                    "parts": [{"functionCall": {"name": "lookup", "args": {"order_id": "A-1"}}}],
                },
                "finishReason": "STOP",
            }],
            "usageMetadata": {
                "promptTokenCount": 10,
                "candidatesTokenCount": 4,
                "totalTokenCount": 14,
            },
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = GeminiProvider("gemini-secret", "https://provider.test/v1beta", "configured-gemini-model", client)
        result = await provider.complete({
            "messages": [{"role": "user", "content": "find the order"}],
            "tools": [{
                "type": "function",
                "function": {
                    "name": "lookup",
                    "description": "Look up order",
                    "parameters": {"type": "object", "properties": {"order_id": {"type": "string"}}},
                },
            }],
        })

    assert observed["url"] == "https://provider.test/v1beta/models/configured-gemini-model:generateContent"
    assert observed["api_key_header"] == "gemini-secret"
    assert observed["payload"]["tools"][0]["functionDeclarations"][0]["name"] == "lookup"
    assert result["choices"][0]["finish_reason"] == "tool_calls"
    assert result["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] == '{"order_id":"A-1"}'
    assert result["usage"]["total_tokens"] == 14


@pytest.mark.asyncio
async def test_gemini_adapter_does_not_invent_missing_usage():
    response_body = {
        "candidates": [{
            "content": {"role": "model", "parts": [{"text": "answer"}]},
            "finishReason": "STOP",
        }],
    }

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=response_body))
    ) as client:
        provider = GeminiProvider("gemini-secret", "https://provider.test/v1beta", "configured-model", client)
        result = await provider.complete({"messages": [{"role": "user", "content": "hello"}]})

    assert result["choices"][0]["message"]["content"] == "answer"
    assert "usage" not in result


@pytest.mark.asyncio
async def test_gemini_stream_preserves_text_tool_calls_and_reported_usage():
    events = [
        {
            "candidates": [{
                "content": {"role": "model", "parts": [{"text": "checking"}]},
            }],
        },
        {
            "candidates": [{
                "content": {
                    "role": "model",
                    "parts": [{"functionCall": {"name": "lookup", "args": {"id": "A-1"}}}],
                },
            }],
            "usageMetadata": {
                "promptTokenCount": 8,
                "candidatesTokenCount": 5,
                "totalTokenCount": 13,
            },
        },
    ]
    body = "".join(f"data: {json.dumps(event)}\n\n" for event in events)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})
        )
    ) as client:
        provider = GeminiProvider("gemini-secret", "https://provider.test/v1beta", "configured-model", client)
        chunks = [chunk async for chunk in provider.stream({
            "messages": [{"role": "user", "content": "lookup"}],
            "tools": [{
                "type": "function",
                "function": {"name": "lookup", "parameters": {"type": "object"}},
            }],
        })]

    assert chunks[0]["choices"][0]["delta"]["content"] == "checking"
    assert chunks[1]["choices"][0]["delta"]["tool_calls"][0]["function"]["name"] == "lookup"
    assert chunks[-1]["usage"]["total_tokens"] == 13


@pytest.mark.asyncio
async def test_groq_adapter_normalizes_legacy_max_tokens_and_preserves_usage_and_tools():
    observed = {}

    def handler(request):
        observed["url"] = str(request.url)
        observed["authorization"] = request.headers["authorization"]
        observed["payload"] = json.loads(request.content)
        return httpx.Response(200, json={
            "id": "chatcmpl-groq",
            "object": "chat.completion",
            "model": "openai/gpt-oss-20b",
            "choices": [{
                "index": 0,
                "message": {
                    "role": "assistant",
                    "tool_calls": [{
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "lookup", "arguments": "{\"id\":\"A-1\"}"},
                    }],
                },
                "finish_reason": "tool_calls",
            }],
            "usage": {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14},
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = GroqProvider(
            "groq-secret",
            "https://api.groq.test/openai/v1/",
            "openai/gpt-oss-20b",
            client,
        )
        result = await provider.complete({
            "model": "auto",
            "messages": [{"role": "user", "content": "find order"}],
            "max_tokens": 32,
            "tools": [{
                "type": "function",
                "function": {"name": "lookup", "parameters": {"type": "object"}},
            }],
            "tool_choice": "required",
        })

    assert observed["url"] == "https://api.groq.test/openai/v1/chat/completions"
    assert observed["authorization"] == "Bearer groq-secret"
    assert observed["payload"]["model"] == "openai/gpt-oss-20b"
    assert observed["payload"]["max_completion_tokens"] == 32
    assert "max_tokens" not in observed["payload"]
    assert observed["payload"]["tools"][0]["function"]["name"] == "lookup"
    assert observed["payload"]["tool_choice"] == "required"
    assert result["choices"][0]["finish_reason"] == "tool_calls"
    assert result["usage"]["total_tokens"] == 14


@pytest.mark.asyncio
async def test_groq_stream_preserves_tool_deltas_and_provider_usage():
    observed = {}
    events = [
        {
            "id": "chatcmpl-groq",
            "object": "chat.completion.chunk",
            "model": "openai/gpt-oss-20b",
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
        },
        {
            "id": "chatcmpl-groq",
            "object": "chat.completion.chunk",
            "model": "openai/gpt-oss-20b",
            "choices": [],
            "usage": {"prompt_tokens": 9, "completion_tokens": 3, "total_tokens": 12},
        },
    ]
    sse_body = "".join(f"data: {json.dumps(event)}\n\n" for event in events) + "data: [DONE]\n\n"

    def handler(request):
        observed["payload"] = json.loads(request.content)
        return httpx.Response(200, content=sse_body, headers={"content-type": "text/event-stream"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = GroqProvider("groq-secret", "https://provider.test/v1", "openai/gpt-oss-20b", client)
        chunks = [chunk async for chunk in provider.stream({
            "messages": [{"role": "user", "content": "call lookup"}],
        })]

    assert observed["payload"]["stream"] is True
    assert observed["payload"]["stream_options"] == {"include_usage": True}
    assert chunks[0]["choices"][0]["delta"]["tool_calls"][0]["function"]["name"] == "lookup"
    assert chunks[1]["usage"]["total_tokens"] == 12


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {"messages": [{"role": "user", "content": "hello"}], "frequency_penalty": 0.2},
        {"messages": [{"role": "user", "content": "hello"}], "logprobs": True},
        {"messages": [{"role": "user", "content": "hello"}], "n": 2},
        {"messages": [{"role": "user", "content": "hello", "name": "client"}]},
    ],
)
async def test_groq_rejects_unsupported_chat_parameters(payload):
    async with httpx.AsyncClient() as client:
        provider = GroqProvider("groq-secret", "https://provider.test/v1", "openai/gpt-oss-20b", client)
        with pytest.raises(ProviderError) as error:
            await provider.complete(payload)
    assert error.value.status_code == 400


@pytest.mark.asyncio
async def test_groq_rate_limit_is_returned_without_provider_retry():
    calls = 0

    def handler(_):
        nonlocal calls
        calls += 1
        return httpx.Response(
            429,
            headers={"Retry-After": "2"},
            json={"error": {"message": "rate limit"}},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = GroqProvider("groq-secret", "https://provider.test/v1", "openai/gpt-oss-20b", client)
        with pytest.raises(ProviderError) as error:
            await provider.complete({"messages": [{"role": "user", "content": "hello"}]})

    assert error.value.status_code == 429
    assert error.value.retry_after_seconds == 2
    assert calls == 1


@pytest.mark.asyncio
async def test_registry_only_enables_gemini_and_groq_with_free_tier_defaults():
    registry = ProviderRegistry()
    await registry.open(Settings(_env_file=None, gemini_api_key="gemini-key", groq_api_key="groq-key"))
    try:
        assert [provider.name for provider in registry.configured()] == ["gemini", "groq"]
        assert registry.providers["gemini"].model == "gemini-3.5-flash-lite"
        assert registry.providers["gemini"].base_url == "https://generativelanguage.googleapis.com/v1beta"
        assert registry.providers["groq"].model == "openai/gpt-oss-20b"
        assert registry.providers["groq"].base_url == "https://api.groq.com/openai/v1"
        assert registry.prices == {"gemini": (0.3, 2.5), "groq": (0.17, 0.36)}
    finally:
        await registry.close()
