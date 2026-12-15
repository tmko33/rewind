from __future__ import annotations

import json
import random
import shutil
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.models import Scrobble, SyncState, TrackMeta
from app.services.export import export_listenbrainz, import_export_zip
from app.services.ingest import ensure_utc
from app.sources.listenbrainz import ListenBrainzError

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


def _listen(ts: int, artist: str, track: str, album: str | None = None, **extra: object) -> dict:
    return {
        "listened_at": ts,
        "track_metadata": {
            "artist_name": artist,
            "track_name": track,
            "release_name": album,
            "additional_info": extra,
        },
    }


def write_export_zip(path: Path) -> Path:
    lines = [
        json.dumps(
            _listen(
                1_710_000_000,
                "Radiohead",
                "Paranoid Android",
                "OK Computer",
                recording_mbid="rec-1",
                duration_ms=387_000,
            )
        ),
        "not valid json",
        json.dumps({"listened_at": 1_710_000_100, "track_metadata": {"artist_name": "No Track"}}),
        json.dumps(_listen(1_710_000_300, "Portishead", "Glory Box", "Dummy")),
    ]
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("user.json", json.dumps({"user_name": "user"}))
        archive.writestr("listens/2024/03.jsonl", "\n".join(lines) + "\n")
        archive.writestr("feedback.jsonl", "")
    return path


def test_import_export_zip_and_dedupe(session, tmp_path: Path) -> None:
    archive = write_export_zip(tmp_path / "export.zip")

    first = import_export_zip(session, archive, "user")
    assert first.received == 2
    assert first.inserted == 2
    assert first.skipped == 0
    assert session.scalar(select(func.count()).select_from(Scrobble)) == 2

    scrobble = session.scalar(select(Scrobble).where(Scrobble.track_name == "Paranoid Android"))
    assert scrobble is not None
    assert scrobble.source == "listenbrainz_export"
    assert scrobble.recording_mbid == "rec-1"

    track = session.scalar(select(TrackMeta).where(TrackMeta.track_name == "Paranoid Android"))
    assert track is not None
    assert track.duration_ms == 387_000
    assert track.duration_source == "listenbrainz_export"

    second = import_export_zip(session, archive, "user")
    assert second.inserted == 0
    assert second.skipped == 2


def test_import_export_zip_without_listens_raises(session, tmp_path: Path) -> None:
    archive = tmp_path / "empty.zip"
    with zipfile.ZipFile(archive, "w") as handle:
        handle.writestr("user.json", "{}")
    with pytest.raises(ListenBrainzError):
        import_export_zip(session, archive, "user")


class FakeExportClient:
    def __init__(
        self,
        zip_path: Path,
        *,
        exports: list[dict] | None = None,
        statuses: list[str] | None = None,
        created: dict | None = None,
    ) -> None:
        self.zip_path = zip_path
        self.exports = exports or []
        self.statuses = list(statuses or [])
        self.created = created or {
            "export_id": 42,
            "status": "waiting",
            "created": "2026-12-14T11:00:00+00:00",
            "available_until": None,
        }
        self.create_calls = 0
        self.get_calls = 0
        self.downloaded: list[int] = []

    def list_exports(self) -> list[dict]:
        return self.exports

    def create_export(self) -> dict:
        self.create_calls += 1
        return self.created

    def get_export(self, export_id: int) -> dict:
        self.get_calls += 1
        status = self.statuses.pop(0) if self.statuses else "completed"
        return {
            "export_id": export_id,
            "status": status,
            "created": "2026-12-14T11:00:00+00:00",
            "available_until": "2027-01-13T11:00:00+00:00",
        }

    def download_export(self, export_id: int, destination: Path) -> Path:
        self.downloaded.append(export_id)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(self.zip_path, destination)
        return destination


def test_export_creates_polls_downloads_and_imports(session, tmp_path: Path) -> None:
    archive = write_export_zip(tmp_path / "source.zip")
    client = FakeExportClient(archive, exports=[], statuses=["in_progress", "completed"])
    sleeps: list[float] = []
    messages: list[str] = []

    result = export_listenbrainz(
        session,
        client,
        "user",
        workdir=tmp_path / "exports",
        poll_seconds=30,
        max_poll_seconds=120,
        sleep=sleeps.append,
        rng=random.Random(0),
        now=NOW,
        progress=messages.append,
    )

    assert result.export_id == 42
    assert result.status == "completed"
    assert result.action == "created"
    assert result.ingest.inserted == 2
    assert client.create_calls == 1
    assert client.get_calls == 2
    assert client.downloaded == [42]
    assert len(sleeps) == 2
    assert 30 <= sleeps[0] <= 33
    assert 60 <= sleeps[1] <= 66
    assert result.archive_path.exists()
    assert any("waiting" in message for message in messages)

    state = session.get(SyncState, "user")
    assert state is not None
    assert state.last_source == "listenbrainz_export"
    assert state.last_listened_at is not None
    assert int(ensure_utc(state.last_listened_at).timestamp()) == 1_710_000_300


def test_export_reuses_completed_archive_without_waiting(session, tmp_path: Path) -> None:
    archive = write_export_zip(tmp_path / "source.zip")
    client = FakeExportClient(
        archive,
        exports=[
            {
                "export_id": 9,
                "status": "completed",
                "created": "2026-12-13T10:00:00+00:00",
                "available_until": "2027-01-12T10:00:00+00:00",
            }
        ],
    )
    sleeps: list[float] = []
    result = export_listenbrainz(
        session,
        client,
        "user",
        workdir=tmp_path / "exports",
        sleep=sleeps.append,
        rng=random.Random(0),
        now=NOW,
    )

    assert result.export_id == 9
    assert result.action == "reused"
    assert client.create_calls == 0
    assert client.get_calls == 0
    assert sleeps == []
    assert client.downloaded == [9]
    assert result.ingest.inserted == 2


def test_export_resumes_pending_export(session, tmp_path: Path) -> None:
    archive = write_export_zip(tmp_path / "source.zip")
    client = FakeExportClient(
        archive,
        exports=[
            {
                "export_id": 11,
                "status": "in_progress",
                "created": "2026-12-14T10:00:00+00:00",
                "available_until": None,
            }
        ],
        statuses=["completed"],
    )
    sleeps: list[float] = []
    result = export_listenbrainz(
        session,
        client,
        "user",
        workdir=tmp_path / "exports",
        poll_seconds=30,
        max_poll_seconds=120,
        sleep=sleeps.append,
        rng=random.Random(0),
        now=NOW,
    )

    assert result.export_id == 11
    assert result.action == "resumed"
    assert client.create_calls == 0
    assert client.get_calls == 1
    assert len(sleeps) == 1
    assert 30 <= sleeps[0] <= 33


def test_export_ignores_expired_completed_export(session, tmp_path: Path) -> None:
    archive = write_export_zip(tmp_path / "source.zip")
    client = FakeExportClient(
        archive,
        exports=[
            {
                "export_id": 3,
                "status": "completed",
                "created": "2026-10-01T10:00:00+00:00",
                "available_until": "2026-10-31T10:00:00+00:00",
            }
        ],
        statuses=["completed"],
        created={
            "export_id": 42,
            "status": "waiting",
            "created": "2026-12-14T11:00:00+00:00",
            "available_until": None,
        },
    )
    result = export_listenbrainz(
        session,
        client,
        "user",
        workdir=tmp_path / "exports",
        poll_seconds=1,
        max_poll_seconds=2,
        sleep=lambda _: None,
        rng=random.Random(0),
        now=NOW,
    )

    assert result.export_id == 42
    assert result.action == "created"
    assert client.create_calls == 1


def test_export_failed_status_raises(session, tmp_path: Path) -> None:
    archive = write_export_zip(tmp_path / "source.zip")
    client = FakeExportClient(
        archive,
        created={"export_id": 77, "status": "failed", "created": "2026-12-14T11:00:00+00:00"},
    )
    with pytest.raises(ListenBrainzError, match="failed"):
        export_listenbrainz(
            session,
            client,
            "user",
            workdir=tmp_path / "exports",
            sleep=lambda _: None,
            now=NOW,
        )


def test_export_with_explicit_id(session, tmp_path: Path) -> None:
    archive = write_export_zip(tmp_path / "source.zip")
    client = FakeExportClient(archive, statuses=[])
    result = export_listenbrainz(
        session,
        client,
        "user",
        export_id=55,
        workdir=tmp_path / "exports",
        sleep=lambda _: None,
        rng=random.Random(0),
        now=NOW,
    )
    assert result.export_id == 55
    assert result.action == "provided"
    assert client.get_calls == 1
    assert client.create_calls == 0
