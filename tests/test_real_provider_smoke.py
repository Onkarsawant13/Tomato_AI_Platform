import os

import httpx
import pytest

from tomato_shared.providers.gemini import GeminiProvider
from tomato_shared.providers.groq import GroqProvider


TOOLS = [{
    "type": "function",
    "function": {
        "name": "return_status",
        "description": "Return the fixed status value requested.",
        "parameters": {
            "type": "object",
            "properties": {"status": {"type": "string"}},
            "required": ["status"],
        },
    },
}]
REQUEST = {
    "model": "auto",
    "messages": [{"role": "user", "content": "Call return_status with status set to ready."}],
    "tools": TOOLS,
    "tool_choice": "required",
    "max_completion_tokens": 64,
}


async def _verify_provider(provider):
    completion = await provider.complete(REQUEST)
    assert completion["object"] == "chat.completion"
    assert completion["choices"]
    assert completion["choices"][0]["finish_reason"] == "tool_calls"
    assert completion["choices"][0]["message"]["tool_calls"]
    assert completion.get("usage"), "Provider response did not include token usage"

    stream_chunks = [chunk async for chunk in provider.stream(REQUEST)]
    assert any(
        call
        for chunk in stream_chunks
        for choice in chunk.get("choices", [])
        for call in choice.get("delta", {}).get("tool_calls", [])
    )


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.skipif(
    not (
        os.getenv("RUN_PROVIDER_SMOKE_TESTS") == "true"
        and os.getenv("GEMINI_API_KEY")
    ),
    reason="Set RUN_PROVIDER_SMOKE_TESTS=true and GEMINI_API_KEY to run live Gemini checks",
)
async def test_gemini_real_completion_stream_and_tool_smoke():
    async with httpx.AsyncClient(timeout=httpx.Timeout(45, connect=5)) as client:
        provider = GeminiProvider(
            os.environ["GEMINI_API_KEY"],
            os.getenv("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta"),
            os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"),
            client,
        )
        await _verify_provider(provider)


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.skipif(
    not (
        os.getenv("RUN_PROVIDER_SMOKE_TESTS") == "true"
        and os.getenv("GROQ_API_KEY")
    ),
    reason="Set RUN_PROVIDER_SMOKE_TESTS=true and GROQ_API_KEY to run live Groq checks",
)
async def test_groq_real_completion_stream_and_tool_smoke():
    async with httpx.AsyncClient(timeout=httpx.Timeout(45, connect=5)) as client:
        provider = GroqProvider(
            os.environ["GROQ_API_KEY"],
            os.getenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1"),
            os.getenv("GROQ_MODEL", "openai/gpt-oss-20b"),
            client,
        )
        await _verify_provider(provider)
