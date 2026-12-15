from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from app.config import Settings
from app.models import Artist, Scrobble, StatsCache, TrackMeta
from app.services.ingest import artist_key, track_key
from app.services.stats import (
    ScrobbleRecord,
    compute_year_stats,
    get_cached_stats,
    get_year_stats,
    load_artist_median_durations,
    refresh_stats_cache,
    stats_from_dict,
    stats_to_dict,
)

UTC_ZONE = ZoneInfo("UTC")


def rec(
    when: str,
    artist: str,
    track: str,
    album: str | None = None,
) -> ScrobbleRecord:
    return ScrobbleRecord(
        listened_at=datetime.fromisoformat(when).astimezone(UTC),
        artist_name=artist,
        album_name=album,
        track_name=track,
    )


@pytest.fixture
def scenario() -> list[ScrobbleRecord]:
    return [
        rec("2025-12-31T23:30:00+00:00", "Artist A", "Track 1", "Album X"),
        rec("2026-01-01T10:00:00+00:00", "Artist A", "Track 1", "Album X"),
        rec("2026-01-01T10:04:00+00:00", "Artist A", "Track 2", "Album X"),
        rec("2026-01-02T23:50:00+00:00", "Artist B", "Track 3", "Album Y"),
        rec("2026-01-02T23:55:00+00:00", "Artist B", "Track 3", "Album Y"),
        rec("2026-01-04T12:00:00+00:00", "Artist A", "Track 1", "Album X"),
        rec("2026-01-05T12:00:00+00:00", "Artist C", "Track 4"),
    ]


@pytest.fixture
def durations() -> dict[str, int]:
    return {
        track_key("Artist A", "Track 1"): 180_000,
        track_key("Artist A", "Track 2"): 240_000,
        track_key("Artist C", "Track 4"): 200_000,
    }


@pytest.fixture
def genres() -> dict[str, list[str]]:
    return {
        artist_key("Artist A"): ["rock", "indie"],
        artist_key("Artist B"): ["rock"],
    }


def build_stats(records, durations, genres, **overrides):
    kwargs = {
        "user_name": "test",
        "year": 2026,
        "tz": UTC_ZONE,
        "tz_name": "UTC",
        "durations": durations,
        "artist_genres": genres,
        "default_duration_ms": 210_000,
        "now": datetime(2026, 12, 31, tzinfo=UTC),
    }
    kwargs.update(overrides)
    return compute_year_stats(records, **kwargs)


def test_totals_and_listening_time(scenario, durations, genres) -> None:
    stats = build_stats(scenario, durations, genres)

    assert stats.has_data is True
    assert stats.total_scrobbles == 6
    assert stats.estimated_scrobbles == 2
    assert stats.duration_coverage == pytest.approx(4 / 6)
    assert stats.listening_time_ms == 1_220_000
    assert stats.unique_artists == 3
    assert stats.unique_albums == 2
    assert stats.unique_tracks == 4
    assert stats.active_days == 4
    assert stats.available_years == [2026, 2025]


def test_top_lists(scenario, durations, genres) -> None:
    stats = build_stats(scenario, durations, genres)

    assert [artist.name for artist in stats.top_artists] == ["Artist A", "Artist B", "Artist C"]
    assert stats.top_artist is not None
    assert stats.top_artist.plays == 3
    assert stats.top_artist.share == pytest.approx(0.5)
    assert stats.top_artist.genre == "rock"

    assert [(album.album, album.plays) for album in stats.top_albums] == [
        ("Album X", 3),
        ("Album Y", 2),
    ]

    track_names = [(track.track, track.plays) for track in stats.top_tracks]
    assert track_names[:2] == [("Track 1", 2), ("Track 3", 2)]
    assert stats.top_track is not None
    assert stats.top_track.track == "Track 1"
    assert stats.top_track.estimated is False
    estimated_track = next(track for track in stats.top_tracks if track.track == "Track 3")
    assert estimated_track.estimated is True
    assert estimated_track.duration_ms == 210_000
    assert estimated_track.total_ms == 420_000


def test_artist_median_fallback_keeps_tracks_estimated(scenario, durations, genres) -> None:
    stats = build_stats(
        scenario, durations, genres, artist_medians={artist_key("Artist B"): 333_000}
    )

    assert stats.estimated_scrobbles == 2
    assert stats.duration_coverage == pytest.approx(4 / 6)
    assert stats.listening_time_ms == 1_220_000 + 2 * (333_000 - 210_000)
    estimated_track = next(track for track in stats.top_tracks if track.track == "Track 3")
    assert estimated_track.estimated is True
    assert estimated_track.duration_ms == 333_000
    assert estimated_track.total_ms == 666_000


def test_heatmap_and_peaks(scenario, durations, genres) -> None:
    stats = build_stats(scenario, durations, genres)

    # 2026-01-01 was a Thursday, 2026-01-02 a Friday, 2026-01-04 a Sunday, 2026-01-05 a Monday.
    assert stats.weekday_hour[3][10] == 2
    assert stats.weekday_hour[4][23] == 2
    assert stats.weekday_hour[6][12] == 1
    assert stats.weekday_hour[0][12] == 1
    assert stats.monthly_counts[0] == 6
    assert sum(stats.monthly_counts) == 6
    assert stats.busiest_weekday == 3
    assert stats.busiest_hour == 10


def test_streaks_sessions_and_moments(scenario, durations, genres) -> None:
    stats = build_stats(scenario, durations, genres)

    assert stats.longest_streak == 2
    assert stats.longest_streak_start == "2026-01-01"
    assert stats.longest_streak_end == "2026-01-02"
    assert stats.session_count == 4
    assert stats.longest_session_minutes == 8
    assert stats.longest_session_start is not None
    assert stats.longest_session_start.isoformat() == "2026-01-02T23:50:00+00:00"
    assert stats.busiest_day == "2026-01-01"
    assert stats.busiest_day_count == 2
    assert stats.on_repeat is not None
    assert (stats.on_repeat.artist, stats.on_repeat.track, stats.on_repeat.plays) == (
        "Artist B",
        "Track 3",
        2,
    )
    assert stats.first_scrobble is not None and stats.first_scrobble.track == "Track 1"
    assert stats.last_scrobble is not None and stats.last_scrobble.track == "Track 4"
    assert stats.artist_of_month[0] is not None
    assert stats.artist_of_month[0].artist == "Artist A"
    assert stats.artist_of_month[0].plays == 3
    assert all(item is None for item in stats.artist_of_month[1:])


def test_discovery_and_genres(scenario, durations, genres) -> None:
    stats = build_stats(scenario, durations, genres)

    assert stats.new_artists_count == 2
    assert [artist.name for artist in stats.new_artists_top] == ["Artist B", "Artist C"]
    assert stats.new_artists_top[0].plays == 2

    assert stats.genre_coverage == pytest.approx(5 / 6)
    assert stats.genres[0].name == "rock"
    assert stats.genres[0].share == pytest.approx(0.7)
    assert stats.genres[1].name == "indie"
    assert stats.genres[1].share == pytest.approx(0.3)
    assert stats.top_genre == "rock"


def test_timezone_changes_year_boundary(scenario, durations, genres) -> None:
    bogota = ZoneInfo("America/Bogota")
    records = [
        rec("2026-01-01T02:00:00+00:00", "Artist A", "Track 1", "Album X"),
        rec("2026-01-01T06:00:00+00:00", "Artist A", "Track 1", "Album X"),
    ]
    stats_2025 = build_stats(
        records, durations, genres, year=2025, tz=bogota, tz_name="America/Bogota"
    )
    stats_2026 = build_stats(
        records, durations, genres, year=2026, tz=bogota, tz_name="America/Bogota"
    )

    assert stats_2025.total_scrobbles == 1
    assert stats_2026.total_scrobbles == 1
    assert stats_2025.first_scrobble is not None
    assert stats_2025.first_scrobble.played_at.isoformat() == "2025-12-31T21:00:00-05:00"


def test_empty_year(scenario, durations, genres) -> None:
    stats = build_stats(scenario, durations, genres, year=2024)

    assert stats.has_data is False
    assert stats.total_scrobbles == 0
    assert stats.top_artist is None
    assert stats.top_track is None
    assert stats.first_scrobble is None
    assert stats.genres == []
    assert stats.weekday_hour == [[0] * 24 for _ in range(7)]
    assert stats.artist_of_month == [None] * 12
    assert stats.available_years == [2026, 2025]


def test_stats_to_dict_is_json_serialisable(scenario, durations, genres) -> None:
    stats = build_stats(scenario, durations, genres)
    payload = stats_to_dict(stats)

    assert payload["year"] == 2026
    assert payload["top_artist"]["name"] == "Artist A"
    assert isinstance(payload["generated_at"], str)


def test_stats_from_dict_roundtrip(scenario, durations, genres) -> None:
    stats = build_stats(scenario, durations, genres)
    payload = stats_to_dict(stats)

    restored = stats_from_dict(payload)

    assert stats_to_dict(restored) == payload
    assert restored.top_artist is not None and restored.top_artist.name == "Artist A"
    assert restored.top_tracks[0].estimated is False
    assert restored.artist_of_month[0] is not None
    assert restored.artist_of_month[0].plays == 3
    assert restored.first_scrobble is not None
    assert restored.first_scrobble.played_at.tzinfo is not None


def test_stats_cache_reads_and_refreshes(session) -> None:
    def add_scrobble(fingerprint: str, when: str, track: str) -> None:
        session.add(
            Scrobble(
                user_name="test",
                listened_at=datetime.fromisoformat(when).astimezone(UTC),
                artist_name="Artist A",
                album_name="Album",
                track_name=track,
                source="test",
                fingerprint=fingerprint,
            )
        )

    add_scrobble("fp-1", "2026-01-01T12:00:00+00:00", "Track 1")
    session.commit()
    settings = Settings(
        database_url="sqlite+pysqlite:///:memory:",
        rewind_user="test",
        rewind_timezone="UTC",
    )

    first = get_cached_stats(session, "test", 2026, settings)
    assert first.total_scrobbles == 1
    assert session.get(StatsCache, ("test", 2026)) is not None

    # A cache hit does not recompute when the underlying data changes.
    add_scrobble("fp-2", "2026-02-01T12:00:00+00:00", "Track 2")
    session.commit()
    cached = get_cached_stats(session, "test", 2026, settings)
    assert cached.total_scrobbles == 1

    # Refreshing the cache recomputes every year with data.
    assert refresh_stats_cache(session, "test", settings) == [2026]
    fresh = get_cached_stats(session, "test", 2026, settings)
    assert fresh.total_scrobbles == 2

    default = get_cached_stats(session, "test", None, settings)
    assert default.year == 2026
    assert default.total_scrobbles == 2


def test_get_year_stats_reads_database(session) -> None:
    session.add_all(
        [
            Scrobble(
                user_name="test",
                listened_at=datetime(2026, 3, 1, 20, 0, tzinfo=UTC),
                artist_name="Radiohead",
                album_name="In Rainbows",
                track_name="Nude",
                source="test",
                fingerprint="fp-1",
            ),
            Scrobble(
                user_name="test",
                listened_at=datetime(2026, 3, 1, 20, 4, tzinfo=UTC),
                artist_name="Radiohead",
                album_name="In Rainbows",
                track_name="Weird Fishes/Arpeggi",
                source="test",
                fingerprint="fp-2",
            ),
        ]
    )
    session.add(
        Artist(
            artist_key=artist_key("Radiohead"),
            name="Radiohead",
            genres=["alternative rock", "art rock"],
        )
    )
    session.add(
        TrackMeta(
            track_key=track_key("Radiohead", "Nude"),
            artist_name="Radiohead",
            track_name="Nude",
            duration_ms=255_000,
            duration_source="musicbrainz",
        )
    )
    session.commit()

    settings = Settings(
        database_url="sqlite+pysqlite:///:memory:",
        rewind_user="test",
        rewind_timezone="UTC",
    )
    stats = get_year_stats(session, "test", 2026, settings, now=datetime(2026, 12, 31, tzinfo=UTC))

    assert stats.total_scrobbles == 2
    assert stats.estimated_scrobbles == 1
    assert stats.duration_coverage == pytest.approx(0.5)
    # The track without its own duration falls back to Radiohead's median exact length.
    assert stats.listening_time_ms == 255_000 + 255_000
    assert stats.top_artist is not None and stats.top_artist.genre == "alternative rock"
    assert stats.top_genre == "alternative rock"


def test_load_artist_median_durations(session) -> None:
    session.add_all(
        [
            TrackMeta(
                track_key="rh-1",
                artist_name="Radiohead",
                track_name="Track 1",
                duration_ms=200_000,
            ),
            TrackMeta(
                track_key="rh-2",
                artist_name="Radiohead",
                track_name="Track 2",
                duration_ms=300_000,
            ),
            TrackMeta(
                track_key="rh-3",
                artist_name="radiohead",
                track_name="Track 3",
                duration_ms=400_000,
            ),
            TrackMeta(
                track_key="other-1",
                artist_name="Other Artist",
                track_name="Song",
                duration_ms=250_000,
            ),
            TrackMeta(
                track_key="zero",
                artist_name="Silent",
                track_name="Zero",
                duration_ms=0,
            ),
        ]
    )
    session.commit()

    medians = load_artist_median_durations(session)
    assert medians[artist_key("Radiohead")] == 300_000
    assert medians[artist_key("Other Artist")] == 250_000
    assert artist_key("Silent") not in medians
