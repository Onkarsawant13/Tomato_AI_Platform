"""Deterministic A/B model routing assignment (Phase 9 bonus)."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass


@dataclass(frozen=True)
class ABVariant:
    provider: str
    weight: int  # integer percentage (0..100)


def assign_ab_variant(
    *,
    team_id: str,
    route: str,
    subject_key: str,
    variants: list[ABVariant],
) -> ABVariant:
    """Deterministically assign a variant based on SHA-256 hash bucket over configured weights."""
    if not variants:
        raise ValueError("At least one A/B variant is required")
    total_weight = sum(v.weight for v in variants)
    if total_weight <= 0:
        raise ValueError("Variant weights must sum to a positive integer")
    digest = hashlib.sha256(f"{team_id}:{route}:{subject_key}".encode("utf-8")).digest()
    bucket = int.from_bytes(digest[:8], "big") % total_weight
    cursor = 0
    for variant in variants:
        if variant.weight <= 0:
            continue
        cursor += variant.weight
        if bucket < cursor:
            return variant
    return variants[-1]
