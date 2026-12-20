from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from statistics import median

from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import PreviewCache
from app.services.ingest import album_key, artist_key, ensure_utc, track_key
from app.services.stats import (
    ScrobbleRecord,
    YearStats,
    compute_year_stats,
    stats_from_dict,
    stats_to_dict,
)
from app.sources.base import ScrobblePayload
from app.sources.listenbrainz import ListenBrainzClient, ListenBrainzError

USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{2,60}$")


class PreviewNotFoundError(RuntimeError):
    pass


class PreviewUnavailableError(RuntimeError):
    pass


@dataclass(slots=True)
class PreviewResult:
    username: str
    stats: YearStats | None
    listens_fetched: int = 0
    pages: int = 0
    range_start: datetime | None = None
    range_end: datetime | None = None
    fetched_at: datetime | None = None
    from_cache: bool = False
    empty: bool = False


def fetch_recent_listens(username: str, settings: Settings) -> tuple[list[ScrobblePayload], int]:
    """Fetch up to ``public_preview_max_pages`` pages (1000 listens each) from the public API."""
    max_listens = settings.public_preview_max_pages * settings.listenbrainz_page_size
    payloads: list[ScrobblePayload] = []
    pages = 0
    with ListenBrainzClient(
        settings.listenbrainz_base_url,
        settings.user_agent,
        timeout=settings.request_timeout_seconds,
        page_size=settings.listenbrainz_page_size,
        request_sleep=settings.listenbrainz_request_sleep,
    ) as client:
        for page in client.iter_listen_pages(username, max_pages=settings.public_preview_max_pages):
            pages += 1
            payloads.extend(page)
            if len(payloads) >= max_listens:
                payloads = payloads[:max_listens]
                break
    return payloads, pages


def _caa_album_images(payloads: list[ScrobblePayload]) -> dict[str, str]:
    """Best-effort Cover Art Archive URLs from ListenBrainz metadata (no blobs stored)."""
    images: dict[str, str] = {}
    for payload in payloads:
        if not payload.album_name:
            continue
        key = album_key(payload.artist_name, payload.album_name)
        if key in images:
            continue
        if payload.caa_release_mbid and payload.caa_id:
            images[key] = (
                f"https://coverartarchive.org/release/"
                f"{payload.caa_release_mbid}/{payload.caa_id}-500.jpg"
            )
        elif payload.release_mbid:
            images[key] = f"https://coverartarchive.org/release/{payload.release_mbid}/front-500"
        elif payload.caa_release_mbid:
            images[key] = (
                f"https://coverartarchive.org/release/{payload.caa_release_mbid}/front-500"
            )
    return images


def _build_preview_stats(
    username: str, payloads: list[ScrobblePayload], settings: Settings, now: datetime
) -> YearStats:
    records = [
        ScrobbleRecord(
            listened_at=ensure_utc(payload.listened_at),
            artist_name=payload.artist_name,
            album_name=payload.album_name,
            track_name=payload.track_name,
            recording_mbid=payload.recording_mbid,
            artist_mbid=payload.artist_mbid,
        )
        for payload in payloads
    ]
    year = max(ensure_utc(record.listened_at).astimezone(UTC).year for record in records)
    durations: dict[str, int] = {}
    artist_durations: dict[str, list[int]] = defaultdict(list)
    for payload in payloads:
        if payload.duration_ms and payload.duration_ms > 0:
            durations.setdefault(
                track_key(payload.artist_name, payload.track_name), int(payload.duration_ms)
            )
            artist_durations[artist_key(payload.artist_name)].append(int(payload.duration_ms))
    artist_medians = {
        key: int(round(median(values))) for key, values in artist_durations.items() if values
    }
    stats = compute_year_stats(
        records,
        user_name=username,
        year=year,
        tz=UTC,
        tz_name="UTC",
        durations=durations,
        artist_genres={},
        artist_medians=artist_medians,
        default_duration_ms=settings.default_track_duration_ms,
        now=now,
    )
    covers = _caa_album_images(payloads)
    for album in stats.top_albums:
        album.image_url = covers.get(album_key(album.artist, album.album))
    for track in stats.top_tracks:
        if track.album:
            track.image_url = covers.get(album_key(track.artist, track.album))
    return stats


def get_public_preview(
    session: Session,
    username: str,
    settings: Settings,
    *,
    now: datetime | None = None,
) -> PreviewResult:
    """Return a cached or freshly computed recent-wrap preview for a public username."""
    now = ensure_utc(now) if now is not None else datetime.now(UTC)
    display = username.strip()
    key = display.casefold()
    row = session.get(PreviewCache, key)
    if row is not None and ensure_utc(row.expires_at) > now:
        range_start = ensure_utc(row.range_start) if row.range_start else None
        range_end = ensure_utc(row.range_end) if row.range_end else None
        fetched_at = ensure_utc(row.fetched_at)
        if row.payload is None:
            return PreviewResult(
                username=display,
                stats=None,
                listens_fetched=row.listens_fetched,
                pages=row.pages,
                range_start=range_start,
                range_end=range_end,
                fetched_at=fetched_at,
                from_cache=True,
                empty=True,
            )
        stats = stats_from_dict(row.payload)
        return PreviewResult(
            username=stats.user_name or display,
            stats=stats,
            listens_fetched=row.listens_fetched,
            pages=row.pages,
            range_start=range_start,
            range_end=range_end,
            fetched_at=fetched_at,
            from_cache=True,
        )

    try:
        payloads, pages = fetch_recent_listens(display, settings)
    except ListenBrainzError as exc:
        message = str(exc)
        if "not found" in message.lower():
            raise PreviewNotFoundError(display) from exc
        raise PreviewUnavailableError(message) from exc

    session.execute(
        delete(PreviewCache).where(PreviewCache.expires_at < now, PreviewCache.username != key),
        execution_options={"synchronize_session": False},
    )
    session.expire_all()
    payloads = payloads[: settings.public_preview_max_pages * settings.listenbrainz_page_size]
    listen_count = len(payloads)
    range_start = min((ensure_utc(item.listened_at) for item in payloads), default=None)
    range_end = max((ensure_utc(item.listened_at) for item in payloads), default=None)
    stats: YearStats | None = None
    payload_json: dict | None = None
    if payloads:
        stats = _build_preview_stats(display, payloads, settings, now)
        payload_json = stats_to_dict(stats)

    expires_at = now + timedelta(hours=settings.public_preview_ttl_hours)
    row = session.get(PreviewCache, key)
    if row is None:
        row = PreviewCache(username=key)
        session.add(row)
    row.listens_fetched = listen_count
    row.pages = pages
    row.range_start = range_start
    row.range_end = range_end
    row.payload = payload_json
    row.fetched_at = now
    row.expires_at = expires_at
    session.commit()
    return PreviewResult(
        username=display,
        stats=stats,
        listens_fetched=listen_count,
        pages=pages,
        range_start=range_start,
        range_end=range_end,
        fetched_at=now,
        from_cache=False,
        empty=listen_count == 0,
    )
