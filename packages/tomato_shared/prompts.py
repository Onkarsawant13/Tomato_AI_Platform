"""Immutable prompt registry helpers with strict template variable validation."""

from __future__ import annotations

import string
import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from tomato_shared.models import Prompt, PromptVersion


class PromptError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def extract_template_variables(template: str | None) -> set[str]:
    """Parse `{var}` placeholders safely using Python's string.Formatter (no code execution)."""
    if not template:
        return set()
    variables: set[str] = set()
    formatter = string.Formatter()
    for _, field_name, format_spec, conversion in formatter.parse(template):
        if field_name is None:
            continue
        if not field_name.isidentifier():
            raise PromptError(f"Invalid template placeholder: '{{{field_name}}}'")
        if format_spec or conversion:
            raise PromptError(f"Format specs and conversions are not allowed in placeholder '{{{field_name}}}'")
        variables.add(field_name)
    return variables


def validate_template_and_declared_variables(
    system_template: str,
    user_template: str | None,
    declared_variables: list[str] | None,
) -> list[str]:
    found = extract_template_variables(system_template) | extract_template_variables(user_template)
    declared = set(declared_variables or [])
    if declared_variables is not None and declared != found:
        missing = sorted(found - declared)
        unused = sorted(declared - found)
        parts = []
        if missing:
            parts.append(f"undeclared placeholders: {missing}")
        if unused:
            parts.append(f"unused declared variables: {unused}")
        raise PromptError("Prompt variable mismatch: " + "; ".join(parts))
    return sorted(found)


def render_template(template: str, variables: dict[str, Any] | None, required: list[str]) -> str:
    provided = variables or {}
    required_set = set(required)
    provided_set = set(provided.keys())
    missing = sorted(required_set - provided_set)
    extra = sorted(provided_set - required_set)
    if missing:
        raise PromptError(f"Missing required prompt variables: {missing}")
    if extra:
        raise PromptError(f"Unexpected prompt variables: {extra}")
    # Convert values explicitly to strings without format-string attribute access.
    out = template
    for key in required_set:
        out = out.replace("{" + key + "}", str(provided[key]))
    return out


async def create_prompt_with_version(
    session: AsyncSession,
    *,
    team_id: uuid.UUID,
    slug: str,
    description: str = "",
    system_template: str,
    user_template: str | None = None,
    variables: list[str] | None = None,
    model_hint: str | None = None,
    activate: bool = True,
) -> tuple[Prompt, PromptVersion]:
    validated_vars = validate_template_and_declared_variables(
        system_template, user_template, variables
    )
    prompt = await session.scalar(
        select(Prompt).where(Prompt.team_id == team_id, Prompt.slug == slug)
    )
    if prompt is None:
        prompt = Prompt(team_id=team_id, slug=slug, description=description)
        session.add(prompt)
        await session.flush()
    max_ver = await session.scalar(
        select(func.coalesce(func.max(PromptVersion.version), 0)).where(
            PromptVersion.prompt_id == prompt.id
        )
    )
    version = PromptVersion(
        prompt_id=prompt.id,
        version=int(max_ver or 0) + 1,
        system_template=system_template,
        user_template=user_template,
        variables=validated_vars,
        model_hint=model_hint,
    )
    session.add(version)
    await session.flush()
    if activate or prompt.active_version_id is None:
        prompt.active_version_id = version.id
    await session.commit()
    return prompt, version


async def promote_prompt_version(
    session: AsyncSession,
    *,
    team_id: uuid.UUID,
    slug: str,
    version_number: int,
) -> tuple[Prompt, PromptVersion]:
    prompt = await session.scalar(
        select(Prompt).where(Prompt.team_id == team_id, Prompt.slug == slug)
    )
    if prompt is None:
        raise PromptError(f"Prompt '{slug}' not found", status_code=404)
    target = await session.scalar(
        select(PromptVersion).where(
            PromptVersion.prompt_id == prompt.id,
            PromptVersion.version == version_number,
        )
    )
    if target is None:
        raise PromptError(f"Prompt '{slug}' version {version_number} not found", status_code=404)
    prompt.active_version_id = target.id
    await session.commit()
    return prompt, target


async def resolve_prompt_version(
    session: AsyncSession,
    *,
    team_id: uuid.UUID,
    slug: str,
    version_number: int | None = None,
) -> tuple[Prompt, PromptVersion]:
    prompt = await session.scalar(
        select(Prompt).where(Prompt.team_id == team_id, Prompt.slug == slug)
    )
    if prompt is None:
        raise PromptError(f"Prompt '{slug}' not found", status_code=404)
    if version_number is not None:
        ver = await session.scalar(
            select(PromptVersion).where(
                PromptVersion.prompt_id == prompt.id,
                PromptVersion.version == version_number,
            )
        )
    elif prompt.active_version_id is not None:
        ver = await session.get(PromptVersion, prompt.active_version_id)
    else:
        ver = None
    if ver is None:
        raise PromptError(f"No matching version found for prompt '{slug}'", status_code=404)
    return prompt, ver
