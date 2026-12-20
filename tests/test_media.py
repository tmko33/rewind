from __future__ import annotations

import base64
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import Settings, get_settings
from app.db import get_db
from app.main import app
from app.models import AlbumCover, Artist, MediaBlob
from app.services.images import image_data_uris, sync_media_blobs


def test_sync_media_blobs_uploads_only_new_or_changed_files(session, tmp_path: Path) -> None:
    images_dir = tmp_path / "images"
    (images_dir / "artists").mkdir(parents=True)
    (images_dir / "albums").mkdir(parents=True)
    (images_dir / "artists" / "a.jpg").write_bytes(b"artist-jpeg")
    (images_dir / "albums" / "b.png").write_bytes(b"cover-png")
    session.add(Artist(artist_key="a", name="Artist A", genres=[], image_path="artists/a.jpg"))
    session.add(
        AlbumCover(
            album_key="b",
            artist_name="Artist A",
            album_name="Album B",
            cover_path="albums/b.png",
        )
    )
    session.add(
        Artist(
            artist_key="c",
            name="Artist C",
            genres=[],
            image_path="artists/missing.jpg",
        )
    )
    session.commit()

    first = sync_media_blobs(session, images_dir)
    assert (first.uploaded, first.unchanged, first.missing_files) == (2, 0, 1)
    blobs = {blob.path: blob for blob in session.scalars(select(MediaBlob)).all()}
    assert set(blobs) == {"artists/a.jpg", "albums/b.png"}
    assert (blobs["artists/a.jpg"].content_type, blobs["artists/a.jpg"].data) == (
        "image/jpeg",
        b"artist-jpeg",
    )
    assert (blobs["albums/b.png"].content_type, blobs["albums/b.png"].size_bytes) == (
        "image/png",
        9,
    )

    second = sync_media_blobs(session, images_dir)
    assert (second.uploaded, second.unchanged, second.missing_files) == (0, 2, 1)

    # A changed file is re-uploaded; files deleted after upload keep their existing blob.
    (images_dir / "artists" / "a.jpg").write_bytes(b"new-artist-jpeg")
    (images_dir / "albums" / "b.png").unlink()
    third = sync_media_blobs(session, images_dir)
    assert (third.uploaded, third.unchanged, third.missing_files) == (1, 0, 1)
    session.expire_all()
    assert session.get(MediaBlob, "artists/a.jpg").data == b"new-artist-jpeg"
    assert session.get(MediaBlob, "albums/b.png").data == b"cover-png"


@pytest.fixture
def media_client(session_factory, tmp_path: Path) -> Iterator[TestClient]:
    settings = get_settings()
    images_dir = tmp_path / "images"
    (images_dir / "artists").mkdir(parents=True)
    original_images_dir = settings.images_dir
    settings.images_dir = images_dir

    def override_get_db():
        with session_factory() as db_session:
            yield db_session

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    settings.images_dir = original_images_dir


def test_image_data_uris_embeds_local_files_and_db_blobs(session, tmp_path: Path) -> None:
    images_dir = tmp_path / "images"
    (images_dir / "artists").mkdir(parents=True)
    (images_dir / "artists" / "local.jpg").write_bytes(b"local-jpg")
    session.add(
        MediaBlob(
            path="albums/remote.png",
            content_type="image/png",
            size_bytes=6,
            data=b"remote",
        )
    )
    session.commit()
    settings = Settings(
        database_url="sqlite+pysqlite:///:memory:",
        rewind_user="test",
        rewind_timezone="UTC",
        images_dir=images_dir,
    )
    stats = SimpleNamespace(
        top_artist=SimpleNamespace(image_url="/media/artists/local.jpg"),
        top_album=SimpleNamespace(image_url="/media/albums/remote.png"),
        top_track=None,
        top_artists=[SimpleNamespace(image_url="/media/artists/missing.jpg")],
        top_albums=[],
        top_tracks=[],
        new_artists_top=[],
        artist_of_month=[None, SimpleNamespace(image_url="/media/artists/local.jpg")],
    )

    embedded = image_data_uris(session, stats, settings)

    assert set(embedded) == {"/media/artists/local.jpg", "/media/albums/remote.png"}
    assert embedded["/media/artists/local.jpg"] == (
        "data:image/jpeg;base64," + base64.b64encode(b"local-jpg").decode("ascii")
    )
    assert embedded["/media/albums/remote.png"] == (
        "data:image/png;base64," + base64.b64encode(b"remote").decode("ascii")
    )


def test_media_serves_local_file_then_database_blob(
    media_client: TestClient, session_factory, tmp_path: Path
) -> None:
    images_dir = tmp_path / "images"
    (images_dir / "artists" / "local.png").write_bytes(b"local-png")
    with session_factory() as db_session:
        db_session.add_all(
            [
                MediaBlob(
                    path="artists/local.png",
                    content_type="image/png",
                    size_bytes=5,
                    data=b"stale",
                ),
                MediaBlob(
                    path="albums/remote.jpg",
                    content_type="image/jpeg",
                    size_bytes=6,
                    data=b"remote",
                ),
            ]
        )
        db_session.commit()

    local = media_client.get("/media/artists/local.png")
    assert local.status_code == 200
    assert local.content == b"local-png"
    assert local.headers["content-type"].startswith("image/png")
    assert "max-age" in local.headers["cache-control"]

    remote = media_client.get("/media/albums/remote.jpg")
    assert remote.status_code == 200
    assert remote.content == b"remote"
    assert remote.headers["content-type"] == "image/jpeg"
    assert "max-age" in remote.headers["cache-control"]

    assert media_client.get("/media/albums/nope.jpg").status_code == 404


def test_media_rejects_path_traversal(media_client: TestClient, tmp_path: Path) -> None:
    (tmp_path / "secret.txt").write_text("top-secret")
    for path in (
        "/media/../secret.txt",
        "/media/%2e%2e/secret.txt",
        "/media/..%5Csecret.txt",
        "/media/",
    ):
        response = media_client.get(path)
        assert response.status_code == 404, path
        assert "top-secret" not in response.text
