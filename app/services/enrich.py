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
_DURATION_COMMIT_EVERY = 25


def match_key(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return "".join(ch for ch in normalized if ch.isalnum())


def _positive_int(value: Any) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _seconds_to_ms(value: Any) -> int | None:
    seconds = _positive_int(value)
    return seconds * 1000 if seconds is not None else None


def _query_term(value: str) -> str:
    return " ".join(value.replace('"', " ").split())


def _title_keys(value: str) -> set[str]:
    return {key for variant in name_variants(value) if (key := match_key(variant))}


def _title_queries(value: str) -> list[str]:
    """Search-friendly title variants: bracketed suffix removed first, then the full title."""
    base = " ".join(value.split())
    stripped = " ".join(_BRACKETS_RE.sub(" ", base).split())
    queries: list[str] = []
    for candidate in (stripped, base):
        if candidate and candidate not in queries:
            queries.append(candidate)
    return queries or [base]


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


class DurationProviderError(RuntimeError):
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
        target_keys = {match_key(variant) for variant in variants} - {""}
        for variant in variants:
            data = self._request_json("/artist", {"query": variant, "limit": 5})
            if not isinstance(data, dict):
                continue
            for artist in data.get("artists") or []:
                candidate_keys = {
                    match_key(str(artist.get("name") or "")),
                    match_key(str(artist.get("sort-name") or "")),
                } - {""}
                if candidate_keys & target_keys:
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

    def search_recording_length(
        self, artist_mbid: str, track_name: str, *, album_name: str | None = None
    ) -> int | None:
        """Find a recording by artist MBID + title, preferring a matching release."""
        title_keys = _title_keys(track_name)
        album_keys = (
            {match_key(variant) for variant in name_variants(album_name)} - {""}
            if album_name
            else set()
        )
        for query_title in _title_queries(track_name):
            query = f'arid:{artist_mbid} AND recording:"{_query_term(query_title)}"'
            data = self._request_json("/recording", {"query": query, "limit": 10})
            if not isinstance(data, dict):
                continue
            fallback: int | None = None
            for recording in data.get("recordings") or []:
                if not isinstance(recording, dict):
                    continue
                if match_key(str(recording.get("title") or "")) not in title_keys:
                    continue
                length_ms = _positive_int(recording.get("length"))
                if length_ms is None:
                    continue
                releases = recording.get("releases") or []
                if album_keys and any(
                    isinstance(release, dict)
                    and match_key(str(release.get("title") or "")) in album_keys
                    for release in releases
                ):
                    return length_ms
                if fallback is None:
                    fallback = length_ms
            if fallback is not None:
                return fallback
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


class _JsonHttpClient:
    """Small JSON GET client with optional politeness pause and retries on transient errors."""

    def __init__(
        self,
        base_url: str,
        user_agent: str,
        *,
        name: str,
        timeout: float = 30.0,
        sleep_seconds: float = 0.0,
        sleep: Callable[[float], None] = time.sleep,
        max_retries: int = 3,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._name = name
        self._sleep_seconds = sleep_seconds
        self._sleep = sleep
        self._max_retries = max_retries
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers={"User-Agent": user_agent, "Accept": "application/json"},
            timeout=timeout,
            transport=transport,
        )

    def __enter__(self) -> _JsonHttpClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def _get_json(self, path: str, params: dict[str, Any] | None = None) -> Any:
        last_error: Exception | None = None
        for attempt in range(self._max_retries):
            try:
                try:
                    response = self._client.get(path, params=params)
                finally:
                    if self._sleep_seconds > 0:
                        self._sleep(self._sleep_seconds)
            except httpx.HTTPError as exc:
                last_error = exc
                if attempt + 1 < self._max_retries:
                    self._sleep(float(2**attempt))
                    continue
                break

            if response.status_code == 429 or response.status_code >= 500:
                last_error = DurationProviderError(
                    f"{self._name} HTTP {response.status_code} for {path}"
                )
                if attempt + 1 < self._max_retries:
                    delay = float(2**attempt)
                    retry_after = response.headers.get("Retry-After")
                    if retry_after:
                        try:
                            delay = max(delay, float(retry_after))
                        except ValueError:
                            pass
                    self._sleep(delay)
                    continue
            if response.status_code >= 400:
                raise DurationProviderError(
                    f"{self._name} HTTP {response.status_code} for {path}: {response.text[:200]}"
                )

            try:
                data = response.json()
            except ValueError as exc:
                raise DurationProviderError(
                    f"{self._name} returned invalid JSON for {path}"
                ) from exc
            if isinstance(data, dict) and data.get("error"):
                error = data["error"]
                message = error.get("message") if isinstance(error, dict) else str(error)
                raise DurationProviderError(f"{self._name} API error: {message}")
            return data

        raise DurationProviderError(f"{self._name} request failed: {last_error}")


class DeezerDurationClient(_JsonHttpClient):
    """Deezer duration lookups: album tracklists first, then strict track search."""

    def __init__(
        self,
        base_url: str = "https://api.deezer.com",
        user_agent: str = "Rewind/0.1",
        *,
        timeout: float = 30.0,
        sleep_seconds: float = 0.25,
        sleep: Callable[[float], None] = time.sleep,
        max_retries: int = 3,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        super().__init__(
            base_url,
            user_agent,
            name="Deezer",
            timeout=timeout,
            sleep_seconds=sleep_seconds,
            sleep=sleep,
            max_retries=max_retries,
            transport=transport,
        )
        self._album_cache: dict[tuple[str, str], dict[str, int]] = {}

    @staticmethod
    def _match_album_id(data: Any, artist_keys: set[str], album_keys: set[str]) -> Any:
        if not isinstance(data, dict):
            return None
        for item in data.get("data") or []:
            if not isinstance(item, dict):
                continue
            title_key = match_key(str(item.get("title") or ""))
            artist_key_value = match_key(str((item.get("artist") or {}).get("name") or ""))
            if title_key in album_keys and artist_key_value in artist_keys:
                return item.get("id")
        return None

    def album_durations(self, artist_name: str, album_name: str) -> dict[str, int]:
        """Return ``{match_key(track title): duration_ms}`` for one album, cached per instance."""
        cache_key = (match_key(artist_name), match_key(album_name))
        cached = self._album_cache.get(cache_key)
        if cached is not None:
            return cached

        artist_keys = {match_key(variant) for variant in name_variants(artist_name)}
        album_keys = {match_key(variant) for variant in name_variants(album_name)}
        album_id: Any = None
        for query in (
            f'artist:"{_query_term(artist_name)}" album:"{_query_term(album_name)}"',
            f"{_query_term(artist_name)} {_query_term(album_name)}",
        ):
            data = self._get_json("/search/album", {"q": query, "limit": 10})
            album_id = self._match_album_id(data, artist_keys, album_keys)
            if album_id is not None:
                break

        durations: dict[str, int] = {}
        if album_id is not None:
            data = self._get_json(f"/album/{album_id}/tracks", {"limit": 100})
            items = data.get("data") if isinstance(data, dict) else None
            for item in items or []:
                if not isinstance(item, dict):
                    continue
                track_artist = str((item.get("artist") or {}).get("name") or "")
                if track_artist and match_key(track_artist) not in artist_keys:
                    continue
                title_key = match_key(str(item.get("title") or ""))
                duration_ms = _seconds_to_ms(item.get("duration"))
                if title_key and duration_ms is not None:
                    durations.setdefault(title_key, duration_ms)

        self._album_cache[cache_key] = durations
        return durations

    def search_track_duration(self, artist_name: str, track_name: str) -> int | None:
        artist_keys = {match_key(variant) for variant in name_variants(artist_name)}
        target_titles = _title_keys(track_name)
        for query_title in _title_queries(track_name):
            query = f'artist:"{_query_term(artist_name)}" track:"{_query_term(query_title)}"'
            data = self._get_json("/search/track", {"q": query, "limit": 10})
            if not isinstance(data, dict):
                continue
            for item in data.get("data") or []:
                if not isinstance(item, dict):
                    continue
                candidate_artist = match_key(str((item.get("artist") or {}).get("name") or ""))
                candidate_title = match_key(str(item.get("title") or ""))
                if candidate_artist in artist_keys and candidate_title in target_titles:
                    duration_ms = _seconds_to_ms(item.get("duration"))
                    if duration_ms is not None:
                        return duration_ms
        return None


class ITunesDurationClient(_JsonHttpClient):
    """iTunes Search API duration lookups with strict artist/title matching."""

    def __init__(
        self,
        base_url: str = "https://itunes.apple.com",
        user_agent: str = "Rewind/0.1",
        *,
        timeout: float = 30.0,
        sleep_seconds: float = 2.0,
        sleep: Callable[[float], None] = time.sleep,
        max_retries: int = 3,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        super().__init__(
            base_url,
            user_agent,
            name="iTunes",
            timeout=timeout,
            sleep_seconds=sleep_seconds,
            sleep=sleep,
            max_retries=max_retries,
            transport=transport,
        )

    def lookup_duration(
        self, artist_name: str, track_name: str, *, album_name: str | None = None
    ) -> int | None:
        artist_keys = {match_key(variant) for variant in name_variants(artist_name)}
        target_titles = _title_keys(track_name)
        album_keys = (
            {match_key(variant) for variant in name_variants(album_name)} if album_name else set()
        )
        for query_title in _title_queries(track_name):
            data = self._get_json(
                "/search",
                {"term": f"{artist_name} {query_title}", "entity": "song", "limit": 25},
            )
            results = data.get("results") if isinstance(data, dict) else None
            fallback: int | None = None
            for item in results or []:
                if not isinstance(item, dict):
                    continue
                candidate_artist = match_key(str(item.get("artistName") or ""))
                candidate_title = match_key(str(item.get("trackName") or ""))
                if candidate_artist not in artist_keys or candidate_title not in target_titles:
                    continue
                duration_ms = _positive_int(item.get("trackTimeMillis"))
                if duration_ms is None:
                    continue
                if album_keys and match_key(str(item.get("collectionName") or "")) in album_keys:
                    return duration_ms
                if fallback is None:
                    fallback = duration_ms
            if fallback is not None:
                return fallback
        return None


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
    from_musicbrainz: int = 0
    from_deezer: int = 0
    from_itunes: int = 0
    unresolved: int = 0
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
    client: MusicBrainzClient | None,
    *,
    deezer: DeezerDurationClient | None = None,
    itunes: ITunesDurationClient | None = None,
    limit: int | None = 300,
    musicbrainz_limit: int = 300,
    force: bool = False,
    retry_unresolved: bool = False,
    mb_search: bool = True,
    now: datetime | None = None,
    progress: Callable[[int, int, str], None] | None = None,
) -> DurationEnrichResult:
    """Resolve exact track durations, resumably.

    Order per track: Play metadata already supplied a duration -> MusicBrainz (top
    ``musicbrainz_limit`` plays, or every track with ``retry_unresolved``; 1 req/s)
    -> Deezer (album tracklist, then track search) -> iTunes Search. Tracks checked
    without a match are marked with ``duration_checked_at`` and skipped next time;
    transient provider failures stay retryable. ``limit=None`` backfills every
    unresolved track; ``retry_unresolved`` revisits previously checked unresolved
    tracks and enables MusicBrainz artist/recording search when no MBID is stored.
    """
    now = now or datetime.now(UTC)
    result = DurationEnrichResult()
    rows = session.execute(
        select(
            Scrobble.artist_name,
            Scrobble.track_name,
            func.count().label("plays"),
            func.max(Scrobble.album_name).label("album_name"),
            func.max(Scrobble.recording_mbid).label("recording_mbid"),
        )
        .where(Scrobble.user_name == user_name)
        .group_by(Scrobble.artist_name, Scrobble.track_name)
        .order_by(func.count().desc(), Scrobble.artist_name, Scrobble.track_name)
    ).all()

    tracks = {track.track_key: track for track in session.scalars(select(TrackMeta)).all()}
    work: list[tuple[int, TrackMeta, str, str, str | None, str | None]] = []
    for rank, (artist_name, track_name, _plays, album_name, recording_mbid) in enumerate(
        rows, start=1
    ):
        key = track_key(artist_name, track_name)
        track = tracks.get(key)
        if (
            track is not None
            and not force
            and (
                _positive_int(track.duration_ms) is not None
                or (track.duration_checked_at is not None and not retry_unresolved)
            )
        ):
            result.skipped_cached += 1
            continue
        if limit is not None and len(work) >= limit:
            break
        if track is None:
            track = TrackMeta(
                track_key=key,
                artist_name=artist_name.strip(),
                track_name=track_name.strip(),
            )
            session.add(track)
            tracks[key] = track
        work.append((rank, track, artist_name, track_name, album_name, recording_mbid))

    result.candidates = len(work)
    total_work = len(work)
    artist_mbid_cache: dict[str, str | None] = {}

    for index, (rank, track, artist_name, track_name, album_name, recording_mbid) in enumerate(
        work, start=1
    ):
        result.considered += 1
        original_exact = _positive_int(track.duration_ms) is not None
        found: int | None = None
        found_source: str | None = None
        had_error = False

        # 1. MusicBrainz: high-quality metadata, rate-limited to 1 req/s. Normally only
        # the most played tracks go through it; retry_unresolved covers every unresolved
        # track and uses artist + recording search for tracks without a recording MBID.
        if client is not None and (rank <= musicbrainz_limit or retry_unresolved):
            if not track.recording_mbid and recording_mbid:
                track.recording_mbid = recording_mbid
            if track.recording_mbid:
                if force or track.mb_fetched_at is None:
                    try:
                        length = client.get_recording_length(track.recording_mbid)
                    except (MusicBrainzError, DurationProviderError):
                        had_error = True
                    else:
                        track.mb_fetched_at = now
                        length_ms = _positive_int(length)
                        if length_ms is not None:
                            found = length_ms
                            found_source = "musicbrainz"
                        else:
                            result.no_length += 1
            elif retry_unresolved and mb_search:
                if force or track.mb_fetched_at is None:
                    cache_key = artist_key(artist_name)
                    try:
                        if cache_key in artist_mbid_cache:
                            artist_mbid = artist_mbid_cache[cache_key]
                        else:
                            artist_mbid = client.search_artist(artist_name)
                            artist_mbid_cache[cache_key] = artist_mbid
                        length_ms = None
                        if artist_mbid:
                            length_ms = _positive_int(
                                client.search_recording_length(
                                    artist_mbid, track_name, album_name=album_name
                                )
                            )
                    except (MusicBrainzError, DurationProviderError):
                        had_error = True
                    else:
                        track.mb_fetched_at = now
                        if length_ms is not None:
                            found = length_ms
                            found_source = "musicbrainz"
                        elif artist_mbid:
                            result.no_length += 1
                        else:
                            result.without_mbid += 1
            else:
                if force or track.mb_fetched_at is None:
                    track.mb_fetched_at = now
                result.without_mbid += 1

        # 2. Deezer: album tracklist first (one lookup covers every track of the album),
        # then track search with bracket-stripped title variants.
        if found is None and deezer is not None:
            try:
                deezer_ms: int | None = None
                if album_name:
                    album_map = deezer.album_durations(artist_name, album_name)
                    for title_key in _title_keys(track_name):
                        deezer_ms = album_map.get(title_key)
                        if deezer_ms is not None:
                            break
                if deezer_ms is None:
                    deezer_ms = deezer.search_track_duration(artist_name, track_name)
            except DurationProviderError:
                had_error = True
            else:
                if deezer_ms is not None and deezer_ms > 0:
                    found = int(deezer_ms)
                    found_source = "deezer"

        # 3. iTunes Search API: strict matching on trackName / artistName / trackTimeMillis.
        if found is None and itunes is not None:
            try:
                itunes_ms = itunes.lookup_duration(artist_name, track_name, album_name=album_name)
            except DurationProviderError:
                had_error = True
            else:
                if itunes_ms is not None and itunes_ms > 0:
                    found = int(itunes_ms)
                    found_source = "itunes"

        if found is not None:
            track.duration_ms = found
            track.duration_source = found_source
            track.duration_checked_at = now
            result.updated += 1
            if found_source == "musicbrainz":
                result.from_musicbrainz += 1
            elif found_source == "deezer":
                result.from_deezer += 1
            elif found_source == "itunes":
                result.from_itunes += 1
        elif had_error:
            if not original_exact:
                result.failed += 1
        else:
            track.duration_checked_at = now
            if not original_exact:
                track.duration_ms = None
                track.duration_source = None
                result.unresolved += 1

        if index % _DURATION_COMMIT_EVERY == 0:
            session.commit()
        if progress is not None:
            progress(index, total_work, track_name)

    session.commit()
    return result
