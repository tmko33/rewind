from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.models import Artist, Scrobble, SyncState, TrackMeta
from app.services.ingest import ensure_utc
from app.services.sync import import_lastfm_csv, sync_listenbrainz
from app.sources.base import ScrobblePayload

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
BASE = 1_710_000_000


def payload(
    offset: int,
    artist: str,
    track: str,
    album: str | None = None,
    *,
    artist_mbid: str | None = None,
    recording_mbid: str | None = None,
    duration_ms: int | None = None,
) -> ScrobblePayload:
    return ScrobblePayload(
        listened_at=datetime.fromtimestamp(BASE + offset, tz=UTC),
        artist_name=artist,
        track_name=track,
        album_name=album,
        artist_mbid=artist_mbid,
        recording_mbid=recording_mbid,
        duration_ms=duration_ms,
    )


class FakeClient:
    def __init__(self, pages: list[list[ScrobblePayload]]) -> None:
        self.pages = pages
        self.calls: list[tuple[str, int | None]] = []
        self.yielded = 0

    def iter_listen_pages(self, user_name: str, *, max_pages: int | None = None):
        self.calls.append((user_name, max_pages))
        for index, page in enumerate(self.pages):
            if max_pages is not None and index >= max_pages:
                break
            self.yielded += 1
            yield page


def test_initial_sync_inserts_and_caches_metadata(session) -> None:
    client = FakeClient(
        [
            [
                payload(
                    300,
                    "Radiohead",
                    "Nude",
                    "In Rainbows",
                    artist_mbid="a1",
                    recording_mbid="r1",
                    duration_ms=255_000,
                ),
                payload(200, "Radiohead", "Weird Fishes/Arpeggi", "In Rainbows"),
            ],
            [payload(100, "Portishead", "Glory Box", "Dummy")],
        ]
    )
    result = sync_listenbrainz(session, client, "user", max_pages=10, now=NOW)

    assert result.fetched == 3
    assert result.inserted == 3
    assert result.skipped == 0
    assert result.pages == 2
    assert result.truncated is False
    assert result.newest_listened_at == datetime.fromtimestamp(BASE + 300, tz=UTC)

    assert session.scalar(select(func.count()).select_from(Scrobble)) == 3
    assert session.scalar(select(func.count()).select_from(Artist)) == 2
    assert session.scalar(select(func.count()).select_from(TrackMeta)) == 3

    state = session.get(SyncState, "user")
    assert state is not None
    assert state.last_source == "listenbrainz"
    assert state.last_listened_at is not None
    assert int(ensure_utc(state.last_listened_at).timestamp()) == BASE + 300
    assert ensure_utc(state.last_synced_at) == NOW

    nude = session.scalar(select(TrackMeta).where(TrackMeta.track_name == "Nude"))
    assert nude is not None
    assert nude.recording_mbid == "r1"
    assert nude.duration_ms == 255_000
    assert nude.duration_source == "listenbrainz"

    radiohead = session.scalar(select(Artist).where(Artist.name == "Radiohead"))
    assert radiohead is not None and radiohead.mbid == "a1"


def test_incremental_sync_stops_at_previous_timestamp(session) -> None:
    initial = FakeClient([[payload(300, "A", "One"), payload(200, "A", "Two")]])
    sync_listenbrainz(session, initial, "user", now=NOW)

    incremental = FakeClient(
        [
            [payload(400, "A", "Three"), payload(300, "A", "One")],
            [payload(100, "A", "Old")],
        ]
    )
    result = sync_listenbrainz(session, incremental, "user", now=NOW)

    assert result.pages == 1
    assert result.fetched == 2
    assert result.inserted == 1
    assert result.skipped == 1
    assert result.reached_previous_sync is True
    assert result.truncated is False
    # The older page is never requested.
    assert incremental.yielded == 1

    state = session.get(SyncState, "user")
    assert state is not None and state.last_listened_at is not None
    assert int(ensure_utc(state.last_listened_at).timestamp()) == BASE + 400
    assert session.scalar(select(func.count()).select_from(Scrobble)) == 3


def test_sync_is_idempotent_and_handles_sqlite_naive_datetimes(session_factory) -> None:
    with session_factory() as first_session:
        sync_listenbrainz(
            first_session,
            FakeClient([[payload(500, "A", "Track")]]),
            "user",
            now=NOW,
        )
    with session_factory() as second_session:
        result = sync_listenbrainz(
            second_session,
            FakeClient([[payload(500, "A", "Track")]]),
            "user",
            now=NOW,
        )
        assert result.pages == 1
        assert result.inserted == 0
        assert result.skipped == 1
        assert result.reached_previous_sync is True
        assert second_session.scalar(select(func.count()).select_from(Scrobble)) == 1


def test_sync_truncated_when_max_pages_reached_without_catching_up(session) -> None:
    client = FakeClient([[payload(500, "A", "One"), payload(400, "A", "Two")]])
    result = sync_listenbrainz(session, client, "user", max_pages=1, now=NOW)

    assert result.pages == 1
    assert result.inserted == 2
    assert result.truncated is True
    assert client.yielded == 1


def test_sync_with_empty_pages(session) -> None:
    result = sync_listenbrainz(session, FakeClient([]), "user", now=NOW)
    assert result.pages == 0
    assert result.inserted == 0
    assert result.truncated is False
    state = session.get(SyncState, "user")
    assert state is not None and state.last_listened_at is None
    assert state.last_source is None


def test_import_lastfm_csv_dedupes_across_sources(session, tmp_path: Path) -> None:
    sync_listenbrainz(
        session,
        FakeClient([[payload(0, "Radiohead", "Paranoid Android", "OK Computer")]]),
        "user",
        now=NOW,
    )
    csv_path = tmp_path / "lastfm.csv"
    csv_path.write_text(
        "artist,album,track,uts\n"
        f"Radiohead,OK Computer,Paranoid Android,{BASE}\n"
        f"Portishead,Dummy,Glory Box,{BASE + 900}\n",
        encoding="utf-8",
    )

    first = import_lastfm_csv(session, csv_path, "user", now=NOW)
    assert first.received == 2
    assert first.inserted == 1
    assert first.skipped == 1

    second = import_lastfm_csv(session, csv_path, "user", now=NOW)
    assert second.received == 2
    assert second.inserted == 0
    assert second.skipped == 2

    assert session.scalar(select(func.count()).select_from(Scrobble)) == 2
    state = session.get(SyncState, "user")
    assert state is not None
    assert state.last_source == "lastfm_csv"
    assert state.last_listened_at is not None
    assert int(ensure_utc(state.last_listened_at).timestamp()) == BASE + 900


def test_import_lastfm_csv_invalid_timestamp_raises(session, tmp_path: Path) -> None:
    csv_path = tmp_path / "bad.csv"
    csv_path.write_text("artist,album,track,uts\nA,B,C,nope\n", encoding="utf-8")
    with pytest.raises(ValueError, match="line 2"):
        import_lastfm_csv(session, csv_path, "user", now=NOW)
