"""public preview cache

Revision ID: 0006_preview_cache
Revises: 0005_stats_cache
Create Date: 2026-12-20

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0006_preview_cache"
down_revision: str | None = "0005_stats_cache"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "preview_cache",
        sa.Column("username", sa.String(length=128), primary_key=True, nullable=False),
        sa.Column("listens_fetched", sa.Integer(), nullable=False),
        sa.Column("pages", sa.Integer(), nullable=False),
        sa.Column("range_start", sa.DateTime(timezone=True), nullable=True),
        sa.Column("range_end", sa.DateTime(timezone=True), nullable=True),
        sa.Column("payload", sa.JSON(), nullable=True),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_preview_cache_expires", "preview_cache", ["expires_at"])


def downgrade() -> None:
    op.drop_index("ix_preview_cache_expires", table_name="preview_cache")
    op.drop_table("preview_cache")
