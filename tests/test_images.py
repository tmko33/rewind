from __future__ import annotations

import hashlib
import json
import zipfile
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path

import httpx
from PIL import Image
from sqlalchemy import select

from app.config import Settings
from app.models import AlbumCover, Artist
from app.services.images import (
    ImageFetcher,
    attach_images,
    backfill_album_metadata_from_zip,
    fetch_album_covers,
    fetch_artist_images,
    optimize_cached_images,
)
from app.services.ingest import album_key, artist_key, insert_scrobbles
from app.services.stats import ScrobbleRecord, compute_year_stats
from app.sources.base import ScrobblePayload

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)


def make_jpeg(size: tuple[int, int] = (1000, 800), quality: int = 95) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", size, (30, 60, 120)).save(buffer, format="JPEG", quality=quality)
    return buffer.getvalue()


def write_export_zip(path: Path) -> Path:
    lines = [
        json.dumps(
            {
                "listened_at": 1_710_000_000,
                "track_metadata": {
                    "artist_name": "Radiohead",
                    "track_name": "Nude",
                    "release_name": "In Rainbows",
                    "additional_info": {},
                    "mbid_mapping": {
                        "recording_mbid": "rec-1",
                        "release_mbid": "rel-1",
                        "caa_release_mbid": "caa-rel-1",
                        "caa_id": 555,
                    },
                },
            }
        ),
        json.dumps(
            {
                "listened_at": 1_710_000_300,
                "track_metadata": {
                    "artist_name": "Radiohead",
                    "track_name": "Weird Fishes/Arpeggi",
                    "release_name": "In Rainbows",
                    "additional_info": {},
                    "mbid_mapping": {"recording_mbid": "rec-2"},
                },
            }
        ),
    ]
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("listens/2024/03.jsonl", "\n".join(lines) + "\n")
    return path


def test_backfill_album_metadata_from_export_zip(session, tmp_path: Path) -> None:
    archive = write_export_zip(tmp_path / "export.zip")

    first = backfill_album_metadata_from_zip(session, archive)
    assert first == 1
    cover = session.scalar(
        select(AlbumCover).where(AlbumCover.album_key == album_key("Radiohead", "In Rainbows"))
    )
    assert cover is not None
    assert cover.release_mbid == "rel-1"
    assert cover.caa_release_mbid == "caa-rel-1"
    assert cover.caa_id == "555"
    assert cover.cover_path is None

    second = backfill_album_metadata_from_zip(session, archive)
    assert second == 0


def test_insert_scrobbles_records_album_cover_metadata(session) -> None:
    timestamp = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
    insert_scrobbles(
        session,
        "user",
        [
            ScrobblePayload(
                listened_at=timestamp,
                artist_name="Radiohead",
                track_name="Nude",
                album_name="In Rainbows",
                release_mbid="rel-1",
                caa_release_mbid="caa-rel-1",
                caa_id="555",
            )
        ],
        source="test",
    )
    session.commit()
    cover = session.scalar(
        select(AlbumCover).where(AlbumCover.album_key == album_key("Radiohead", "In Rainbows"))
    )
    assert cover is not None
    assert cover.caa_id == "555"
    assert cover.caa_release_mbid == "caa-rel-1"


def test_image_fetcher_lookups_and_download(tmp_path: Path) -> None:
    raw_jpeg = make_jpeg((1000, 800))

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        params = dict(request.url.params)
        if path == "/search/artist":
            query = params.get("q")
            if query == "Mili":
                return httpx.Response(
                    200,
                    json={
                        "data": [
                            {"name": "Milo j", "picture_xl": "https://img.test/milo.jpg"},
                            {"name": "Mili", "picture_xl": "https://img.test/mili.jpg"},
                        ]
                    },
                )
            if query == "Tokyo Shoegazer":
                return httpx.Response(
                    200,
                    json={
                        "data": [
                            {"name": "Tokyo Shoegazer", "picture_big": "https://img.test/tokyo.jpg"}
                        ]
                    },
                )
            return httpx.Response(200, json={"data": []})
        if path == "/search/album":
            if params.get("q") == "Radiohead OK Computer":
                return httpx.Response(
                    200,
                    json={
                        "data": [
                            {
                                "title": "OK Computer",
                                "artist": {"name": "Radiohead"},
                                "cover_xl": "https://img.test/ok.jpg",
                            }
                        ]
                    },
                )
            return httpx.Response(200, json={"data": []})
        if path == "/search":
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "collectionName": "In Rainbows",
                            "artistName": "Radiohead",
                            "artworkUrl100": "https://img.test/ir/100x100bb.jpg",
                        }
                    ]
                },
            )
        if path == "/artist.jpg":
            return httpx.Response(200, content=raw_jpeg, headers={"content-type": "image/jpeg"})
        if path == "/not-image":
            return httpx.Response(200, content=b"<html>", headers={"content-type": "text/html"})
        return httpx.Response(404)

    sleeps: list[float] = []
    fetcher = ImageFetcher(
        "RewindTest/1.0",
        deezer_sleep=0.25,
        itunes_sleep=2.0,
        sleep=sleeps.append,
        transport=httpx.MockTransport(handler),
    )

    assert fetcher.find_artist_image_url("Mili") == "https://img.test/mili.jpg"
    japanese_name = "\u6771\u4eac\u9152\u5410\u5ea7(Tokyo Shoegazer)"
    assert fetcher.find_artist_image_url(japanese_name) == "https://img.test/tokyo.jpg"
    assert fetcher.find_artist_image_url("Unknown Artist") is None
    assert fetcher.find_album_cover_url("Radiohead", "OK Computer") == (
        "deezer",
        "https://img.test/ok.jpg",
    )
    assert fetcher.find_album_cover_url("Radiohead", "In Rainbows") == (
        "itunes",
        "https://img.test/ir/600x600bb.jpg",
    )
    assert fetcher.find_album_cover_url("Nobody", "Nothing") is None

    relative = fetcher.download("https://img.test/artist.jpg", tmp_path, "artists", "key-1")
    assert relative is not None
    assert relative.startswith("artists/") and relative.endswith(".jpg")
    saved = (tmp_path / relative).read_bytes()
    assert len(saved) < len(raw_jpeg)
    with Image.open(tmp_path / relative) as image:
        assert max(image.size) <= 320
    assert fetcher.download("https://img.test/not-image", tmp_path, "artists", "key-2") is None
    assert fetcher.download("https://img.test/missing.jpg", tmp_path, "artists", "key-3") is None
    assert sleeps  # the rate-limit pause was requested


def test_optimize_cached_images_resizes_large_jpegs(session, tmp_path: Path) -> None:
    images_dir = tmp_path / "images"
    (images_dir / "artists").mkdir(parents=True)
    (images_dir / "albums").mkdir(parents=True)
    raw_big = make_jpeg((1200, 1200), quality=95)
    raw_small = make_jpeg((300, 300), quality=80)
    (images_dir / "artists" / "a.jpg").write_bytes(raw_big)
    (images_dir / "albums" / "b.jpg").write_bytes(raw_small)
    session.add(Artist(artist_key="a", name="Artist A", genres=[], image_path="artists/a.jpg"))
    session.add(
        AlbumCover(
            album_key="b",
            artist_name="Artist A",
            album_name="Album B",
            cover_path="albums/b.jpg",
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

    result = optimize_cached_images(session, images_dir)
    assert result.optimized == 1
    assert result.unchanged == 1
    assert result.missing == 1
    assert result.failed == 0
    assert result.saved_bytes > 0
    with Image.open(images_dir / "artists" / "a.jpg") as image:
        assert max(image.size) <= 320
    assert (images_dir / "albums" / "b.jpg").read_bytes() == raw_small

    second = optimize_cached_images(session, images_dir)
    assert second.optimized == 0


class FakeFetcher:
    def __init__(self, images_dir: Path) -> None:
        self.images_dir = images_dir
        self.urls: list[str] = []

    def find_artist_image_url(self, name: str) -> str | None:
        if name == "Artist A":
            return "https://fake.test/artist-a.jpg"
        return None

    def find_album_cover_url(self, artist: str, album: str) -> tuple[str, str] | None:
        if album == "Album 2":
            return "deezer", "https://fake.test/album-2.jpg"
        return None

    def coverart_urls(self, cover: AlbumCover) -> list[str]:
        if cover.caa_id:
            return [f"https://fake.test/caa-{cover.caa_id}.jpg"]
        return []

    def download(self, url: str, images_dir: Path, category: str, key: str) -> str | None:
        self.urls.append(url)
        directory = images_dir / category
        directory.mkdir(parents=True, exist_ok=True)
        name = hashlib.sha1(key.encode("utf-8")).hexdigest()[:12] + ".jpg"
        (directory / name).write_bytes(b"image")
        return f"{category}/{name}"


def test_fetch_images_caches_and_attaches_urls(session, tmp_path: Path) -> None:
    settings = Settings(
        database_url="sqlite+pysqlite:///:memory:",
        rewind_user="user",
        rewind_timezone="UTC",
        images_dir=tmp_path / "images",
    )
    base = int(datetime(2026, 3, 1, 12, 0, tzinfo=UTC).timestamp())
    payloads = [
        ScrobblePayload(
            datetime.fromtimestamp(base, tz=UTC),
            "Artist A",
            "Track 1",
            "Album 1",
            release_mbid="rel-1",
            caa_release_mbid="caa-rel-1",
            caa_id="42",
        ),
        ScrobblePayload(
            datetime.fromtimestamp(base + 60, tz=UTC),
            "Artist A",
            "Track 2",
            "Album 1",
            release_mbid="rel-1",
            caa_release_mbid="caa-rel-1",
            caa_id="42",
        ),
        ScrobblePayload(
            datetime.fromtimestamp(base + 120, tz=UTC), "Artist B", "Track 3", "Album 2"
        ),
        ScrobblePayload(
            datetime.fromtimestamp(base + 180, tz=UTC), "Artist B", "Track 4", "Album 2"
        ),
    ]
    insert_scrobbles(session, "user", payloads, source="test")
    session.commit()

    covers = session.scalars(select(AlbumCover)).all()
    assert len(covers) == 1
    assert covers[0].caa_id == "42"

    fetcher = FakeFetcher(settings.images_dir)

    artists_first = fetch_artist_images(
        session, "user", fetcher, settings, limit=10, per_year_limit=0, now=NOW
    )
    assert artists_first.candidates == 2
    assert artists_first.downloaded == 1
    assert artists_first.missing == 1
    artist_a = session.scalar(select(Artist).where(Artist.artist_key == artist_key("Artist A")))
    artist_b = session.scalar(select(Artist).where(Artist.artist_key == artist_key("Artist B")))
    assert artist_a is not None and artist_a.image_path is not None
    assert artist_a.image_path.startswith("artists/")
    assert artist_a.image_source == "deezer"
    assert artist_b is not None and artist_b.image_path is None
    assert artist_b.image_checked_at is not None

    artists_second = fetch_artist_images(
        session, "user", fetcher, settings, limit=10, per_year_limit=0, now=NOW
    )
    assert artists_second.skipped_cached == 2
    assert artists_second.downloaded == 0

    covers_first = fetch_album_covers(session, "user", fetcher, settings, limit=10, now=NOW)
    assert covers_first.candidates == 2
    assert covers_first.downloaded == 2
    cover_1 = session.scalar(
        select(AlbumCover).where(AlbumCover.album_key == album_key("Artist A", "Album 1"))
    )
    cover_2 = session.scalar(
        select(AlbumCover).where(AlbumCover.album_key == album_key("Artist B", "Album 2"))
    )
    assert cover_1 is not None and cover_1.cover_source == "coverartarchive"
    assert cover_1.cover_path is not None and cover_1.cover_path.startswith("albums/")
    assert cover_2 is not None and cover_2.cover_source == "deezer"
    assert "https://fake.test/caa-42.jpg" in fetcher.urls
    assert "https://fake.test/album-2.jpg" in fetcher.urls

    covers_second = fetch_album_covers(session, "user", fetcher, settings, limit=10, now=NOW)
    assert covers_second.skipped_cached == 2
    assert covers_second.downloaded == 0

    records = [
        ScrobbleRecord(
            listened_at=item.listened_at,
            artist_name=item.artist_name,
            album_name=item.album_name,
            track_name=item.track_name,
        )
        for item in payloads
    ]
    stats = compute_year_stats(
        records,
        user_name="user",
        year=2026,
        tz=UTC,
        tz_name="UTC",
        durations={},
        artist_genres={},
        default_duration_ms=210_000,
        now=NOW,
    )
    assert stats.top_tracks[0].album == "Album 1"
    attach_images(session, stats, settings)
    assert stats.top_artist is not None
    assert stats.top_artist.image_url is not None
    assert stats.top_artist.image_url.startswith("/media/artists/")
    assert stats.top_album is not None
    assert stats.top_album.image_url is not None
    assert stats.top_album.image_url.startswith("/media/albums/")
    assert stats.top_track is not None
    assert stats.top_track.image_url == stats.top_album.image_url
    assert stats.artist_of_month[2] is not None  # March 2026
    assert stats.artist_of_month[2].image_url is not None
