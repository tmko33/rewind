"""precomputed year stats cache

Revision ID: 0005_stats_cache
Revises: 0004_media_blobs
Create Date: 2026-12-15

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0005_stats_cache"
down_revision: str | None = "0004_media_blobs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "stats_cache",
        sa.Column("user_name", sa.String(length=128), primary_key=True, nullable=False),
        sa.Column("year", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column(
            "computed_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_table("stats_cache")
