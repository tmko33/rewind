"""artist images and album covers cache

Revision ID: 0002_images
Revises: 0001_initial
Create Date: 2026-12-15

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_images"
down_revision: str | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("artists", sa.Column("image_path", sa.String(length=512), nullable=True))
    op.add_column("artists", sa.Column("image_source", sa.String(length=32), nullable=True))
    op.add_column(
        "artists", sa.Column("image_checked_at", sa.DateTime(timezone=True), nullable=True)
    )

    op.create_table(
        "album_covers",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("album_key", sa.String(length=1024), nullable=False),
        sa.Column("artist_name", sa.String(length=512), nullable=False),
        sa.Column("album_name", sa.String(length=512), nullable=False),
        sa.Column("release_mbid", sa.String(length=64), nullable=True),
        sa.Column("caa_release_mbid", sa.String(length=64), nullable=True),
        sa.Column("caa_id", sa.String(length=64), nullable=True),
        sa.Column("cover_path", sa.String(length=512), nullable=True),
        sa.Column("cover_source", sa.String(length=32), nullable=True),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.UniqueConstraint("album_key", name="uq_album_covers_album_key"),
    )


def downgrade() -> None:
    op.drop_table("album_covers")
    op.drop_column("artists", "image_checked_at")
    op.drop_column("artists", "image_source")
    op.drop_column("artists", "image_path")
