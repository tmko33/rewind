from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Artist, Scrobble, TrackMeta
from app.services.ingest import artist_key, track_key


class MusicBrainzError(RuntimeError):
    pass


class MusicBrainzClient:
    """Minimal MusicBrainz client (1 request/second, descriptive User-Agent)."""

    def __init__(
        self,
        base_url: str,
        user_agent: str,
        *,
        timeout: float = 30.0,
        sleep_seconds: float = 1.1,
        max_retries: int = 3,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._sleep_seconds = sleep_seconds
        self._max_retries = max_retries
        self._sleep = sleep
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers={"User-Agent": user_agent, "Accept": "application/json"},
            timeout=timeout,
            transport=transport,
        )

    def __enter__(self) -> MusicBrainzClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def _request_json(self, path: str, params: dict[str, Any]) -> Any:
        last_error: Exception | None = None
        for attempt in range(self._max_retries):
            try:
                response = self._client.get(path, params={**params, "fmt": "json"})
            except httpx.HTTPError as exc:
                last_error = exc
                if attempt + 1 < self._max_retries:
                    self._sleep(2**attempt)
                    continue
                break

            if response.status_code == 404:
                self._sleep(self._sleep_seconds)
                return None
            if response.status_code == 429 or response.status_code >= 500:
                last_error = MusicBrainzError(f"MusicBrainz HTTP {response.status_code} for {path}")
                if attempt + 1 < self._max_retries:
                    self._sleep(max(2**attempt, 1.0))
                    continue
            if response.status_code >= 400:
                raise MusicBrainzError(
                    f"MusicBrainz HTTP {response.status_code} for {path}: {response.text[:200]}"
                )

            data = response.json()
            self._sleep(self._sleep_seconds)
            return data
        raise MusicBrainzError(f"MusicBrainz request failed: {last_error}")

    def search_artist(self, name: str) -> str | None:
        query = f'artist:"{name.replace(chr(34), "")}"'
        data = self._request_json("/artist", {"query": query, "limit": 5})
        if not isinstance(data, dict):
            return None
        for artist in data.get("artists") or []:
            if str(artist.get("name") or "").casefold() == name.casefold():
                mbid = artist.get("id")
                return str(mbid) if mbid else None
        return None

    def get_artist_genres(self, mbid: str) -> list[str]:
        data = self._request_json(f"/artist/{mbid}", {"inc": "genres+tags"})
        if not isinstance(data, dict):
            return []
        result: list[str] = []
        seen: set[str] = set()
        for field in ("genres", "tags"):
            items = data.get(field) or []
            if not items:
                continue
            for item in sorted(items, key=lambda entry: -(entry.get("count") or 0)):
                name = str(item.get("name") or "").strip()
                if not name or name.casefold() in seen:
                    continue
                seen.add(name.casefold())
                result.append(name)
                if len(result) >= 8:
                    break
            if result:
                break
        return result

    def get_recording_length(self, mbid: str) -> int | None:
        data = self._request_json(f"/recording/{mbid}", {})
        if not isinstance(data, dict):
            return None
        length = data.get("length")
        try:
            return int(length) if length is not None else None
        except (TypeError, ValueError):
            return None


@dataclass(slots=True)
class GenreEnrichResult:
    candidates: int = 0
    considered: int = 0
    updated: int = 0
    skipped_cached: int = 0
    without_mbid: int = 0
    failed: int = 0


@dataclass(slots=True)
class DurationEnrichResult:
    candidates: int = 0
    considered: int = 0
    updated: int = 0
    skipped_cached: int = 0
    without_mbid: int = 0
    no_length: int = 0
    failed: int = 0


def enrich_genres(
    session: Session,
    user_name: str,
    client: MusicBrainzClient,
    *,
    limit: int = 150,
    force: bool = False,
    now: datetime | None = None,
    progress: Callable[[int, int, str], None] | None = None,
) -> GenreEnrichResult:
    now = now or datetime.now(UTC)
    result = GenreEnrichResult()
    rows = session.execute(
        select(Scrobble.artist_name, func.count().label("plays"))
        .where(Scrobble.user_name == user_name)
        .group_by(Scrobble.artist_name)
        .order_by(func.count().desc(), Scrobble.artist_name)
        .limit(limit)
    ).all()
    result.candidates = len(rows)

    for index, (artist_name, _plays) in enumerate(rows, start=1):
        key = artist_key(artist_name)
        artist = session.scalar(select(Artist).where(Artist.artist_key == key))
        if artist is None:
            artist = Artist(artist_key=key, name=artist_name.strip(), genres=[])
            session.add(artist)
            session.flush()

        if artist.genres_fetched_at is not None and not force:
            result.skipped_cached += 1
            if progress is not None:
                progress(index, len(rows), artist.name)
            continue

        result.considered += 1
        try:
            mbid = artist.mbid
            if not mbid:
                mbid = client.search_artist(artist.name or artist_name)
                if mbid:
                    artist.mbid = mbid
            if not mbid:
                result.without_mbid += 1
                artist.genres = []
                artist.genres_fetched_at = now
            else:
                genres = client.get_artist_genres(mbid)
                artist.genres = genres
                artist.genres_fetched_at = now
                result.updated += 1
        except MusicBrainzError:
            result.failed += 1

        if index % 10 == 0:
            session.commit()
        if progress is not None:
            progress(index, len(rows), artist.name)

    session.commit()
    return result


def enrich_durations(
    session: Session,
    user_name: str,
    client: MusicBrainzClient,
    *,
    limit: int = 300,
    force: bool = False,
    now: datetime | None = None,
    progress: Callable[[int, int, str], None] | None = None,
) -> DurationEnrichResult:
    now = now or datetime.now(UTC)
    result = DurationEnrichResult()
    rows = session.execute(
        select(Scrobble.artist_name, Scrobble.track_name, func.count().label("plays"))
        .where(Scrobble.user_name == user_name)
        .group_by(Scrobble.artist_name, Scrobble.track_name)
        .order_by(func.count().desc(), Scrobble.artist_name, Scrobble.track_name)
        .limit(limit)
    ).all()
    result.candidates = len(rows)

    for index, (artist_name, track_name, _plays) in enumerate(rows, start=1):
        key = track_key(artist_name, track_name)
        track = session.scalar(select(TrackMeta).where(TrackMeta.track_key == key))
        if track is None:
            track = TrackMeta(
                track_key=key,
                artist_name=artist_name.strip(),
                track_name=track_name.strip(),
            )
            session.add(track)
            session.flush()

        if track.mb_fetched_at is not None and not force:
            result.skipped_cached += 1
            if progress is not None:
                progress(index, len(rows), track_name)
            continue

        result.considered += 1
        recording_mbid = track.recording_mbid
        if not recording_mbid:
            recording_mbid = session.scalar(
                select(Scrobble.recording_mbid)
                .where(
                    Scrobble.user_name == user_name,
                    Scrobble.artist_name == artist_name,
                    Scrobble.track_name == track_name,
                    Scrobble.recording_mbid.is_not(None),
                )
                .limit(1)
            )
            if recording_mbid:
                track.recording_mbid = recording_mbid

        if not recording_mbid:
            result.without_mbid += 1
            track.mb_fetched_at = now
        else:
            try:
                length = client.get_recording_length(recording_mbid)
            except MusicBrainzError:
                result.failed += 1
                length = None
                failed = True
            else:
                failed = False
            if not failed:
                track.mb_fetched_at = now
                if length and length > 0:
                    track.duration_ms = length
                    track.duration_source = "musicbrainz"
                    result.updated += 1
                else:
                    result.no_length += 1

        if index % 10 == 0:
            session.commit()
        if progress is not None:
            progress(index, len(rows), track_name)

    session.commit()
    return result
