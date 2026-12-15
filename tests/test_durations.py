from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest
from sqlalchemy import select

from app.models import TrackMeta
from app.services.enrich import (
    DeezerDurationClient,
    DurationProviderError,
    ITunesDurationClient,
    enrich_durations,
    match_key,
)
from app.services.ingest import ensure_utc, insert_scrobbles
from app.sources.base import ScrobblePayload

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)


def payload(
    ts: int,
    artist: str,
    track: str,
    *,
    album: str | None = None,
    recording_mbid: str | None = None,
) -> ScrobblePayload:
    return ScrobblePayload(
        listened_at=datetime.fromtimestamp(ts, tz=UTC),
        artist_name=artist,
        track_name=track,
        album_name=album,
        recording_mbid=recording_mbid,
    )


def test_deezer_album_lookup_is_strict_and_cached() -> None:
    requests: list[tuple[str, dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append((request.url.path, dict(request.url.params)))
        if request.url.path == "/search/album":
            if "artist:" in request.url.params.get("q", ""):
                return httpx.Response(200, json={"data": []})
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": 1,
                            "title": "In Rainbows",
                            "artist": {"name": "Radiohead Tribute"},
                        },
                        {"id": 42, "title": "In Rainbows", "artist": {"name": "Radiohead"}},
                    ]
                },
            )
        if request.url.path == "/album/42/tracks":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"title": "Nude", "duration": 255, "artist": {"name": "Radiohead"}},
                        {"title": "Nude", "duration": 999, "artist": {"name": "Someone Else"}},
                        {"title": "15 Step", "duration": 237, "artist": {"name": "Radiohead"}},
                    ]
                },
            )
        raise AssertionError(f"unexpected request: {request.url}")

    client = DeezerDurationClient(
        sleep_seconds=0,
        sleep=lambda _: None,
        transport=httpx.MockTransport(handler),
    )
    durations = client.album_durations("Radiohead", "In Rainbows")

    assert durations == {match_key("Nude"): 255_000, match_key("15 Step"): 237_000}
    assert [path for path, _ in requests] == [
        "/search/album",
        "/search/album",
        "/album/42/tracks",
    ]
    # Cached per album: another track from the same album costs no extra requests.
    assert client.album_durations("radiohead", "In Rainbows")["nude"] == 255_000
    assert len(requests) == 3


def test_deezer_track_search_requires_strict_match() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        query = request.url.params.get("q", "")
        if "Nude" in query:
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"title": "Nude (Live)", "duration": 300, "artist": {"name": "Radiohead"}},
                        {
                            "title": "Nude",
                            "duration": 111,
                            "artist": {"name": "Radiohead Tribute"},
                        },
                        {"title": "Nude", "duration": 255, "artist": {"name": "Radiohead"}},
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "data": [
                    {"title": "Nude", "duration": 255, "artist": {"name": "Radiohead"}},
                ]
            },
        )

    client = DeezerDurationClient(
        sleep_seconds=0, sleep=lambda _: None, transport=httpx.MockTransport(handler)
    )

    assert client.search_track_duration("Radiohead", "Nude") == 255_000
    assert client.search_track_duration("Radiohead", "Other Song") is None


def test_deezer_retries_transient_errors_and_surfaces_api_errors() -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(503, text="busy")
        return httpx.Response(
            200,
            json={
                "data": [
                    {"title": "Nude", "duration": 255, "artist": {"name": "Radiohead"}},
                ]
            },
        )

    client = DeezerDurationClient(
        sleep_seconds=0,
        sleep=lambda _: None,
        max_retries=2,
        transport=httpx.MockTransport(handler),
    )
    assert client.search_track_duration("Radiohead", "Nude") == 255_000
    assert attempts == 2

    error_client = DeezerDurationClient(
        sleep_seconds=0,
        sleep=lambda _: None,
        max_retries=1,
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={"error": {"message": "Quota limit exceeded"}})
        ),
    )
    with pytest.raises(DurationProviderError, match="Quota limit exceeded"):
        error_client.search_track_duration("Radiohead", "Nude")


def test_itunes_duration_requires_exact_artist_and_title_and_prefers_album() -> None:
    requests: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(dict(request.url.params))
        term = request.url.params.get("term", "")
        if "Nude" in term:
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "artistName": "Radiohead Tribute",
                            "trackName": "Nude",
                            "trackTimeMillis": 999_000,
                            "collectionName": "In Rainbows",
                        },
                        {
                            "artistName": "Radiohead",
                            "trackName": "Nude (Live)",
                            "trackTimeMillis": 888_000,
                            "collectionName": "In Rainbows",
                        },
                        {
                            "artistName": "Radiohead",
                            "trackName": "Nude",
                            "trackTimeMillis": 111_000,
                            "collectionName": "Live Album",
                        },
                        {
                            "artistName": "Radiohead",
                            "trackName": "Nude",
                            "trackTimeMillis": 255_000,
                            "collectionName": "In Rainbows",
                        },
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "artistName": "Radiohead",
                        "trackName": "Nude",
                        "trackTimeMillis": 255_000,
                        "collectionName": "In Rainbows",
                    }
                ]
            },
        )

    client = ITunesDurationClient(
        sleep_seconds=0, sleep=lambda _: None, transport=httpx.MockTransport(handler)
    )

    assert client.lookup_duration("Radiohead", "Nude", album_name="In Rainbows") == 255_000
    # Without an album preference the first strict match wins; loose matches never count.
    assert client.lookup_duration("Radiohead", "Nude") == 111_000
    assert client.lookup_duration("Radiohead", "Other Song") is None
    assert all(params["entity"] == "song" for params in requests)
    assert all(params["limit"] == "25" for params in requests)


class FakeMusicBrainzDurations:
    def __init__(self, lengths: dict[str, int | None]) -> None:
        self.lengths = lengths
        self.length_calls: list[str] = []

    def get_recording_length(self, mbid: str) -> int | None:
        self.length_calls.append(mbid)
        return self.lengths.get(mbid)


class FakeDeezerDurations:
    def __init__(
        self,
        *,
        albums: dict[tuple[str, str], dict[str, int]] | None = None,
        tracks: dict[tuple[str, str], int | None] | None = None,
    ) -> None:
        self.albums = albums or {}
        self.tracks = tracks or {}
        self.album_calls: list[tuple[str, str]] = []
        self.track_calls: list[tuple[str, str]] = []

    def album_durations(self, artist_name: str, album_name: str) -> dict[str, int]:
        self.album_calls.append((artist_name, album_name))
        return self.albums.get((artist_name, album_name), {})

    def search_track_duration(self, artist_name: str, track_name: str) -> int | None:
        self.track_calls.append((artist_name, track_name))
        return self.tracks.get((artist_name, track_name))


class FakeITunesDurations:
    def __init__(self, durations: dict[tuple[str, str], int] | None = None) -> None:
        self.durations = durations or {}
        self.calls: list[tuple[str, str, str | None]] = []

    def lookup_duration(
        self, artist_name: str, track_name: str, *, album_name: str | None = None
    ) -> int | None:
        self.calls.append((artist_name, track_name, album_name))
        return self.durations.get((artist_name, track_name))


def seed_resolver_scrobbles(session) -> None:
    items: list[ScrobblePayload] = []
    ts = 1_700_000_000

    def add(
        count: int,
        artist: str,
        track: str,
        *,
        album: str | None = None,
        recording_mbid: str | None = None,
    ) -> None:
        nonlocal ts
        for _ in range(count):
            ts += 60
            items.append(payload(ts, artist, track, album=album, recording_mbid=recording_mbid))

    add(5, "MB Artist", "MB Track", album="MB Album", recording_mbid="rec-1")
    add(4, "DZ Artist", "DZ Track", album="DZ Album")
    add(3, "IT Artist", "IT Track", recording_mbid="rec-it")
    add(2, "Unknown", "Unknown Track")
    insert_scrobbles(session, "user", items, source="test")
    session.commit()


def test_enrich_durations_falls_back_through_providers_and_skips_checked(session) -> None:
    seed_resolver_scrobbles(session)
    mb = FakeMusicBrainzDurations({"rec-1": 200_000, "rec-it": None})
    deezer = FakeDeezerDurations(
        albums={("DZ Artist", "DZ Album"): {match_key("DZ Track"): 180_000}},
    )
    itunes = FakeITunesDurations({("IT Artist", "IT Track"): 222_000})

    result = enrich_durations(
        session,
        "user",
        mb,
        deezer=deezer,
        itunes=itunes,
        limit=None,
        musicbrainz_limit=3,
        now=NOW,
    )

    assert (result.candidates, result.considered, result.updated) == (4, 4, 3)
    assert result.from_musicbrainz == 1
    assert result.from_deezer == 1
    assert result.from_itunes == 1
    assert result.unresolved == 1
    assert result.failed == 0
    assert result.skipped_cached == 0
    # MusicBrainz only ran for the top 3 plays; the 4th track skipped it.
    assert mb.length_calls == ["rec-1", "rec-it"]
    assert result.without_mbid == 1
    assert result.no_length == 1
    assert deezer.album_calls == [("DZ Artist", "DZ Album")]
    assert deezer.track_calls == [("IT Artist", "IT Track"), ("Unknown", "Unknown Track")]
    assert itunes.calls == [
        ("IT Artist", "IT Track", None),
        ("Unknown", "Unknown Track", None),
    ]

    tracks = {track.track_name: track for track in session.scalars(select(TrackMeta)).all()}
    assert (tracks["MB Track"].duration_ms, tracks["MB Track"].duration_source) == (
        200_000,
        "musicbrainz",
    )
    assert (tracks["DZ Track"].duration_ms, tracks["DZ Track"].duration_source) == (
        180_000,
        "deezer",
    )
    assert (tracks["IT Track"].duration_ms, tracks["IT Track"].duration_source) == (
        222_000,
        "itunes",
    )
    assert tracks["Unknown Track"].duration_ms is None
    assert ensure_utc(tracks["Unknown Track"].duration_checked_at) == NOW
    assert all(ensure_utc(track.duration_checked_at) == NOW for track in tracks.values())

    calls_before = (
        list(mb.length_calls),
        list(deezer.album_calls),
        list(deezer.track_calls),
        list(itunes.calls),
    )
    second = enrich_durations(
        session,
        "user",
        mb,
        deezer=deezer,
        itunes=itunes,
        limit=None,
        musicbrainz_limit=3,
        now=NOW,
    )

    assert second.candidates == 0
    assert second.considered == 0
    assert second.skipped_cached == 4
    assert (
        mb.length_calls,
        deezer.album_calls,
        deezer.track_calls,
        itunes.calls,
    ) == calls_before


def test_enrich_durations_batch_limit_processes_next_unresolved(session) -> None:
    insert_scrobbles(
        session,
        "user",
        [payload(index, "Artist", f"Track {index}") for index in range(1, 5)],
        source="test",
    )
    session.commit()
    deezer = FakeDeezerDurations(
        tracks={("Artist", f"Track {index}"): 100_000 for index in range(1, 5)}
    )

    first = enrich_durations(session, "user", None, deezer=deezer, limit=2, now=NOW)
    assert first.candidates == 2
    assert first.updated == 2
    assert deezer.track_calls == [("Artist", "Track 1"), ("Artist", "Track 2")]

    second = enrich_durations(session, "user", None, deezer=deezer, limit=2, now=NOW)
    assert second.candidates == 2
    assert second.skipped_cached == 2
    assert second.updated == 2
    assert deezer.track_calls[2:] == [("Artist", "Track 3"), ("Artist", "Track 4")]


def test_enrich_durations_provider_error_is_retryable(session_factory) -> None:
    class FailingDeezer:
        def album_durations(self, artist_name: str, album_name: str) -> dict[str, int]:
            return {}

        def search_track_duration(self, artist_name: str, track_name: str) -> int | None:
            raise DurationProviderError("Deezer down")

    with session_factory() as db_session:
        insert_scrobbles(db_session, "user", [payload(1, "Artist", "Track")], source="test")
        db_session.commit()

        first = enrich_durations(
            db_session, "user", None, deezer=FailingDeezer(), limit=None, now=NOW
        )
        assert first.failed == 1
        assert first.updated == 0
        track = db_session.scalar(select(TrackMeta).where(TrackMeta.track_name == "Track"))
        assert track is not None
        assert track.duration_checked_at is None
        assert track.duration_ms is None

        second = enrich_durations(
            db_session,
            "user",
            None,
            deezer=FakeDeezerDurations(tracks={("Artist", "Track"): 123_000}),
            limit=None,
            now=NOW,
        )
        assert second.updated == 1
        assert second.failed == 0
        db_session.refresh(track)
        assert track.duration_ms == 123_000
        assert track.duration_source == "deezer"
        assert ensure_utc(track.duration_checked_at) == NOW
