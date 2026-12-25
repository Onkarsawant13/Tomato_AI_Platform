"""Add Phase 6 traces table for async Redis Streams trace pipeline."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0007_phase6_traces"
down_revision = "0006_phase5_prompts_evals"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "traces",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("request_id", sa.String(64), nullable=False, unique=True),
        sa.Column(
            "team_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("teams.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("route", sa.String(120), server_default="default", nullable=False),
        sa.Column("policy", sa.String(32), server_default="cheapest", nullable=False),
        sa.Column("requested_model", sa.String(120), server_default="auto", nullable=False),
        sa.Column("provider", sa.String(32), nullable=True),
        sa.Column("model", sa.String(120), nullable=True),
        sa.Column(
            "attempts",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("retry_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("fallback_used", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("total_tokens", sa.Integer(), nullable=True),
        sa.Column("reference_cost_micro_inr", sa.BigInteger(), nullable=True),
        sa.Column("actual_billed_cost_micro_inr", sa.BigInteger(), nullable=True),
        sa.Column("total_latency_ms", sa.Float(), server_default="0", nullable=False),
        sa.Column("ttft_ms", sa.Float(), nullable=True),
        sa.Column("gateway_overhead_ms", sa.Float(), nullable=True),
        sa.Column("cache_hit", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("cache_match_type", sa.String(24), nullable=True),
        sa.Column(
            "guardrail_decisions",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("prompt_version", sa.String(120), nullable=True),
        sa.Column("status_code", sa.Integer(), server_default="200", nullable=False),
        sa.Column("status", sa.String(24), server_default="ok", nullable=False),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_traces_request_id", "traces", ["request_id"])
    op.create_index("ix_traces_team_id", "traces", ["team_id"])
    op.create_index("ix_traces_provider", "traces", ["provider"])
    op.create_index("ix_traces_status", "traces", ["status"])
    op.create_index("ix_traces_created_at", "traces", ["created_at"])


def downgrade() -> None:
    op.drop_table("traces")
