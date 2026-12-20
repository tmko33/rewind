from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, Index, Integer, LargeBinary, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class Scrobble(Base):
    __tablename__ = "scrobbles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_name: Mapped[str] = mapped_column(String(128), nullable=False)
    listened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    artist_name: Mapped[str] = mapped_column(String(512), nullable=False)
    artist_mbid: Mapped[str | None] = mapped_column(String(64))
    album_name: Mapped[str | None] = mapped_column(String(512))
    track_name: Mapped[str] = mapped_column(String(512), nullable=False)
    recording_mbid: Mapped[str | None] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="listenbrainz")
    fingerprint: Mapped[str] = mapped_column(String(40), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("fingerprint", name="uq_scrobbles_fingerprint"),
        Index("ix_scrobbles_user_listened", "user_name", "listened_at"),
        Index("ix_scrobbles_user_artist", "user_name", "artist_name"),
    )


class Artist(Base):
    __tablename__ = "artists"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    artist_key: Mapped[str] = mapped_column(String(512), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(512), nullable=False)
    mbid: Mapped[str | None] = mapped_column(String(64))
    genres: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    genres_fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    image_path: Mapped[str | None] = mapped_column(String(512))
    image_source: Mapped[str | None] = mapped_column(String(32))
    image_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class AlbumCover(Base):
    """Cached album artwork plus the MusicBrainz/Cover Art Archive metadata used to find it."""

    __tablename__ = "album_covers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    album_key: Mapped[str] = mapped_column(String(1024), nullable=False, unique=True)
    artist_name: Mapped[str] = mapped_column(String(512), nullable=False)
    album_name: Mapped[str] = mapped_column(String(512), nullable=False)
    release_mbid: Mapped[str | None] = mapped_column(String(64))
    caa_release_mbid: Mapped[str | None] = mapped_column(String(64))
    caa_id: Mapped[str | None] = mapped_column(String(64))
    cover_path: Mapped[str | None] = mapped_column(String(512))
    cover_source: Mapped[str | None] = mapped_column(String(32))
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class TrackMeta(Base):
    __tablename__ = "tracks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    track_key: Mapped[str] = mapped_column(String(1024), nullable=False, unique=True)
    artist_name: Mapped[str] = mapped_column(String(512), nullable=False)
    track_name: Mapped[str] = mapped_column(String(512), nullable=False)
    recording_mbid: Mapped[str | None] = mapped_column(String(64))
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    duration_source: Mapped[str | None] = mapped_column(String(32))
    mb_fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duration_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class SyncState(Base):
    __tablename__ = "sync_state"

    user_name: Mapped[str] = mapped_column(String(128), primary_key=True)
    last_listened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_source: Mapped[str | None] = mapped_column(String(32))


class StatsCache(Base):
    """Precomputed year stats JSON, refreshed by `rewind refresh` so web requests stay fast."""

    __tablename__ = "stats_cache"

    user_name: Mapped[str] = mapped_column(String(128), primary_key=True)
    year: Mapped[int] = mapped_column(Integer, primary_key=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class PreviewCache(Base):
    """Cached recent-wrap preview for a public ListenBrainz username (aggregated stats only)."""

    __tablename__ = "preview_cache"

    username: Mapped[str] = mapped_column(String(128), primary_key=True)
    listens_fetched: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    pages: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    range_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    range_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (Index("ix_preview_cache_expires", "expires_at"),)


class MediaBlob(Base):
    """Cached artwork stored in Postgres so ephemeral hosts can serve /media after deploys."""

    __tablename__ = "media_blobs"

    path: Mapped[str] = mapped_column(String(512), primary_key=True)
    content_type: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    data: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
