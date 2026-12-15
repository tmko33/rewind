"""media blobs for ephemeral hosts

Revision ID: 0004_media_blobs
Revises: 0003_duration_checked_at
Create Date: 2026-12-15

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0004_media_blobs"
down_revision: str | None = "0003_duration_checked_at"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "media_blobs",
        sa.Column("path", sa.String(length=512), primary_key=True, nullable=False),
        sa.Column("content_type", sa.String(length=64), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("data", sa.LargeBinary(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_table("media_blobs")
