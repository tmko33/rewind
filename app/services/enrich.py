from __future__ import annotations

import re
import time
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Artist, Scrobble, TrackMeta
from app.services.ingest import artist_key, ensure_utc, track_key

_BRACKETS_RE = re.compile(r"[\(\[（【].*?[\)\]）】]")


def match_key(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return "".join(ch for ch in normalized if ch.isalnum())


def name_variants(name: str) -> list[str]:
    """Name variants used when an artist is written with a translated alias or punctuation."""
    base = " ".join(name.split())
    raw = [base]
    stripped = " ".join(_BRACKETS_RE.sub(" ", base).split())
    if stripped and stripped != base:
        raw.append(stripped)
    for group in re.findall(r"[\(\[（【](.*?)[\)\]）】]", base):
        cleaned = " ".join(group.split())
        if cleaned:
            raw.append(cleaned)
    variants: list[str] = []
    seen: set[str] = set()
    for variant in raw:
        key = variant.casefold()
        if variant and key not in seen:
            seen.add(key)
            variants.append(variant)
    return variants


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
        max_retries: int = 4,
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
                    # The public MusicBrainz server often answers 503 "currently busy";
                    # back off generously instead of hammering it.
                    self._sleep(max(3.0 * (attempt + 1), 1.0))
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
        variants = name_variants(name)
        target_keys = {match_key(variant) for variant in variants}
        for variant in variants:
            query = f'artist:"{variant.replace(chr(34), "")}"'
            data = self._request_json("/artist", {"query": query, "limit": 5})
            if not isinstance(data, dict):
                continue
            for artist in data.get("artists") or []:
                candidate_name = str(artist.get("name") or "")
                if match_key(candidate_name) in target_keys:
                    mbid = artist.get("id")
                    if mbid:
                        return str(mbid)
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


class ITunesGenreFallback:
    """Fallback genre source for artists without MusicBrainz genres/tags (iTunes album genre)."""

    def __init__(
        self,
        user_agent: str = "Rewind/0.1",
        *,
        timeout: float = 30.0,
        sleep_seconds: float = 2.0,
        sleep: Callable[[float], None] = time.sleep,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._sleep_seconds = sleep_seconds
        self._sleep = sleep
        self._client = httpx.Client(
            headers={"User-Agent": user_agent, "Accept": "application/json"},
            timeout=timeout,
            transport=transport,
        )

    def __enter__(self) -> ITunesGenreFallback:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def lookup_genre(self, artist_name: str) -> list[str]:
        variants = name_variants(artist_name)
        target_keys = {match_key(variant) for variant in variants}
        for variant in variants:
            try:
                response = self._client.get(
                    "https://itunes.apple.com/search",
                    params={"term": variant, "entity": "album", "limit": 10},
                )
            except httpx.HTTPError:
                continue
            finally:
                if self._sleep_seconds > 0:
                    self._sleep(self._sleep_seconds)
            if response.status_code != 200:
                continue
            try:
                data = response.json()
            except ValueError:
                continue
            genres: list[str] = []
            seen: set[str] = set()
            for item in data.get("results") or []:
                if match_key(str(item.get("artistName") or "")) not in target_keys:
                    continue
                genre = str(item.get("primaryGenreName") or "").strip()
                if genre and genre.casefold() not in seen:
                    seen.add(genre.casefold())
                    genres.append(genre)
                if len(genres) >= 3:
                    break
            if genres:
                return genres
        return []


@dataclass(slots=True)
class GenreEnrichResult:
    candidates: int = 0
    considered: int = 0
    updated: int = 0
    skipped_cached: int = 0
    without_mbid: int = 0
    no_genres: int = 0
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


def select_artist_candidates(
    session: Session,
    user_name: str,
    *,
    overall_limit: int,
    per_year_limit: int | None = None,
    tz: ZoneInfo = UTC,
) -> list[str]:
    """Top artists overall plus the top artists of each year (so yearly top 10s get genres)."""
    rows = session.execute(
        select(Scrobble.artist_name, Scrobble.listened_at).where(Scrobble.user_name == user_name)
    ).all()
    overall: Counter[str] = Counter()
    by_year: dict[int, Counter[str]] = defaultdict(Counter)
    for artist_name, listened_at in rows:
        overall[artist_name] += 1
        if per_year_limit:
            local_year = ensure_utc(listened_at).astimezone(tz).year
            by_year[local_year][artist_name] += 1

    selected: list[str] = []
    seen: set[str] = set()

    def add(name: str) -> None:
        if name not in seen:
            seen.add(name)
            selected.append(name)

    for name, _ in sorted(overall.items(), key=lambda item: (-item[1], item[0]))[:overall_limit]:
        add(name)
    if per_year_limit:
        for year in sorted(by_year, reverse=True):
            year_top = sorted(by_year[year].items(), key=lambda item: (-item[1], item[0]))
            for name, _ in year_top[:per_year_limit]:
                add(name)
    return selected


def enrich_genres(
    session: Session,
    user_name: str,
    client: MusicBrainzClient,
    *,
    limit: int = 150,
    per_year_limit: int | None = None,
    tz: ZoneInfo = UTC,
    force: bool = False,
    retry_empty: bool = False,
    genre_fallback: ITunesGenreFallback | None = None,
    now: datetime | None = None,
    progress: Callable[[int, int, str], None] | None = None,
) -> GenreEnrichResult:
    now = now or datetime.now(UTC)
    result = GenreEnrichResult()
    artist_names = select_artist_candidates(
        session,
        user_name,
        overall_limit=limit,
        per_year_limit=per_year_limit,
        tz=tz,
    )
    result.candidates = len(artist_names)

    for index, artist_name in enumerate(artist_names, start=1):
        key = artist_key(artist_name)
        artist = session.scalar(select(Artist).where(Artist.artist_key == key))
        if artist is None:
            artist = Artist(artist_key=key, name=artist_name.strip(), genres=[])
            session.add(artist)
            session.flush()

        retrying_empty = retry_empty and not artist.genres
        if artist.genres_fetched_at is not None and not force and not retrying_empty:
            result.skipped_cached += 1
            if progress is not None:
                progress(index, len(artist_names), artist.name)
            continue

        result.considered += 1
        display_name = artist.name or artist_name
        try:
            mbid = artist.mbid
            if not mbid:
                mbid = client.search_artist(display_name)
                if mbid:
                    artist.mbid = mbid
            genres: list[str] = []
            if mbid:
                genres = client.get_artist_genres(mbid)
            else:
                result.without_mbid += 1
            if not genres and genre_fallback is not None:
                genres = genre_fallback.lookup_genre(display_name)
            if genres:
                artist.genres = genres
                artist.genres_fetched_at = now
                result.updated += 1
            else:
                artist.genres = []
                artist.genres_fetched_at = now
                result.no_genres += 1
        except MusicBrainzError:
            fallback_genres: list[str] = []
            if genre_fallback is not None:
                try:
                    fallback_genres = genre_fallback.lookup_genre(display_name)
                except Exception:
                    fallback_genres = []
            if fallback_genres:
                artist.genres = fallback_genres
                artist.genres_fetched_at = now
                result.updated += 1
            else:
                result.failed += 1

        if index % 10 == 0:
            session.commit()
        if progress is not None:
            progress(index, len(artist_names), artist.name)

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
