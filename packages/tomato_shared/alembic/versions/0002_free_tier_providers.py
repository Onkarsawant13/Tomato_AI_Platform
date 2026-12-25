"""Seed free-tier providers and identify published reference pricing."""

from alembic import op
import sqlalchemy as sa

revision = "0002_free_tier_providers"
down_revision = "0001_initial"
branch_labels = None
depends_on = None

GEMINI_SOURCE = "https://aistudio.google.com/docs/models/gemini-3.5-flash-lite"
GROQ_SOURCE = "https://console.groq.com/docs/model/openai/gpt-oss-20b"
AS_OF = "2026-12-25"


def upgrade() -> None:
    op.add_column(
        "providers",
        sa.Column("pricing_basis", sa.String(24), server_default="reference", nullable=False),
    )
    op.add_column("providers", sa.Column("reference_price_source", sa.String(512)))
    op.add_column("providers", sa.Column("reference_price_as_of", sa.String(10)))
    op.execute(
        sa.text(
            "UPDATE providers SET enabled = false, pricing_basis = 'disabled' "
            "WHERE name NOT IN ('gemini', 'groq')"
        )
    )
    op.execute(
        sa.text(
            """
            INSERT INTO providers (
                id, name, enabled, base_url, model_name,
                input_price_per_million_usd, output_price_per_million_usd,
                pricing_basis, reference_price_source, reference_price_as_of, created_at
            ) VALUES (
                gen_random_uuid(), 'gemini', true,
                'https://generativelanguage.googleapis.com/v1beta',
                'gemini-3.5-flash-lite', 0.30, 2.50, 'reference', :source, :as_of, now()
            )
            ON CONFLICT (name) DO UPDATE SET
                enabled = EXCLUDED.enabled,
                base_url = EXCLUDED.base_url,
                model_name = EXCLUDED.model_name,
                input_price_per_million_usd = EXCLUDED.input_price_per_million_usd,
                output_price_per_million_usd = EXCLUDED.output_price_per_million_usd,
                pricing_basis = EXCLUDED.pricing_basis,
                reference_price_source = EXCLUDED.reference_price_source,
                reference_price_as_of = EXCLUDED.reference_price_as_of
            """
        ).bindparams(source=GEMINI_SOURCE, as_of=AS_OF)
    )
    op.execute(
        sa.text(
            """
            INSERT INTO providers (
                id, name, enabled, base_url, model_name,
                input_price_per_million_usd, output_price_per_million_usd,
                pricing_basis, reference_price_source, reference_price_as_of, created_at
            ) VALUES (
                gen_random_uuid(), 'groq', true,
                'https://api.groq.com/openai/v1',
                'openai/gpt-oss-20b', 0.17, 0.36, 'reference', :source, :as_of, now()
            )
            ON CONFLICT (name) DO UPDATE SET
                enabled = EXCLUDED.enabled,
                base_url = EXCLUDED.base_url,
                model_name = EXCLUDED.model_name,
                input_price_per_million_usd = EXCLUDED.input_price_per_million_usd,
                output_price_per_million_usd = EXCLUDED.output_price_per_million_usd,
                pricing_basis = EXCLUDED.pricing_basis,
                reference_price_source = EXCLUDED.reference_price_source,
                reference_price_as_of = EXCLUDED.reference_price_as_of
            """
        ).bindparams(source=GROQ_SOURCE, as_of=AS_OF)
    )


def downgrade() -> None:
    op.execute(sa.text("DELETE FROM providers WHERE name = 'groq'"))
    op.execute(sa.text("DELETE FROM providers WHERE name = 'gemini'"))
    op.drop_column("providers", "reference_price_as_of")
    op.drop_column("providers", "reference_price_source")
    op.drop_column("providers", "pricing_basis")
