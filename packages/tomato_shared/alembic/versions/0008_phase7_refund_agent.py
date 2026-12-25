"""Add Phase 7 mock orders and refunds tables with seeded demo orders."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0008_phase7_refund_agent"
down_revision = "0007_phase6_traces"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mock_orders",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("order_code", sa.String(40), nullable=False, unique=True),
        sa.Column("customer_id", sa.String(64), nullable=False),
        sa.Column("item_summary", sa.String(256), nullable=False),
        sa.Column("amount_micro_inr", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_mock_orders_order_code", "mock_orders", ["order_code"])
    op.create_index("ix_mock_orders_customer_id", "mock_orders", ["customer_id"])

    op.create_table(
        "mock_refunds",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("idempotency_key", sa.String(120), nullable=False, unique=True),
        sa.Column(
            "order_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("mock_orders.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("customer_id", sa.String(64), nullable=False),
        sa.Column("amount_micro_inr", sa.BigInteger(), nullable=False),
        sa.Column("reason", sa.String(512), nullable=False),
        sa.Column("status", sa.String(32), server_default="processed", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_mock_refunds_order_id", "mock_refunds", ["order_id"])
    op.create_index("ix_mock_refunds_customer_id", "mock_refunds", ["customer_id"])

    op.execute(
        sa.text(
            """
            INSERT INTO mock_orders (id, order_code, customer_id, item_summary, amount_micro_inr, status, delivered_at)
            VALUES
              (gen_random_uuid(), 'ORD-1001', 'cust_asha', 'Paneer Tikka Bowl + Mango Lassi', 450000000, 'damaged', now() - interval '1 day'),
              (gen_random_uuid(), 'ORD-1002', 'cust_asha', 'Masala Dosa Combo', 220000000, 'delivered', now() - interval '2 days'),
              (gen_random_uuid(), 'ORD-1003', 'cust_asha', 'Cold Coffee Pack', 180000000, 'delivered', now() - interval '14 days'),
              (gen_random_uuid(), 'ORD-2001', 'cust_rohan', 'Hyderabadi Biryani Family Pack', 899000000, 'damaged', now() - interval '1 day')
            ON CONFLICT (order_code) DO NOTHING
            """
        )
    )


def downgrade() -> None:
    op.drop_table("mock_refunds")
    op.drop_table("mock_orders")
