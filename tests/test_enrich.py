from __future__ import annotations

from datetime import UTC, datetime

import httpx
from sqlalchemy import select

from app.models import Artist, TrackMeta
from app.services.enrich import (
    ITunesGenreFallback,
    MusicBrainzError,
    enrich_durations,
    enrich_genres,
)
from app.services.ingest import ensure_utc, insert_scrobbles
from app.sources.base import ScrobblePayload

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


def payload(
    ts: int,
    artist: str,
    track: str,
    *,
    album: str | None = None,
    artist_mbid: str | None = None,
    recording_mbid: str | None = None,
) -> ScrobblePayload:
    return ScrobblePayload(
        listened_at=datetime.fromtimestamp(ts, tz=UTC),
        artist_name=artist,
        track_name=track,
        album_name=album,
        artist_mbid=artist_mbid,
        recording_mbid=recording_mbid,
    )


class FakeMusicBrainz:
    def __init__(self) -> None:
        self.search_calls: list[str] = []
        self.genre_calls: list[str] = []
        self.length_calls: list[str] = []

    def search_artist(self, name: str) -> str | None:
        self.search_calls.append(name)
        return {"New Artist": "mbid-new"}.get(name)

    def get_artist_genres(self, mbid: str) -> list[str]:
        self.genre_calls.append(mbid)
        return {
            "mbid-rh": ["alternative rock", "art rock"],
            "mbid-new": ["rock", "indie"],
        }.get(mbid, [])

    def get_recording_length(self, mbid: str) -> int | None:
        self.length_calls.append(mbid)
        return {"rec-1": 255_000}.get(mbid)


def seed_genre_scrobbles(session) -> None:
    insert_scrobbles(
        session,
        "user",
        [
            payload(1, "Radiohead", "Nude", artist_mbid="mbid-rh"),
            payload(2, "Radiohead", "Weird Fishes/Arpeggi", artist_mbid="mbid-rh"),
            payload(3, "Radiohead", "Karma Police", artist_mbid="mbid-rh"),
            payload(4, "New Artist", "Song A"),
            payload(5, "New Artist", "Song B"),
            payload(6, "Mystery", "Unknown"),
        ],
        source="test",
    )
    session.commit()


def seed_duration_scrobbles(session) -> None:
    insert_scrobbles(
        session,
        "user",
        [
            payload(10, "Radiohead", "Nude", recording_mbid="rec-1"),
            payload(20, "Radiohead", "Nude", recording_mbid="rec-1"),
            payload(30, "Radiohead", "Nude", recording_mbid="rec-1"),
            payload(40, "Artist X", "NoMbid"),
            payload(50, "Artist X", "NoMbid"),
            payload(60, "Artist Y", "NoLen", recording_mbid="rec-2"),
        ],
        source="test",
    )
    session.commit()


def test_enrich_genres_updates_cache_and_skips_next_time(session) -> None:
    seed_genre_scrobbles(session)
    client = FakeMusicBrainz()

    first = enrich_genres(session, "user", client, limit=10, now=NOW)

    assert first.candidates == 3
    assert first.considered == 3
    assert first.updated == 2
    assert first.without_mbid == 1
    assert first.failed == 0
    assert first.skipped_cached == 0
    assert client.search_calls == ["New Artist", "Mystery"]
    assert client.genre_calls == ["mbid-rh", "mbid-new"]

    radiohead = session.scalar(select(Artist).where(Artist.name == "Radiohead"))
    assert radiohead is not None
    assert radiohead.genres == ["alternative rock", "art rock"]
    assert radiohead.genres_fetched_at is not None
    assert ensure_utc(radiohead.genres_fetched_at) == NOW

    new_artist = session.scalar(select(Artist).where(Artist.name == "New Artist"))
    assert new_artist is not None
    assert new_artist.mbid == "mbid-new"
    assert new_artist.genres == ["rock", "indie"]

    mystery = session.scalar(select(Artist).where(Artist.name == "Mystery"))
    assert mystery is not None
    assert mystery.genres == []
    assert mystery.genres_fetched_at is not None

    second = enrich_genres(session, "user", client, limit=10, now=NOW)
    assert second.skipped_cached == 3
    assert second.considered == 0
    assert second.updated == 0
    assert client.search_calls == ["New Artist", "Mystery"]
    assert client.genre_calls == ["mbid-rh", "mbid-new"]

    forced = enrich_genres(session, "user", client, limit=10, force=True, now=NOW)
    assert forced.considered == 3
    assert forced.updated == 2
    assert forced.without_mbid == 1
    assert client.search_calls == ["New Artist", "Mystery", "Mystery"]
    assert client.genre_calls == ["mbid-rh", "mbid-new", "mbid-rh", "mbid-new"]


def test_enrich_genres_limit(session) -> None:
    seed_genre_scrobbles(session)
    client = FakeMusicBrainz()
    result = enrich_genres(session, "user", client, limit=1, now=NOW)

    assert result.candidates == 1
    assert result.updated == 1
    assert client.genre_calls == ["mbid-rh"]
    assert client.search_calls == []


def test_enrich_genres_adds_top_artists_of_each_year(session) -> None:
    def stamp(year: int, day: int) -> int:
        return int(datetime(year, 6, day, 12, 0, tzinfo=UTC).timestamp())

    insert_scrobbles(
        session,
        "user",
        [
            payload(stamp(2024, 1), "Old Favorite", "T1"),
            payload(stamp(2024, 2), "Old Favorite", "T2"),
            payload(stamp(2024, 3), "Old Favorite", "T3"),
            payload(stamp(2025, 1), "2025 Star", "S1"),
            payload(stamp(2025, 2), "2025 Star", "S2"),
        ],
        source="test",
    )
    session.commit()
    client = FakeMusicBrainz()

    overall_only = enrich_genres(session, "user", client, limit=1, now=NOW)
    assert overall_only.candidates == 1
    assert client.search_calls == ["Old Favorite"]

    with_years = enrich_genres(session, "user", client, limit=1, per_year_limit=1, now=NOW)
    # all-time top 1 (Old Favorite) + top 1 of 2025 (2025 Star); Old Favorite is deduplicated.
    assert with_years.candidates == 2
    assert "2025 Star" in client.search_calls


def test_enrich_durations_updates_top_tracks_and_skips_next_time(session) -> None:
    seed_duration_scrobbles(session)
    client = FakeMusicBrainz()

    first = enrich_durations(session, "user", client, limit=10, now=NOW)

    assert first.candidates == 3
    assert first.considered == 3
    assert first.updated == 1
    assert first.without_mbid == 1
    assert first.no_length == 1
    assert first.failed == 0
    assert first.skipped_cached == 0
    assert client.length_calls == ["rec-1", "rec-2"]

    nude = session.scalar(select(TrackMeta).where(TrackMeta.track_name == "Nude"))
    assert nude is not None
    assert nude.duration_ms == 255_000
    assert nude.duration_source == "musicbrainz"
    assert nude.mb_fetched_at is not None

    no_mbid = session.scalar(select(TrackMeta).where(TrackMeta.track_name == "NoMbid"))
    assert no_mbid is not None
    assert no_mbid.duration_ms is None
    assert no_mbid.mb_fetched_at is not None

    no_length = session.scalar(select(TrackMeta).where(TrackMeta.track_name == "NoLen"))
    assert no_length is not None
    assert no_length.duration_ms is None
    assert no_length.mb_fetched_at is not None

    second = enrich_durations(session, "user", client, limit=10, now=NOW)
    assert second.skipped_cached == 3
    assert second.considered == 0
    assert second.updated == 0
    assert client.length_calls == ["rec-1", "rec-2"]

    forced = enrich_durations(session, "user", client, limit=10, force=True, now=NOW)
    assert forced.considered == 3
    assert forced.updated == 1
    assert forced.without_mbid == 1
    assert forced.no_length == 1
    assert client.length_calls == ["rec-1", "rec-2", "rec-1", "rec-2"]


def test_itunes_genre_fallback_uses_exact_artist() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        term = request.url.params.get("term")
        if term == "pasteboard":
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"artistName": "Someone Else", "primaryGenreName": "Pop"},
                        {"artistName": "Pasteboard", "primaryGenreName": "Rock"},
                        {"artistName": "Pasteboard", "primaryGenreName": "Rock"},
                        {"artistName": "Pasteboard", "primaryGenreName": "Indie Rock"},
                    ]
                },
            )
        return httpx.Response(200, json={"results": []})

    fallback = ITunesGenreFallback(
        "RewindTest/1.0",
        sleep_seconds=0,
        transport=httpx.MockTransport(handler),
        sleep=lambda _: None,
    )
    assert fallback.lookup_genre("pasteboard") == ["Rock", "Indie Rock"]
    assert fallback.lookup_genre("Unknown Artist") == []


def test_enrich_genres_uses_fallback_when_musicbrainz_has_nothing(session) -> None:
    seed_genre_scrobbles(session)

    class Fallback:
        def lookup_genre(self, artist_name: str) -> list[str]:
            return ["indie"] if artist_name == "Mystery" else []

    result = enrich_genres(
        session,
        "user",
        FakeMusicBrainz(),
        limit=10,
        genre_fallback=Fallback(),  # type: ignore[arg-type]
        now=NOW,
    )
    assert result.updated == 3
    assert result.failed == 0
    mystery = session.scalar(select(Artist).where(Artist.name == "Mystery"))
    assert mystery is not None
    assert mystery.genres == ["indie"]


def test_enrich_durations_limit(session) -> None:
    seed_duration_scrobbles(session)
    client = FakeMusicBrainz()
    result = enrich_durations(session, "user", client, limit=1, now=NOW)

    assert result.candidates == 1
    assert result.updated == 1
    assert client.length_calls == ["rec-1"]


class FailingMusicBrainz(FakeMusicBrainz):
    def get_recording_length(self, mbid: str) -> int | None:
        self.length_calls.append(mbid)
        raise MusicBrainzError("boom")


def test_enrich_durations_failure_is_retryable(session_factory) -> None:
    with session_factory() as db_session:
        insert_scrobbles(
            db_session,
            "user",
            [payload(1, "Artist", "Track", recording_mbid="rec-bad")],
            source="test",
        )
        db_session.commit()
        result = enrich_durations(db_session, "user", FailingMusicBrainz(), limit=10, now=NOW)
        assert result.failed == 1
        assert result.updated == 0
        track = db_session.scalar(select(TrackMeta).where(TrackMeta.track_name == "Track"))
        assert track is not None
        assert track.mb_fetched_at is None
        assert track.duration_ms is None
