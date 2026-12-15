"""initial schema

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-14

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001_initial"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "scrobbles",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_name", sa.String(length=128), nullable=False),
        sa.Column("listened_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("artist_name", sa.String(length=512), nullable=False),
        sa.Column("artist_mbid", sa.String(length=64), nullable=True),
        sa.Column("album_name", sa.String(length=512), nullable=True),
        sa.Column("track_name", sa.String(length=512), nullable=False),
        sa.Column("recording_mbid", sa.String(length=64), nullable=True),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("fingerprint", sa.String(length=40), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.UniqueConstraint("fingerprint", name="uq_scrobbles_fingerprint"),
    )
    op.create_index("ix_scrobbles_user_listened", "scrobbles", ["user_name", "listened_at"])
    op.create_index("ix_scrobbles_user_artist", "scrobbles", ["user_name", "artist_name"])

    op.create_table(
        "artists",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("artist_key", sa.String(length=512), nullable=False),
        sa.Column("name", sa.String(length=512), nullable=False),
        sa.Column("mbid", sa.String(length=64), nullable=True),
        sa.Column("genres", sa.JSON(), nullable=False),
        sa.Column("genres_fetched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.UniqueConstraint("artist_key", name="uq_artists_artist_key"),
    )

    op.create_table(
        "tracks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("track_key", sa.String(length=1024), nullable=False),
        sa.Column("artist_name", sa.String(length=512), nullable=False),
        sa.Column("track_name", sa.String(length=512), nullable=False),
        sa.Column("recording_mbid", sa.String(length=64), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("duration_source", sa.String(length=32), nullable=True),
        sa.Column("mb_fetched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.UniqueConstraint("track_key", name="uq_tracks_track_key"),
    )

    op.create_table(
        "sync_state",
        sa.Column("user_name", sa.String(length=128), primary_key=True),
        sa.Column("last_listened_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_source", sa.String(length=32), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("sync_state")
    op.drop_table("tracks")
    op.drop_table("artists")
    op.drop_index("ix_scrobbles_user_artist", table_name="scrobbles")
    op.drop_index("ix_scrobbles_user_listened", table_name="scrobbles")
    op.drop_table("scrobbles")
