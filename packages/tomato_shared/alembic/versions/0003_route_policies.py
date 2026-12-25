"""Allow per-route team policies and configurable quality scores."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0003_route_policies"
down_revision = "0002_free_tier_providers"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("routing_policies_team_id_key", "routing_policies", type_="unique")
    op.create_index("ix_routing_policies_team_id", "routing_policies", ["team_id"])
    op.create_unique_constraint(
        "uq_routing_policy_team_route", "routing_policies", ["team_id", "route"]
    )
    op.add_column(
        "routing_policies",
        sa.Column(
            "quality_scores",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("routing_policies", "quality_scores")
    op.drop_constraint("uq_routing_policy_team_route", "routing_policies", type_="unique")
    op.drop_index("ix_routing_policies_team_id", table_name="routing_policies")
    op.create_unique_constraint(
        "routing_policies_team_id_key", "routing_policies", ["team_id"]
    )
