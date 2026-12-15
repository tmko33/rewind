"""track duration resolution marker

Revision ID: 0003_duration_checked_at
Revises: 0002_images
Create Date: 2026-12-15

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0003_duration_checked_at"
down_revision: str | None = "0002_images"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "tracks",
        sa.Column("duration_checked_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("tracks", "duration_checked_at")
