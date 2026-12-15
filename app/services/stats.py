from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from statistics import median
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import Artist, Scrobble, StatsCache, TrackMeta
from app.services.ingest import artist_key, ensure_utc, normalize_text, track_key

SESSION_GAP_SECONDS = 30 * 60


@dataclass(slots=True, frozen=True)
class ScrobbleRecord:
    listened_at: datetime
    artist_name: str
    album_name: str | None
    track_name: str
    recording_mbid: str | None = None
    artist_mbid: str | None = None


@dataclass(slots=True)
class TopArtist:
    name: str
    plays: int
    share: float
    genre: str | None = None
    image_url: str | None = None


@dataclass(slots=True)
class TopAlbum:
    artist: str
    album: str
    plays: int
    share: float
    image_url: str | None = None


@dataclass(slots=True)
class TopTrack:
    artist: str
    track: str
    plays: int
    duration_ms: int
    total_ms: int
    estimated: bool
    album: str | None = None
    image_url: str | None = None


@dataclass(slots=True)
class GenreShare:
    name: str
    weight: float
    share: float


@dataclass(slots=True)
class ArtistOfMonth:
    month: int
    artist: str
    plays: int
    image_url: str | None = None


@dataclass(slots=True)
class ScrobbleSummary:
    artist: str
    track: str
    album: str | None
    played_at: datetime


@dataclass(slots=True)
class OnRepeat:
    artist: str
    track: str
    day: str
    plays: int


@dataclass(slots=True)
class YearStats:
    user_name: str
    year: int
    timezone: str
    generated_at: datetime
    has_data: bool
    available_years: list[int]
    total_scrobbles: int
    listening_time_ms: int
    estimated_scrobbles: int
    duration_coverage: float
    unique_artists: int
    unique_albums: int
    unique_tracks: int
    active_days: int
    top_artists: list[TopArtist]
    top_albums: list[TopAlbum]
    top_tracks: list[TopTrack]
    monthly_counts: list[int]
    weekday_hour: list[list[int]]
    busiest_weekday: int | None
    busiest_hour: int | None
    longest_streak: int
    longest_streak_start: str | None
    longest_streak_end: str | None
    session_count: int
    longest_session_minutes: int
    longest_session_start: datetime | None
    new_artists_count: int
    new_artists_top: list[TopArtist]
    genres: list[GenreShare]
    genre_coverage: float
    busiest_day: str | None
    busiest_day_count: int
    on_repeat: OnRepeat | None
    first_scrobble: ScrobbleSummary | None
    last_scrobble: ScrobbleSummary | None
    artist_of_month: list[ArtistOfMonth | None]
    top_artist: TopArtist | None
    top_album: TopAlbum | None
    top_track: TopTrack | None
    top_genre: str | None


def _most_common(counter: Counter[str]) -> str:
    return sorted(counter.items(), key=lambda item: (-item[1], item[0]))[0][0]


def _argmax_positive(values: list[int]) -> int | None:
    best_index = None
    best_value = 0
    for index, value in enumerate(values):
        if value > best_value:
            best_value = value
            best_index = index
    return best_index


def compute_year_stats(
    records: Sequence[ScrobbleRecord],
    *,
    user_name: str,
    year: int,
    tz: ZoneInfo,
    tz_name: str,
    durations: Mapping[str, int],
    artist_genres: Mapping[str, Sequence[str]],
    default_duration_ms: int,
    artist_medians: Mapping[str, int] | None = None,
    now: datetime | None = None,
) -> YearStats:
    generated_at = ensure_utc(now) if now is not None else datetime.now(UTC)

    all_items: list[tuple[ScrobbleRecord, datetime]] = [
        (record, ensure_utc(record.listened_at).astimezone(tz)) for record in records
    ]
    available_years = sorted({local_dt.year for _, local_dt in all_items}, reverse=True)
    year_items = [(record, local_dt) for record, local_dt in all_items if local_dt.year == year]
    year_items.sort(key=lambda pair: ensure_utc(pair[0].listened_at))

    total = len(year_items)
    weekday_hour = [[0] * 24 for _ in range(7)]
    monthly_counts = [0] * 12

    artist_names: dict[str, Counter[str]] = defaultdict(Counter)
    album_names: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
    track_names: dict[str, Counter[str]] = defaultdict(Counter)
    track_artists: dict[str, str] = {}

    track_albums: dict[str, str] = {}

    artist_counts: Counter[str] = Counter()
    album_counts: Counter[tuple[str, str]] = Counter()
    track_counts: Counter[str] = Counter()
    day_counts: Counter[date] = Counter()
    repeat_counts: Counter[tuple[date, str]] = Counter()
    month_artists: list[Counter[str]] = [Counter() for _ in range(12)]

    for record, local_dt in year_items:
        ak = artist_key(record.artist_name)
        tk = track_key(record.artist_name, record.track_name)
        artist_names[ak][record.artist_name.strip()] += 1
        track_names[tk][record.track_name.strip()] += 1
        track_artists[tk] = ak
        if record.album_name and record.album_name.strip():
            track_albums.setdefault(tk, record.album_name.strip())

        artist_counts[ak] += 1
        track_counts[tk] += 1
        if record.album_name and record.album_name.strip():
            album_key = (ak, normalize_text(record.album_name))
            album_names[album_key][record.album_name.strip()] += 1
            album_counts[album_key] += 1

        monthly_counts[local_dt.month - 1] += 1
        weekday_hour[local_dt.weekday()][local_dt.hour] += 1
        day_counts[local_dt.date()] += 1
        repeat_counts[(local_dt.date(), tk)] += 1
        month_artists[local_dt.month - 1][ak] += 1

    artist_display = {key: _most_common(counter) for key, counter in artist_names.items()}
    album_display = {key: _most_common(counter) for key, counter in album_names.items()}
    track_display = {key: _most_common(counter) for key, counter in track_names.items()}

    def genres_for(ak: str) -> list[str]:
        return [str(genre) for genre in (artist_genres.get(ak) or []) if genre]

    def estimated_duration_for_artist(ak: str) -> int:
        # Unresolved tracks fall back to the artist's median exact duration (if any),
        # then to the global default. Both are still reported as estimated.
        if artist_medians:
            artist_median = artist_medians.get(ak)
            if artist_median is not None and artist_median > 0:
                return int(artist_median)
        return default_duration_ms

    def duration_for(record: ScrobbleRecord) -> tuple[int, bool]:
        tk = track_key(record.artist_name, record.track_name)
        exact = durations.get(tk)
        if exact is not None and exact > 0:
            return int(exact), True
        return estimated_duration_for_artist(artist_key(record.artist_name)), False

    # Listening time
    listening_time_ms = 0
    estimated_scrobbles = 0
    for record, _ in year_items:
        duration_ms, exact = duration_for(record)
        listening_time_ms += duration_ms
        if not exact:
            estimated_scrobbles += 1
    duration_coverage = (total - estimated_scrobbles) / total if total else 0.0

    # Top artists
    top_artist_keys = sorted(
        artist_counts.items(),
        key=lambda item: (-item[1], artist_display[item[0]].casefold(), artist_display[item[0]]),
    )[:10]
    top_artists = [
        TopArtist(
            name=artist_display[key],
            plays=plays,
            share=plays / total if total else 0.0,
            genre=(genres_for(key)[0] if genres_for(key) else None),
        )
        for key, plays in top_artist_keys
    ]

    # Top albums
    top_album_keys = sorted(
        album_counts.items(),
        key=lambda item: (
            -item[1],
            artist_display[item[0][0]].casefold(),
            album_display[item[0]].casefold(),
        ),
    )[:10]
    top_albums = [
        TopAlbum(
            artist=artist_display[artist_key_],
            album=album_display[(artist_key_, album_key)],
            plays=plays,
            share=plays / total if total else 0.0,
        )
        for (artist_key_, album_key), plays in top_album_keys
    ]

    # Top tracks
    top_track_keys = sorted(
        track_counts.items(),
        key=lambda item: (
            -item[1],
            artist_display[track_artists[item[0]]].casefold(),
            track_display[item[0]].casefold(),
        ),
    )[:10]
    top_tracks: list[TopTrack] = []
    for tk, plays in top_track_keys:
        exact_duration = durations.get(tk)
        if exact_duration is not None and exact_duration > 0:
            duration_ms = int(exact_duration)
            estimated = False
        else:
            duration_ms = estimated_duration_for_artist(track_artists[tk])
            estimated = True
        top_tracks.append(
            TopTrack(
                artist=artist_display[track_artists[tk]],
                track=track_display[tk],
                plays=plays,
                duration_ms=duration_ms,
                total_ms=duration_ms * plays,
                estimated=estimated,
                album=track_albums.get(tk),
            )
        )

    # Heatmap peaks
    weekday_totals = [sum(row) for row in weekday_hour]
    hour_totals = [sum(weekday_hour[day][hour] for day in range(7)) for hour in range(24)]
    busiest_weekday = _argmax_positive(weekday_totals)
    busiest_hour = _argmax_positive(hour_totals)

    # Streaks within the selected year
    unique_dates = sorted({local_dt.date() for _, local_dt in year_items})
    active_days = len(unique_dates)
    longest_streak = 0
    longest_streak_start: str | None = None
    longest_streak_end: str | None = None
    if unique_dates:
        run_start = previous = unique_dates[0]
        run_length = 1
        best_length = 1
        best_start = best_end = unique_dates[0]
        for current in unique_dates[1:]:
            if (current - previous).days == 1:
                run_length += 1
            else:
                run_start = current
                run_length = 1
            if run_length > best_length:
                best_length = run_length
                best_start = run_start
                best_end = current
            previous = current
        longest_streak = best_length
        longest_streak_start = best_start.isoformat()
        longest_streak_end = best_end.isoformat()

    # Sessions: gap > 30 minutes starts a new one
    session_count = 0
    longest_session_minutes = 0
    longest_session_start: datetime | None = None
    if year_items:
        session_count = 1
        first_record, _ = year_items[0]
        session_start = ensure_utc(first_record.listened_at)
        previous_record = first_record
        best_span = -1.0

        def close_session(last_record: ScrobbleRecord) -> None:
            nonlocal best_span, longest_session_minutes, longest_session_start
            last_duration, _ = duration_for(last_record)
            end_time = ensure_utc(last_record.listened_at) + timedelta(milliseconds=last_duration)
            span = max((end_time - session_start).total_seconds(), 0.0)
            if span > best_span:
                best_span = span
                longest_session_minutes = int(span // 60)
                longest_session_start = session_start.astimezone(tz)

        for record, _ in year_items[1:]:
            current_time = ensure_utc(record.listened_at)
            previous_time = ensure_utc(previous_record.listened_at)
            if (current_time - previous_time).total_seconds() > SESSION_GAP_SECONDS:
                close_session(previous_record)
                session_start = current_time
                session_count += 1
            previous_record = record
        close_session(previous_record)

    # New artists discovered in the selected year (needs full history).
    # Keep the earliest listen per artist in a single pass instead of sorting the full history.
    first_seen: dict[str, tuple[datetime, int]] = {}
    for record, local_dt in all_items:
        ak = artist_key(record.artist_name)
        timestamp = ensure_utc(record.listened_at)
        current = first_seen.get(ak)
        if current is None or timestamp < current[0]:
            first_seen[ak] = (timestamp, local_dt.year)
    first_year_by_artist = {ak: first_year for ak, (_, first_year) in first_seen.items()}
    new_artist_keys = [key for key in artist_counts if first_year_by_artist.get(key) == year]
    new_artist_keys.sort(
        key=lambda key: (-artist_counts[key], artist_display[key].casefold(), artist_display[key])
    )
    new_artists_top = [
        TopArtist(
            name=artist_display[key],
            plays=artist_counts[key],
            share=artist_counts[key] / total if total else 0.0,
            genre=(genres_for(key)[0] if genres_for(key) else None),
        )
        for key in new_artist_keys[:5]
    ]

    # Genres: each play is distributed equally across the artist's genres
    genre_weights: dict[str, float] = defaultdict(float)
    covered = 0
    for record, _ in year_items:
        ak = artist_key(record.artist_name)
        genres = sorted({genre.casefold() for genre in genres_for(ak)})
        if not genres:
            continue
        covered += 1
        weight = 1.0 / len(genres)
        for genre in genres:
            genre_weights[genre] += weight
    total_weight = sum(genre_weights.values())
    genre_rows = sorted(genre_weights.items(), key=lambda item: (-item[1], item[0]))[:8]
    genres = [
        GenreShare(
            name=name,
            weight=round(weight, 2),
            share=(weight / total_weight) if total_weight else 0.0,
        )
        for name, weight in genre_rows
    ]
    genre_coverage = (covered / total) if total else 0.0

    # Superlatives
    busiest_day: str | None = None
    busiest_day_count = 0
    if day_counts:
        day, count = min(day_counts.items(), key=lambda item: (-item[1], item[0]))
        busiest_day = day.isoformat()
        busiest_day_count = count

    on_repeat: OnRepeat | None = None
    if repeat_counts:
        (day, tk), plays = min(
            repeat_counts.items(), key=lambda item: (-item[1], item[0][0], item[0][1])
        )
        ak = track_artists.get(tk, "")
        on_repeat = OnRepeat(
            artist=artist_display.get(ak, ""),
            track=track_display.get(tk, ""),
            day=day.isoformat(),
            plays=plays,
        )

    def summary(record: ScrobbleRecord, local_dt: datetime) -> ScrobbleSummary:
        return ScrobbleSummary(
            artist=record.artist_name.strip(),
            track=record.track_name.strip(),
            album=record.album_name.strip() if record.album_name else None,
            played_at=local_dt,
        )

    first_scrobble = summary(*year_items[0]) if year_items else None
    last_scrobble = summary(*year_items[-1]) if year_items else None

    artist_of_month: list[ArtistOfMonth | None] = []
    for month_index, month_counter in enumerate(month_artists, start=1):
        if not month_counter:
            artist_of_month.append(None)
            continue
        ak, plays = min(
            month_counter.items(),
            key=lambda item: (-item[1], artist_display[item[0]].casefold()),
        )
        artist_of_month.append(
            ArtistOfMonth(month=month_index, artist=artist_display[ak], plays=plays)
        )

    return YearStats(
        user_name=user_name,
        year=year,
        timezone=tz_name,
        generated_at=generated_at,
        has_data=total > 0,
        available_years=available_years,
        total_scrobbles=total,
        listening_time_ms=listening_time_ms,
        estimated_scrobbles=estimated_scrobbles,
        duration_coverage=duration_coverage,
        unique_artists=len(artist_counts),
        unique_albums=len(album_counts),
        unique_tracks=len(track_counts),
        active_days=active_days,
        top_artists=top_artists,
        top_albums=top_albums,
        top_tracks=top_tracks,
        monthly_counts=monthly_counts,
        weekday_hour=weekday_hour,
        busiest_weekday=busiest_weekday,
        busiest_hour=busiest_hour,
        longest_streak=longest_streak,
        longest_streak_start=longest_streak_start,
        longest_streak_end=longest_streak_end,
        session_count=session_count,
        longest_session_minutes=longest_session_minutes,
        longest_session_start=longest_session_start,
        new_artists_count=len(new_artist_keys),
        new_artists_top=new_artists_top,
        genres=genres,
        genre_coverage=genre_coverage,
        busiest_day=busiest_day,
        busiest_day_count=busiest_day_count,
        on_repeat=on_repeat,
        first_scrobble=first_scrobble,
        last_scrobble=last_scrobble,
        artist_of_month=artist_of_month,
        top_artist=top_artists[0] if top_artists else None,
        top_album=top_albums[0] if top_albums else None,
        top_track=top_tracks[0] if top_tracks else None,
        top_genre=genres[0].name if genres else None,
    )


def load_scrobble_records(session: Session, user_name: str) -> list[ScrobbleRecord]:
    # Select only the columns we need instead of hydrating tens of thousands of ORM objects.
    rows = session.execute(
        select(
            Scrobble.listened_at,
            Scrobble.artist_name,
            Scrobble.album_name,
            Scrobble.track_name,
            Scrobble.recording_mbid,
            Scrobble.artist_mbid,
        ).where(Scrobble.user_name == user_name)
    ).all()
    return [
        ScrobbleRecord(
            listened_at=ensure_utc(listened_at),
            artist_name=artist_name,
            album_name=album_name,
            track_name=track_name,
            recording_mbid=recording_mbid,
            artist_mbid=artist_mbid,
        )
        for listened_at, artist_name, album_name, track_name, recording_mbid, artist_mbid in rows
    ]


def load_durations(session: Session) -> dict[str, int]:
    rows = session.execute(
        select(TrackMeta.track_key, TrackMeta.duration_ms).where(TrackMeta.duration_ms.is_not(None))
    ).all()
    return {key: int(duration) for key, duration in rows if duration and duration > 0}


def load_artist_median_durations(session: Session) -> dict[str, int]:
    """Median exact track duration per artist, used as the estimated fallback."""
    rows = session.execute(
        select(TrackMeta.artist_name, TrackMeta.duration_ms).where(
            TrackMeta.duration_ms.is_not(None)
        )
    ).all()
    by_artist: dict[str, list[int]] = defaultdict(list)
    for artist_name, duration in rows:
        if duration and duration > 0:
            by_artist[artist_key(artist_name)].append(int(duration))
    return {key: int(round(median(values))) for key, values in by_artist.items() if values}


def load_artist_genres(session: Session) -> dict[str, list[str]]:
    rows = session.execute(select(Artist.artist_key, Artist.genres)).all()
    return {key: [str(genre) for genre in (genres or [])] for key, genres in rows}


def get_year_stats(
    session: Session,
    user_name: str,
    year: int,
    settings: Settings,
    *,
    now: datetime | None = None,
) -> YearStats:
    return compute_year_stats(
        load_scrobble_records(session, user_name),
        user_name=user_name,
        year=year,
        tz=settings.timezone,
        tz_name=settings.rewind_timezone,
        durations=load_durations(session),
        artist_genres=load_artist_genres(session),
        artist_medians=load_artist_median_durations(session),
        default_duration_ms=settings.default_track_duration_ms,
        now=now,
    )


def get_dashboard_stats(
    session: Session,
    user_name: str,
    requested_year: int | None,
    settings: Settings,
    *,
    now: datetime | None = None,
) -> YearStats:
    records = load_scrobble_records(session, user_name)
    tz = settings.timezone
    available = sorted(
        {ensure_utc(record.listened_at).astimezone(tz).year for record in records}, reverse=True
    )
    current_year = (ensure_utc(now) if now is not None else datetime.now(UTC)).astimezone(tz).year
    if requested_year is not None:
        year = requested_year
    elif current_year in available:
        year = current_year
    elif available:
        year = available[0]
    else:
        year = current_year
    return compute_year_stats(
        records,
        user_name=user_name,
        year=year,
        tz=tz,
        tz_name=settings.rewind_timezone,
        durations=load_durations(session),
        artist_genres=load_artist_genres(session),
        artist_medians=load_artist_median_durations(session),
        default_duration_ms=settings.default_track_duration_ms,
        now=now,
    )


def to_jsonable(value: Any) -> Any:
    if isinstance(value, datetime):
        return ensure_utc(value).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: to_jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_jsonable(item) for item in value]
    return value


def stats_to_dict(stats: YearStats) -> dict[str, Any]:
    return to_jsonable(asdict(stats))


def stats_from_dict(data: Mapping[str, Any]) -> YearStats:
    """Rebuild a ``YearStats`` object from the JSON payload stored in ``stats_cache``."""
    payload = dict(data)
    payload["generated_at"] = datetime.fromisoformat(str(payload["generated_at"]))
    if payload.get("longest_session_start"):
        payload["longest_session_start"] = datetime.fromisoformat(
            str(payload["longest_session_start"])
        )
    payload["top_artists"] = [TopArtist(**item) for item in payload.get("top_artists", [])]
    payload["top_albums"] = [TopAlbum(**item) for item in payload.get("top_albums", [])]
    payload["top_tracks"] = [TopTrack(**item) for item in payload.get("top_tracks", [])]
    payload["new_artists_top"] = [TopArtist(**item) for item in payload.get("new_artists_top", [])]
    payload["genres"] = [GenreShare(**item) for item in payload.get("genres", [])]
    payload["artist_of_month"] = [
        ArtistOfMonth(**item) if item else None for item in payload.get("artist_of_month", [])
    ]
    payload["on_repeat"] = OnRepeat(**payload["on_repeat"]) if payload.get("on_repeat") else None
    for key, cls in (("top_artist", TopArtist), ("top_album", TopAlbum), ("top_track", TopTrack)):
        if payload.get(key):
            payload[key] = cls(**payload[key])
    for key in ("first_scrobble", "last_scrobble"):
        if payload.get(key):
            item = dict(payload[key])
            item["played_at"] = datetime.fromisoformat(str(item["played_at"]))
            payload[key] = ScrobbleSummary(**item)
    return YearStats(**payload)


def _upsert_stats_cache(session: Session, stats: YearStats) -> None:
    row = session.get(StatsCache, (stats.user_name, stats.year))
    if row is None:
        row = StatsCache(user_name=stats.user_name, year=stats.year)
        session.add(row)
    row.payload = stats_to_dict(stats)
    row.computed_at = stats.generated_at


def refresh_stats_cache(
    session: Session, user_name: str, settings: Settings, *, now: datetime | None = None
) -> list[int]:
    """Recompute and persist stats for every year with data (called by `rewind refresh`)."""
    now = now or datetime.now(UTC)
    records = load_scrobble_records(session, user_name)
    tz = settings.timezone
    available = sorted(
        {ensure_utc(record.listened_at).astimezone(tz).year for record in records}, reverse=True
    )
    durations = load_durations(session)
    artist_genres = load_artist_genres(session)
    artist_medians = load_artist_median_durations(session)
    for year in available:
        stats = compute_year_stats(
            records,
            user_name=user_name,
            year=year,
            tz=tz,
            tz_name=settings.rewind_timezone,
            durations=durations,
            artist_genres=artist_genres,
            artist_medians=artist_medians,
            default_duration_ms=settings.default_track_duration_ms,
            now=now,
        )
        _upsert_stats_cache(session, stats)
    session.commit()
    return available


def get_cached_stats(
    session: Session, user_name: str, requested_year: int | None, settings: Settings
) -> YearStats:
    """Read precomputed stats from ``stats_cache``; compute and store them on a miss."""
    cached_years = list(
        session.scalars(select(StatsCache.year).where(StatsCache.user_name == user_name)).all()
    )
    current_year = datetime.now(UTC).astimezone(settings.timezone).year
    if requested_year is not None:
        year = requested_year
    elif current_year in cached_years:
        year = current_year
    elif cached_years:
        year = max(cached_years)
    else:
        stats = get_dashboard_stats(session, user_name, None, settings)
        _upsert_stats_cache(session, stats)
        session.commit()
        return stats

    row = session.get(StatsCache, (user_name, year))
    if row is not None:
        return stats_from_dict(row.payload)
    stats = get_year_stats(session, user_name, year, settings)
    _upsert_stats_cache(session, stats)
    session.commit()
    return stats
