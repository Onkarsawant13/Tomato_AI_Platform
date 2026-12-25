"""Add optional expires_at column to api_keys for self-service demo key expiry."""

from alembic import op
import sqlalchemy as sa

revision = "0009_api_key_expires_at"
down_revision = "0008_phase7_refund_agent"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("api_keys", sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("api_keys", "expires_at")
