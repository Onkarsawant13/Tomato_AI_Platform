"""OpenAI-compatible JSON Schema validation helpers (local-only, never fetches remote refs)."""

from __future__ import annotations

import json
import re
from typing import Any

MAX_SCHEMA_BYTES = 32_768
MAX_SCHEMA_DEPTH = 10
MAX_SCHEMA_NODES = 200
_REMOTE_REF_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*\n?(.*?)\n?```$", re.DOTALL | re.IGNORECASE)


class SchemaError(Exception):
    def __init__(self, message: str, code: str = "invalid_json_schema"):
        super().__init__(message)
        self.code = code


def _inspect_schema(node: Any, depth: int, counter: list[int]) -> None:
    if depth > MAX_SCHEMA_DEPTH:
        raise SchemaError(f"JSON schema exceeds maximum nesting depth of {MAX_SCHEMA_DEPTH}")
    counter[0] += 1
    if counter[0] > MAX_SCHEMA_NODES:
        raise SchemaError(f"JSON schema exceeds maximum node count of {MAX_SCHEMA_NODES}")
    if isinstance(node, dict):
        for key, value in node.items():
            if key in {"$ref", "$id", "$dynamicRef", "id"} and isinstance(value, str):
                if _REMOTE_REF_RE.match(value) or value.startswith("//"):
                    raise SchemaError(
                        "Remote schema references are not permitted",
                        code="remote_schema_forbidden",
                    )
                if key == "$ref" and not value.startswith("#"):
                    raise SchemaError(
                        "Only local fragment JSON schema $ref values are permitted",
                        code="remote_schema_forbidden",
                    )
            _inspect_schema(value, depth + 1, counter)
    elif isinstance(node, list):
        for item in node:
            _inspect_schema(item, depth + 1, counter)


def extract_response_format_schema(
    response_format: dict[str, Any] | None,
) -> tuple[str | None, dict[str, Any] | None]:
    """Return (mode, schema) for OpenAI response_format, validating client schema safety.

    mode is None, "json_object", or "json_schema".
    """
    if not response_format:
        return None, None
    if not isinstance(response_format, dict):
        raise SchemaError("response_format must be an object")
    fmt_type = response_format.get("type")
    if fmt_type == "text" or fmt_type is None:
        return None, None
    if fmt_type == "json_object":
        return "json_object", None
    if fmt_type != "json_schema":
        raise SchemaError(f"Unsupported response_format type: {fmt_type}")

    wrapper = response_format.get("json_schema")
    if not isinstance(wrapper, dict):
        raise SchemaError("response_format.json_schema must be an object")
    schema = wrapper.get("schema")
    if not isinstance(schema, dict):
        raise SchemaError("response_format.json_schema.schema must be a JSON object")

    serialized = json.dumps(schema, separators=(",", ":"))
    if len(serialized.encode("utf-8")) > MAX_SCHEMA_BYTES:
        raise SchemaError(f"JSON schema exceeds maximum size of {MAX_SCHEMA_BYTES} bytes")

    _inspect_schema(schema, 0, [0])

    try:
        from jsonschema import Draft202012Validator
        from jsonschema.exceptions import SchemaError as JSKSChemaError

        Draft202012Validator.check_schema(schema)
    except ImportError:
        _fallback_check_schema(schema)
    except JSKSChemaError as exc:
        raise SchemaError(f"Invalid JSON schema: {exc.message}") from exc

    return "json_schema", schema


def _fallback_check_schema(schema: dict[str, Any]) -> None:
    allowed_types = {"object", "array", "string", "number", "integer", "boolean", "null"}
    schema_type = schema.get("type")
    if schema_type is not None:
        if isinstance(schema_type, str) and schema_type not in allowed_types:
            raise SchemaError(f"Invalid schema type: {schema_type}")
        if isinstance(schema_type, list) and not all(t in allowed_types for t in schema_type):
            raise SchemaError("Invalid schema type list")


def _strip_code_fence(text: str) -> str:
    stripped = text.strip()
    match = _CODE_FENCE_RE.match(stripped)
    return match.group(1).strip() if match else stripped


def validate_json_output(
    content: str | None,
    mode: str,
    schema: dict[str, Any] | None,
) -> tuple[bool, str | None, str | None]:
    """Validate model output text.

    Returns (is_valid, normalized_json_text, error_message).
    """
    if not isinstance(content, str) or not content.strip():
        return False, None, "Response content is empty; expected valid JSON."
    candidate = _strip_code_fence(content)
    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError as exc:
        return False, None, f"Invalid JSON: {exc.msg} at position {exc.pos}."

    if mode == "json_object":
        if not isinstance(parsed, dict):
            return False, None, "Expected a top-level JSON object."
        return True, json.dumps(parsed, ensure_ascii=False, separators=(",", ":")), None

    if mode == "json_schema" and schema is not None:
        try:
            from jsonschema import Draft202012Validator
            from referencing import Registry

            def _block_remote(uri: str):
                raise ValueError(f"Remote schema resolution blocked: {uri}")

            registry = Registry(retrieve=_block_remote)
            validator = Draft202012Validator(schema, registry=registry)
            validator.validate(parsed)
        except ImportError:
            err = _fallback_validate(parsed, schema)
            if err:
                return False, None, err
        except Exception as exc:
            message = getattr(exc, "message", str(exc))
            return False, None, f"Schema validation failed: {message}"
        return True, json.dumps(parsed, ensure_ascii=False, separators=(",", ":")), None

    return True, candidate, None


def _fallback_validate(instance: Any, schema: dict[str, Any], path: str = "$") -> str | None:
    expected = schema.get("type")
    type_map = {
        "object": dict,
        "array": list,
        "string": str,
        "boolean": bool,
        "null": type(None),
    }
    if expected == "integer":
        if not (isinstance(instance, int) and not isinstance(instance, bool)):
            return f"{path}: expected integer"
    elif expected == "number":
        if not (isinstance(instance, (int, float)) and not isinstance(instance, bool)):
            return f"{path}: expected number"
    elif expected in type_map:
        if expected == "object" and not isinstance(instance, dict):
            return f"{path}: expected object"
        if not isinstance(instance, type_map[expected]):
            return f"{path}: expected {expected}"
    if "enum" in schema and instance not in schema["enum"]:
        return f"{path}: value not in enum {schema['enum']}"
    if isinstance(instance, dict):
        for req in schema.get("required", []):
            if req not in instance:
                return f"{path}: missing required property '{req}'"
        props = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            extra = set(instance.keys()) - set(props.keys())
            if extra:
                return f"{path}: unexpected properties {sorted(extra)}"
        for key, prop_schema in props.items():
            if key in instance and isinstance(prop_schema, dict):
                err = _fallback_validate(instance[key], prop_schema, f"{path}.{key}")
                if err:
                    return err
    if isinstance(instance, list) and isinstance(schema.get("items"), dict):
        for idx, item in enumerate(instance):
            err = _fallback_validate(item, schema["items"], f"{path}[{idx}]")
            if err:
                return err
    return None
