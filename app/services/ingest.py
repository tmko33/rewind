from __future__ import annotations

import hashlib
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AlbumCover, Artist, Scrobble, TrackMeta
from app.sources.base import ScrobblePayload

_CHUNK_SIZE = 400


@lru_cache(maxsize=200_000)
def normalize_text(value: str) -> str:
    return " ".join(value.split()).casefold()


def artist_key(name: str) -> str:
    return normalize_text(name)


@lru_cache(maxsize=200_000)
def track_key(artist: str, track: str) -> str:
    return f"{normalize_text(artist)}\x1f{normalize_text(track)}"


@lru_cache(maxsize=100_000)
def album_key(artist: str, album: str) -> str:
    return f"{normalize_text(artist)}\x1f{normalize_text(album)}"


def ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def scrobble_fingerprint(user_name: str, listened_at: datetime, artist: str, track: str) -> str:
    ts = int(ensure_utc(listened_at).timestamp())
    raw = f"{user_name.casefold()}|{ts}|{normalize_text(artist)}|{normalize_text(track)}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def _chunks(values: list[str], size: int = _CHUNK_SIZE) -> Iterator[list[str]]:
    for start in range(0, len(values), size):
        yield values[start : start + size]


def _load_by(session: Session, model: Any, attr: str, keys: list[str]) -> dict[str, Any]:
    found: dict[str, Any] = {}
    column = getattr(model, attr)
    for chunk in _chunks(keys):
        for obj in session.scalars(select(model).where(column.in_(chunk))).all():
            found[getattr(obj, attr)] = obj
    return found


@dataclass(slots=True)
class IngestResult:
    received: int = 0
    inserted: int = 0
    skipped: int = 0
    artists_created: int = 0
    tracks_created: int = 0

    def merge(self, other: IngestResult) -> None:
        self.received += other.received
        self.inserted += other.inserted
        self.skipped += other.skipped
        self.artists_created += other.artists_created
        self.tracks_created += other.tracks_created


def insert_scrobbles(
    session: Session,
    user_name: str,
    payloads: Iterable[ScrobblePayload],
    *,
    source: str,
) -> IngestResult:
    """Insert new scrobbles, deduplicating by fingerprint, and upsert artist/track caches."""
    items = list(payloads)
    result = IngestResult(received=len(items))
    if not items:
        return result

    unique: dict[str, ScrobblePayload] = {}
    for payload in items:
        fingerprint = scrobble_fingerprint(
            user_name, payload.listened_at, payload.artist_name, payload.track_name
        )
        unique.setdefault(fingerprint, payload)

    existing_fps: set[str] = set()
    for chunk in _chunks(list(unique.keys())):
        existing_fps.update(
            session.scalars(
                select(Scrobble.fingerprint).where(Scrobble.fingerprint.in_(chunk))
            ).all()
        )

    new_items = [(fp, payload) for fp, payload in unique.items() if fp not in existing_fps]
    result.skipped = len(items) - len(new_items)
    if not new_items:
        return result

    artist_info: dict[str, tuple[str, str | None]] = {}
    track_info: dict[str, tuple[str, str, str | None, int | None]] = {}
    album_info: dict[str, tuple[str, str, str | None, str | None, str | None]] = {}
    for _, payload in new_items:
        akey = artist_key(payload.artist_name)
        artist_name = payload.artist_name.strip()
        current_artist = artist_info.get(akey)
        if current_artist is None or (current_artist[1] is None and payload.artist_mbid):
            artist_info[akey] = (artist_name, payload.artist_mbid)

        album_name = payload.album_name.strip() if payload.album_name else None
        if album_name and (payload.release_mbid or payload.caa_release_mbid or payload.caa_id):
            albkey = album_key(artist_name, album_name)
            current_album = album_info.get(albkey)
            if current_album is None:
                album_info[albkey] = (
                    artist_name,
                    album_name,
                    payload.release_mbid,
                    payload.caa_release_mbid,
                    payload.caa_id,
                )
            else:
                album_info[albkey] = (
                    current_album[0],
                    current_album[1],
                    current_album[2] or payload.release_mbid,
                    current_album[3] or payload.caa_release_mbid,
                    current_album[4] or payload.caa_id,
                )

        tkey = track_key(payload.artist_name, payload.track_name)
        track_name = payload.track_name.strip()
        current_track = track_info.get(tkey)
        if current_track is None:
            track_info[tkey] = (
                artist_name,
                track_name,
                payload.recording_mbid,
                payload.duration_ms,
            )
        else:
            recording_mbid = current_track[2] or payload.recording_mbid
            duration_ms = current_track[3] if current_track[3] is not None else payload.duration_ms
            track_info[tkey] = (current_track[0], current_track[1], recording_mbid, duration_ms)

    existing_artists = _load_by(session, Artist, "artist_key", list(artist_info.keys()))
    for akey, (name, mbid) in artist_info.items():
        artist = existing_artists.get(akey)
        if artist is None:
            session.add(Artist(artist_key=akey, name=name, mbid=mbid, genres=[]))
            result.artists_created += 1
        elif mbid and not artist.mbid:
            artist.mbid = mbid

    existing_tracks = _load_by(session, TrackMeta, "track_key", list(track_info.keys()))
    for tkey, (artist_name, track_name, recording_mbid, duration_ms) in track_info.items():
        track = existing_tracks.get(tkey)
        if track is None:
            session.add(
                TrackMeta(
                    track_key=tkey,
                    artist_name=artist_name,
                    track_name=track_name,
                    recording_mbid=recording_mbid,
                    duration_ms=duration_ms,
                    duration_source=source if duration_ms else None,
                )
            )
            result.tracks_created += 1
        else:
            if recording_mbid and not track.recording_mbid:
                track.recording_mbid = recording_mbid
            if (
                duration_ms
                and track.duration_source != "musicbrainz"
                and (
                    track.duration_ms is None
                    or track.duration_source not in ("demo", "musicbrainz")
                )
            ):
                track.duration_ms = duration_ms
                track.duration_source = source

    if album_info:
        existing_albums = _load_by(session, AlbumCover, "album_key", list(album_info.keys()))
        for albkey, (
            artist_name,
            album_name,
            release_mbid,
            caa_release_mbid,
            caa_id,
        ) in album_info.items():
            cover = existing_albums.get(albkey)
            if cover is None:
                session.add(
                    AlbumCover(
                        album_key=albkey,
                        artist_name=artist_name,
                        album_name=album_name,
                        release_mbid=release_mbid,
                        caa_release_mbid=caa_release_mbid,
                        caa_id=caa_id,
                    )
                )
            else:
                if release_mbid and not cover.release_mbid:
                    cover.release_mbid = release_mbid
                if caa_release_mbid and not cover.caa_release_mbid:
                    cover.caa_release_mbid = caa_release_mbid
                if caa_id and not cover.caa_id:
                    cover.caa_id = caa_id

    for fingerprint, payload in new_items:
        session.add(
            Scrobble(
                user_name=user_name,
                listened_at=ensure_utc(payload.listened_at),
                artist_name=payload.artist_name.strip(),
                artist_mbid=payload.artist_mbid,
                album_name=payload.album_name.strip() if payload.album_name else None,
                track_name=payload.track_name.strip(),
                recording_mbid=payload.recording_mbid,
                source=source,
                fingerprint=fingerprint,
            )
        )

    result.inserted = len(new_items)
    session.flush()
    return result
