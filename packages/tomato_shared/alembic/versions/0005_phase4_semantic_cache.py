"""Add Phase 4 semantic cache (pgvector) and cache metric events."""

from alembic import op
import sqlalchemy as sa
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

revision = "0005_phase4_semantic_cache"
down_revision = "0004_phase3_budgets_guardrails"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(sa.text("CREATE EXTENSION IF NOT EXISTS vector"))
    op.create_table(
        "semantic_cache",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "team_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("teams.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("context_hash", sa.String(64), nullable=False),
        sa.Column("exact_key", sa.String(64), nullable=False),
        sa.Column("normalized_query", sa.Text(), nullable=False),
        sa.Column("embedding", Vector(384), nullable=True),
        sa.Column("response_payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("model", sa.String(120), nullable=False),
        sa.Column("prompt_version", sa.String(120), nullable=True),
        sa.Column("reference_cost_micro_inr", sa.BigInteger(), nullable=True),
        sa.Column("hit_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("team_id", "exact_key", name="uq_semantic_cache_team_exact"),
    )
    op.create_index("ix_semantic_cache_team_id", "semantic_cache", ["team_id"])
    op.create_index("ix_semantic_cache_context_hash", "semantic_cache", ["context_hash"])
    op.create_index("ix_semantic_cache_exact_key", "semantic_cache", ["exact_key"])
    op.create_index("ix_semantic_cache_expires_at", "semantic_cache", ["expires_at"])

    op.create_table(
        "cache_metric_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "team_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("teams.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("match_type", sa.String(24), nullable=False),
        sa.Column("latency_ms", sa.Float(), server_default="0", nullable=False),
        sa.Column("similarity", sa.Float(), nullable=True),
        sa.Column("saved_reference_micro_inr", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("reason", sa.String(120), server_default="", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_cache_metric_events_team_id", "cache_metric_events", ["team_id"])
    op.create_index("ix_cache_metric_events_match_type", "cache_metric_events", ["match_type"])


def downgrade() -> None:
    op.drop_table("cache_metric_events")
    op.drop_table("semantic_cache")
