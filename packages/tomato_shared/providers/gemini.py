import json
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx

from tomato_shared.providers.base import ProviderError, parse_retry_after


def _text_content(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(part.get("text", "") for part in content if isinstance(part, dict))
    return ""


def _gemini_request(request: dict[str, Any]) -> dict[str, Any]:
    contents: list[dict[str, Any]] = []
    system_parts: list[dict[str, str]] = []
    tool_names_by_id: dict[str, str] = {}

    for message in request["messages"]:
        role = message["role"]
        if role in {"system", "developer"}:
            text = _text_content(message.get("content"))
            if text:
                system_parts.append({"text": text})
            continue
        if role == "tool":
            tool_name = message.get("name") or tool_names_by_id.get(message.get("tool_call_id", ""))
            if not tool_name:
                raise ProviderError("gemini", "Tool result must identify its function name", 400)
            part = {"functionResponse": {"name": tool_name, "response": {"content": message.get("content", "")}}}
            contents.append({"role": "user", "parts": [part]})
            continue

        parts: list[dict[str, Any]] = []
        if role == "assistant":
            for index, tool_call in enumerate(message.get("tool_calls", [])):
                function = tool_call.get("function", {})
                name = function.get("name")
                if not name:
                    raise ProviderError("gemini", "Tool call is missing a function name", 400)
                tool_names_by_id[tool_call.get("id", str(index))] = name
                try:
                    args = json.loads(function.get("arguments") or "{}")
                except json.JSONDecodeError as exc:
                    raise ProviderError("gemini", "Tool call arguments must be valid JSON", 400) from exc
                call_payload: dict[str, Any] = {"name": name, "args": args}
                if tool_call.get("id"):
                    call_payload["id"] = tool_call["id"]
                part_obj: dict[str, Any] = {"functionCall": call_payload}
                thought_sig = (
                    (tool_call.get("extra_content") or {}).get("google", {}).get("thought_signature")
                    or tool_call.get("thought_signature")
                    or "skip_thought_signature_validator"
                )
                part_obj["thoughtSignature"] = thought_sig
                parts.append(part_obj)
        text = _text_content(message.get("content"))
        if text:
            parts.append({"text": text})
        if parts:
            contents.append({"role": "model" if role == "assistant" else "user", "parts": parts})

    output: dict[str, Any] = {"contents": contents}
    if system_parts:
        output["systemInstruction"] = {"parts": system_parts}

    generation_config: dict[str, Any] = {}
    param_map = {
        "temperature": "temperature",
        "top_p": "topP",
        "max_tokens": "maxOutputTokens",
        "max_completion_tokens": "maxOutputTokens",
        "stop": "stopSequences",
    }
    for source, target in param_map.items():
        if source in request and request[source] is not None:
            generation_config[target] = request[source]
    if generation_config:
        output["generationConfig"] = generation_config

    response_format = request.get("response_format")
    if isinstance(response_format, dict) and response_format.get("type") in {"json_object", "json_schema"}:
        gc = output.setdefault("generationConfig", {})
        gc["responseMimeType"] = "application/json"
        if response_format.get("type") == "json_schema":
            schema_obj = (response_format.get("json_schema") or {}).get("schema")
            if isinstance(schema_obj, dict):
                system_parts.append({
                    "text": (
                        "Respond strictly with a valid JSON value conforming to this JSON Schema: "
                        + json.dumps(schema_obj, separators=(",", ":"))
                    )
                })
                output["systemInstruction"] = {"parts": system_parts}

    tools = []
    for tool in request.get("tools", []):
        function = tool.get("function", {})
        declaration: dict[str, Any] = {
            "name": function["name"],
            "parameters": function.get("parameters", {"type": "object", "properties": {}}),
        }
        if function.get("description"):
            declaration["description"] = function["description"]
        tools.append(declaration)
    if tools:
        output["tools"] = [{"functionDeclarations": tools}]
        choice = request.get("tool_choice", "auto")
        mode = "AUTO"
        if choice == "none":
            mode = "NONE"
        elif choice == "required":
            mode = "ANY"
        elif isinstance(choice, dict):
            mode = "ANY"
            function_name = choice.get("function", {}).get("name")
            if function_name:
                output["toolConfig"] = {
                    "functionCallingConfig": {"mode": mode, "allowedFunctionNames": [function_name]}
                }
        if "toolConfig" not in output:
            output["toolConfig"] = {"functionCallingConfig": {"mode": mode}}
    return output


def _completion(response: dict[str, Any], model: str) -> dict[str, Any]:
    candidate = (response.get("candidates") or [{}])[0]
    content = candidate.get("content") or {}
    text_parts = []
    tool_calls = []
    for part in content.get("parts", []):
        if isinstance(part.get("text"), str):
            text_parts.append(part["text"])
        call = part.get("functionCall")
        if call:
            tc: dict[str, Any] = {
                "id": call.get("id") or f"call_{uuid.uuid4().hex}",
                "type": "function",
                "function": {
                    "name": call["name"],
                    "arguments": json.dumps(call.get("args", {}), separators=(",", ":")),
                },
            }
            if part.get("thoughtSignature"):
                tc["extra_content"] = {"google": {"thought_signature": part["thoughtSignature"]}}
            tool_calls.append(tc)
    message: dict[str, Any] = {"role": "assistant", "content": "".join(text_parts) or None}
    if tool_calls:
        message["tool_calls"] = tool_calls
    finish_reason = {
        "STOP": "stop",
        "MAX_TOKENS": "length",
        "SAFETY": "content_filter",
    }.get(candidate.get("finishReason"))
    if tool_calls:
        finish_reason = "tool_calls"
    choice: dict[str, Any] = {"index": 0, "message": message}
    if finish_reason is not None:
        choice["finish_reason"] = finish_reason
    completion = {
        "id": response.get("responseId", f"chatcmpl-{uuid.uuid4().hex}"),
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [choice],
    }
    usage = response.get("usageMetadata")
    usage_fields = ("promptTokenCount", "candidatesTokenCount", "totalTokenCount")
    if usage is not None and all(field in usage for field in usage_fields):
        completion["usage"] = {
            "prompt_tokens": usage["promptTokenCount"],
            "completion_tokens": usage["candidatesTokenCount"],
            "total_tokens": usage["totalTokenCount"],
        }
    return completion


class GeminiProvider:
    name = "gemini"
    _supported_request_fields = {
        "model", "messages", "stream", "temperature", "top_p", "max_tokens",
        "max_completion_tokens", "stop", "tools", "tool_choice", "response_format",
    }

    def __init__(self, api_key: str | None, base_url: str, model: str, client: httpx.AsyncClient):
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.client = client

    def _ensure_configured(self) -> None:
        if not self.api_key or not self.model:
            raise ProviderError(self.name, "Gemini provider is not configured", 503)

    def supports_request(self, request: dict[str, Any]) -> bool:
        response_format = request.get("response_format")
        fmt_ok = not response_format or (
            isinstance(response_format, dict)
            and response_format.get("type") in {"text", "json_object", "json_schema"}
        )
        return (
            request.get("n", 1) == 1
            and fmt_ok
            and all(key in self._supported_request_fields for key, value in request.items() if value is not None)
        )

    def _url(self, streaming: bool) -> str:
        method = "streamGenerateContent" if streaming else "generateContent"
        url = f"{self.base_url}/models/{self.model}:{method}"
        return f"{url}?alt=sse" if streaming else url

    async def complete(self, request: dict[str, Any]) -> dict[str, Any]:
        self._ensure_configured()
        try:
            response = await self.client.post(
                self._url(False),
                headers={"x-goog-api-key": self.api_key},
                json=_gemini_request(request),
            )
        except httpx.TimeoutException as exc:
            raise ProviderError(self.name, "Gemini request timed out", 504) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(self.name, "Gemini request failed", 502) from exc
        if response.is_error:
            raise ProviderError(
                self.name,
                "Gemini provider returned an error",
                response.status_code,
                parse_retry_after(response.headers.get("Retry-After")),
            )
        try:
            return _completion(response.json(), self.model)
        except (ValueError, KeyError, TypeError) as exc:
            raise ProviderError(self.name, "Gemini returned an invalid response") from exc

    async def stream(self, request: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        self._ensure_configured()
        completion_id = f"chatcmpl-{uuid.uuid4().hex}"
        tool_calls: list[dict[str, Any]] = []
        usage: dict[str, Any] | None = None
        try:
            async with self.client.stream(
                "POST",
                self._url(True),
                headers={"x-goog-api-key": self.api_key},
                json=_gemini_request(request),
            ) as response:
                if response.is_error:
                    await response.aread()
                    raise ProviderError(
                        self.name,
                        "Gemini provider returned an error",
                        response.status_code,
                        parse_retry_after(response.headers.get("Retry-After")),
                    )
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if not data:
                        continue
                    try:
                        event = json.loads(data)
                        candidate = (event.get("candidates") or [{}])[0]
                        parts = (candidate.get("content") or {}).get("parts", [])
                    except (json.JSONDecodeError, TypeError) as exc:
                        raise ProviderError(self.name, "Gemini returned an invalid stream event") from exc
                    if isinstance(event.get("usageMetadata"), dict):
                        usage = event["usageMetadata"]
                    text = "".join(part["text"] for part in parts if isinstance(part.get("text"), str))
                    if text:
                        yield {
                            "id": completion_id,
                            "object": "chat.completion.chunk",
                            "created": int(time.time()),
                            "model": self.model,
                            "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}],
                        }
                    for part in parts:
                        call = part.get("functionCall")
                        if call:
                            tool_calls.append(call)
            if tool_calls:
                for index, call in enumerate(tool_calls):
                    yield {
                        "id": completion_id,
                        "object": "chat.completion.chunk",
                        "created": int(time.time()),
                        "model": self.model,
                        "choices": [{
                            "index": 0,
                            "delta": {"tool_calls": [{
                                "index": index,
                                "id": f"call_{uuid.uuid4().hex}",
                                "type": "function",
                                "function": {
                                    "name": call["name"],
                                    "arguments": json.dumps(call.get("args", {}), separators=(",", ":")),
                                },
                            }]},
                            "finish_reason": None,
                        }],
                    }
            final_chunk = {
                "id": completion_id,
                "object": "chat.completion.chunk",
                "created": int(time.time()),
                "model": self.model,
                "choices": [{
                    "index": 0,
                    "delta": {},
                    "finish_reason": "tool_calls" if tool_calls else "stop",
                }],
            }
            usage_fields = ("promptTokenCount", "candidatesTokenCount", "totalTokenCount")
            if usage is not None and all(field in usage for field in usage_fields):
                final_chunk["usage"] = {
                "prompt_tokens": usage["promptTokenCount"],
                "completion_tokens": usage["candidatesTokenCount"],
                "total_tokens": usage["totalTokenCount"],
                }
            yield final_chunk
        except httpx.TimeoutException as exc:
            raise ProviderError(self.name, "Gemini request timed out", 504) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(self.name, "Gemini stream failed", 502) from exc
