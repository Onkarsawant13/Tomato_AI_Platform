"""Add Phase 3 budget reservations, usage ledger, and policy violations."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0004_phase3_budgets_guardrails"
down_revision = "0003_route_policies"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column(
        "teams",
        "budget_inr",
        existing_type=sa.Float(),
        type_=sa.Numeric(18, 6),
        postgresql_using="budget_inr::numeric(18,6)",
    )
    op.add_column("teams", sa.Column("token_budget", sa.BigInteger(), nullable=True))
    op.add_column(
        "teams",
        sa.Column("guardrail_policy_version", sa.Integer(), server_default="1", nullable=False),
    )

    op.create_table(
        "usage_reservations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("idempotency_key", sa.String(160), nullable=False, unique=True),
        sa.Column("request_id", sa.String(64), nullable=False),
        sa.Column(
            "team_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("teams.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("budget_period", sa.String(16), nullable=False),
        sa.Column("attempt_type", sa.String(32), nullable=False, server_default="primary"),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("model", sa.String(120), nullable=False),
        sa.Column("reserved_input_tokens", sa.Integer(), nullable=False),
        sa.Column("reserved_output_tokens", sa.Integer(), nullable=False),
        sa.Column("reserved_micro_inr", sa.BigInteger(), nullable=False),
        sa.Column("actual_input_tokens", sa.Integer(), nullable=True),
        sa.Column("actual_output_tokens", sa.Integer(), nullable=True),
        sa.Column("actual_micro_inr", sa.BigInteger(), nullable=True),
        sa.Column("status", sa.String(24), nullable=False, server_default="reserved"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_usage_reservations_request_id", "usage_reservations", ["request_id"])
    op.create_index("ix_usage_reservations_team_id", "usage_reservations", ["team_id"])
    op.create_index("ix_usage_reservations_budget_period", "usage_reservations", ["budget_period"])
    op.create_index("ix_usage_reservations_status", "usage_reservations", ["status"])

    op.create_table(
        "usage_ledger",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("idempotency_key", sa.String(160), nullable=False, unique=True),
        sa.Column("request_id", sa.String(64), nullable=False),
        sa.Column(
            "team_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("teams.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "api_key_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("api_keys.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("budget_period", sa.String(16), nullable=False),
        sa.Column("attempt_type", sa.String(32), nullable=False, server_default="primary"),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("model", sa.String(120), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("total_tokens", sa.Integer(), nullable=True),
        sa.Column(
            "usage_details",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("usage_status", sa.String(24), nullable=False),
        sa.Column("reference_cost_micro_inr", sa.BigInteger(), nullable=True),
        sa.Column("actual_billed_cost_micro_inr", sa.BigInteger(), nullable=True),
        sa.Column("cost_basis", sa.String(24), nullable=False, server_default="unknown"),
        sa.Column("price_source", sa.String(512), nullable=True),
        sa.Column("price_as_of", sa.String(10), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_usage_ledger_request_id", "usage_ledger", ["request_id"])
    op.create_index("ix_usage_ledger_team_id", "usage_ledger", ["team_id"])
    op.create_index("ix_usage_ledger_budget_period", "usage_ledger", ["budget_period"])

    op.create_table(
        "policy_violations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("request_id", sa.String(64), nullable=False),
        sa.Column(
            "team_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("teams.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("violation_type", sa.String(32), nullable=False),
        sa.Column("rule", sa.String(120), nullable=True),
        sa.Column(
            "details",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_policy_violations_request_id", "policy_violations", ["request_id"])
    op.create_index("ix_policy_violations_team_id", "policy_violations", ["team_id"])
    op.create_index("ix_policy_violations_violation_type", "policy_violations", ["violation_type"])


def downgrade() -> None:
    op.drop_table("policy_violations")
    op.drop_table("usage_ledger")
    op.drop_table("usage_reservations")
    op.drop_column("teams", "guardrail_policy_version")
    op.drop_column("teams", "token_budget")
    op.alter_column(
        "teams",
        "budget_inr",
        existing_type=sa.Numeric(18, 6),
        type_=sa.Float(),
        postgresql_using="budget_inr::double precision",
    )
