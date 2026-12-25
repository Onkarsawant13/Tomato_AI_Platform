"""PII detection/redaction and team blocked-topic guardrails.

Limitations:
- Blocked-topic enforcement uses Unicode NFKC normalization, casefolding, and
  word-boundary phrase matching. It does not detect paraphrased, encoded, or
  synonymized circumventions.
- PII redaction is regex-based and conservative for Indian/international phones,
  emails, Aadhaar-like 12-digit identifiers, and PAN-like identifiers.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

# Order matters: match emails and 12-digit Aadhaar-like IDs before phone numbers.
_EMAIL_RE = re.compile(
    r"(?<![\w.+-])[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}(?![\w+-]|\.[A-Za-z0-9])"
)
_AADHAAR_RE = re.compile(
    r"(?<!\d)(?:[2-9]\d{3}[\s-]\d{4}[\s-]\d{4}|[2-9]\d{11})(?!\d)"
)
_PAN_RE = re.compile(
    r"(?<![A-Za-z0-9])[A-Za-z]{5}\d{4}[A-Za-z](?![A-Za-z0-9])"
)
# Indian mobile numbers (+91 / 91 / 0 prefix or bare 10 digits starting 6-9) and general E.164.
_PHONE_RE = re.compile(
    r"(?<!\d)(?:"
    r"(?:\+|00)91[\s.-]?[6-9]\d{4}[\s.-]?\d{5}"
    r"|(?:\+|00)91[\s.-]?[6-9]\d{9}"
    r"|0[6-9]\d{4}[\s.-]?\d{5}"
    r"|0[6-9]\d{9}"
    r"|[6-9]\d{4}[\s.-]\d{5}"
    r"|[6-9]\d{2}[\s.-]\d{3}[\s.-]\d{4}"
    r"|[6-9]\d{9}"
    r"|(?:\+|00)[1-9]\d{0,2}[\s.-]?\(?\d{1,4}\)?[\s.-]?\d{3,4}[\s.-]?\d{3,4}"
    r")(?!\d)"
)

_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")


@dataclass
class RedactionResult:
    counts: dict[str, int] = field(default_factory=dict)

    @property
    def total(self) -> int:
        return sum(self.counts.values())

    def add(self, category: str, count: int) -> None:
        if count > 0:
            self.counts[category] = self.counts.get(category, 0) + count

    def as_dict(self) -> dict[str, int]:
        return dict(self.counts)


def normalize_text(text: str, *, normalize_devanagari: bool = False) -> str:
    normalized = unicodedata.normalize("NFKC", text)
    if normalize_devanagari:
        normalized = normalized.translate(_DEVANAGARI_DIGITS)
    return normalized


def redact_text(
    text: str,
    stats: RedactionResult | None = None,
    *,
    normalize_devanagari: bool = False,
) -> str:
    """Redact sensitive identifiers from free text using fixed placeholders."""
    if not text:
        return text
    working = text.translate(_DEVANAGARI_DIGITS) if normalize_devanagari else text

    rules: tuple[tuple[str, re.Pattern[str], str], ...] = (
        ("email", _EMAIL_RE, "[EMAIL]"),
        ("aadhaar", _AADHAAR_RE, "[AADHAAR]"),
        ("pan", _PAN_RE, "[PAN]"),
        ("phone", _PHONE_RE, "[PHONE]"),
    )
    for category, pattern, placeholder in rules:
        working, count = pattern.subn(placeholder, working)
        if stats is not None and count:
            stats.add(category, count)
    return working


def _redact_json_value(
    value: Any,
    stats: RedactionResult,
    *,
    normalize_devanagari: bool = False,
) -> Any:
    if isinstance(value, str):
        return redact_text(value, stats, normalize_devanagari=normalize_devanagari)
    if isinstance(value, list):
        return [
            _redact_json_value(item, stats, normalize_devanagari=normalize_devanagari)
            for item in value
        ]
    if isinstance(value, dict):
        return {
            key: _redact_json_value(item, stats, normalize_devanagari=normalize_devanagari)
            for key, item in value.items()
        }
    return value


def _redact_tool_arguments(
    raw_arguments: Any,
    stats: RedactionResult,
    *,
    normalize_devanagari: bool = False,
) -> Any:
    if not isinstance(raw_arguments, str):
        return _redact_json_value(raw_arguments, stats, normalize_devanagari=normalize_devanagari)
    try:
        parsed = json.loads(raw_arguments)
    except json.JSONDecodeError:
        return redact_text(raw_arguments, stats, normalize_devanagari=normalize_devanagari)
    redacted = _redact_json_value(parsed, stats, normalize_devanagari=normalize_devanagari)
    return json.dumps(redacted, ensure_ascii=False, separators=(",", ":"))


def redact_chat_payload(
    payload: dict[str, Any],
    *,
    normalize_devanagari: bool = False,
) -> tuple[dict[str, Any], RedactionResult]:
    """Return a deep-copied payload with PII redacted in messages and tool payloads."""
    stats = RedactionResult()
    redacted = dict(payload)
    messages = payload.get("messages")
    if isinstance(messages, list):
        new_messages: list[dict[str, Any]] = []
        for message in messages:
            if not isinstance(message, dict):
                new_messages.append(message)
                continue
            item = dict(message)
            content = item.get("content")
            if isinstance(content, str):
                item["content"] = redact_text(
                    content, stats, normalize_devanagari=normalize_devanagari
                )
            elif isinstance(content, list):
                new_parts: list[Any] = []
                for part in content:
                    if isinstance(part, dict) and isinstance(part.get("text"), str):
                        updated = dict(part)
                        updated["text"] = redact_text(
                            part["text"], stats, normalize_devanagari=normalize_devanagari
                        )
                        new_parts.append(updated)
                    else:
                        new_parts.append(part)
                item["content"] = new_parts

            tool_calls = item.get("tool_calls")
            if isinstance(tool_calls, list):
                new_calls: list[Any] = []
                for call in tool_calls:
                    if isinstance(call, dict) and isinstance(call.get("function"), dict):
                        updated_call = dict(call)
                        fn = dict(call["function"])
                        if "arguments" in fn:
                            fn["arguments"] = _redact_tool_arguments(
                                fn["arguments"],
                                stats,
                                normalize_devanagari=normalize_devanagari,
                            )
                        updated_call["function"] = fn
                        new_calls.append(updated_call)
                    else:
                        new_calls.append(call)
                item["tool_calls"] = new_calls

            new_messages.append(item)
        redacted["messages"] = new_messages
    return redacted, stats


def _extract_message_texts(messages: list[dict[str, Any]]) -> list[str]:
    texts: list[str] = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if isinstance(content, str):
            texts.append(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    texts.append(part["text"])
        for call in message.get("tool_calls") or []:
            if isinstance(call, dict):
                fn = call.get("function") or {}
                if isinstance(fn.get("arguments"), str):
                    texts.append(fn["arguments"])
    return texts


def _normalize_topic(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text).casefold()
    return re.sub(r"\s+", " ", normalized).strip()


def find_blocked_topic(
    messages: list[dict[str, Any]],
    blocked_topics: list[str] | None,
) -> str | None:
    """Return the first matched blocked topic using Unicode normalization and word boundaries."""
    if not blocked_topics:
        return None
    normalized_texts = [_normalize_topic(text) for text in _extract_message_texts(messages)]
    combined = [text for text in normalized_texts if text]
    if not combined:
        return None
    for topic in blocked_topics:
        clean_topic = _normalize_topic(topic)
        if not clean_topic:
            continue
        pattern = re.compile(rf"(?<!\w){re.escape(clean_topic)}(?!\w)", re.UNICODE)
        for text in combined:
            if pattern.search(text):
                return topic
    return None
