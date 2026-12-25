from typing import Any

import httpx

from tomato_shared.providers.base import ProviderError
from tomato_shared.providers.openai_compatible import OpenAICompatibleProvider


class GroqProvider(OpenAICompatibleProvider):
    name = "groq"
    _unsupported_fields = {
        "frequency_penalty", "presence_penalty", "logprobs", "logit_bias",
        "top_logprobs", "metadata", "store",
    }

    def supports_request(self, request: dict[str, Any]) -> bool:
        return (
            request.get("n", 1) == 1
            and not any(request.get(key) is not None for key in self._unsupported_fields)
            and not any(
                message.get("name") is not None
                for message in request.get("messages", [])
            )
        )

    def _payload(self, request: dict[str, Any], stream: bool) -> dict[str, Any]:
        provided = sorted(key for key in self._unsupported_fields if request.get(key) is not None)
        if provided:
            raise ProviderError(
                self.name,
                f"Groq does not support these request parameters: {', '.join(provided)}",
                400,
            )
        for index, message in enumerate(request.get("messages", [])):
            if message.get("name") is not None:
                raise ProviderError(
                    self.name,
                    f"Groq does not support messages[{index}].name",
                    400,
                )
        if request.get("n", 1) != 1:
            raise ProviderError(self.name, "Groq supports only n=1", 400)

        payload = dict(request)
        if isinstance(payload.get("messages"), list):
            cleaned_messages = []
            for msg in payload["messages"]:
                if isinstance(msg, dict) and isinstance(msg.get("tool_calls"), list):
                    m = dict(msg)
                    m["tool_calls"] = [
                        {k: v for k, v in tc.items() if k not in {"extra_content", "thought_signature"}}
                        if isinstance(tc, dict)
                        else tc
                        for tc in msg["tool_calls"]
                    ]
                    cleaned_messages.append(m)
                else:
                    cleaned_messages.append(msg)
            payload["messages"] = cleaned_messages
        max_tokens = payload.pop("max_tokens", None)
        if "max_completion_tokens" not in payload and max_tokens is not None:
            payload["max_completion_tokens"] = max_tokens
        payload["model"] = self.model
        payload["stream"] = stream
        if stream:
            options = dict(payload.get("stream_options") or {})
            options["include_usage"] = True
            payload["stream_options"] = options
        return payload

    def _error_message(self, operation: str) -> str:
        return f"Groq {operation} failed"

    def __init__(self, api_key: str | None, base_url: str, model: str, client: httpx.AsyncClient):
        super().__init__(api_key, base_url, model, client)
