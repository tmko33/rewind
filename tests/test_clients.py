from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest

from app.services.enrich import MusicBrainzClient, MusicBrainzError
from app.sources.listenbrainz import ListenBrainzClient, ListenBrainzError, parse_listen


def raw_listen(
    ts: int = 1_710_000_000,
    *,
    artist: str = "Radiohead",
    track: str = "Nude",
    album: str = "In Rainbows",
    additional: dict | None = None,
    mapping: dict | None = None,
) -> dict:
    metadata: dict = {
        "artist_name": artist,
        "track_name": track,
        "release_name": album,
        "additional_info": additional or {},
    }
    if mapping is not None:
        metadata["mbid_mapping"] = mapping
    return {"listened_at": ts, "track_metadata": metadata}


def test_parse_listen_prefers_mbid_mapping_and_reads_duration() -> None:
    listen = parse_listen(
        raw_listen(
            additional={
                "artist_mbids": ["user-artist"],
                "recording_mbid": "user-recording",
                "duration": 180,
            },
            mapping={
                "recording_mbid": "mapped-recording",
                "artist_mbids": ["mapped-artist"],
                "release_mbid": "mapped-release",
                "caa_release_mbid": "caa-release",
                "caa_id": 12345678901,
            },
        )
    )

    assert listen is not None
    assert listen.listened_at == datetime(2024, 3, 9, 16, 0, tzinfo=UTC)
    assert listen.artist_name == "Radiohead"
    assert listen.track_name == "Nude"
    assert listen.album_name == "In Rainbows"
    assert listen.artist_mbid == "mapped-artist"
    assert listen.recording_mbid == "mapped-recording"
    assert listen.duration_ms == 180_000
    assert listen.release_mbid == "mapped-release"
    assert listen.caa_release_mbid == "caa-release"
    assert listen.caa_id == "12345678901"


def test_parse_listen_falls_back_to_additional_info() -> None:
    listen = parse_listen(
        raw_listen(
            additional={
                "artist_mbids": ["user-artist"],
                "recording_mbid": "user-recording",
                "duration_ms": 123_000,
            }
        )
    )

    assert listen is not None
    assert listen.artist_mbid == "user-artist"
    assert listen.recording_mbid == "user-recording"
    assert listen.duration_ms == 123_000


def test_parse_listen_rejects_incomplete_payloads() -> None:
    assert parse_listen({"track_metadata": {"artist_name": "A", "track_name": "B"}}) is None
    assert parse_listen({"listened_at": 1, "track_metadata": {"artist_name": "A"}}) is None
    assert (
        parse_listen(
            {"listened_at": "nope", "track_metadata": {"artist_name": "A", "track_name": "B"}}
        )
        is None
    )


def test_listenbrainz_client_paginates_with_max_ts() -> None:
    calls: list[tuple[str, dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        calls.append((str(request.url), params))
        assert request.headers["User-Agent"] == "RewindTest/1.0"
        if "max_ts" not in params:
            return httpx.Response(
                200,
                json={
                    "payload": {
                        "count": 2,
                        "listens": [
                            raw_listen(300, track="Newest"),
                            raw_listen(200, track="Middle"),
                        ],
                    }
                },
            )
        return httpx.Response(
            200,
            json={"payload": {"count": 1, "listens": [raw_listen(100, track="Oldest")]}},
        )

    client = ListenBrainzClient(
        "https://lb.test",
        "RewindTest/1.0",
        page_size=2,
        request_sleep=0,
        transport=httpx.MockTransport(handler),
        sleep=lambda _: None,
    )
    pages = list(client.iter_listen_pages("user name"))

    assert [[item.track_name for item in page] for page in pages] == [
        ["Newest", "Middle"],
        ["Oldest"],
    ]
    assert "user%20name" in calls[0][0]
    assert "/1/user/" in calls[0][0] and calls[0][0].startswith("https://lb.test/1/user/")
    assert "max_ts" not in calls[0][1]
    assert calls[1][1]["max_ts"] == "200"


def test_listenbrainz_client_retries_invalid_json() -> None:
    attempts = 0
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(200, text="<html>temporarily unavailable</html>")
        return httpx.Response(200, json={"payload": {"count": 0, "listens": []}})

    client = ListenBrainzClient(
        "https://lb.test",
        "RewindTest/1.0",
        transport=httpx.MockTransport(handler),
        sleep=sleeps.append,
    )
    assert list(client.iter_listen_pages("user")) == []
    assert attempts == 2
    assert sleeps


def test_listenbrainz_client_retries_transient_errors() -> None:
    attempts = 0
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(503, text="unavailable")
        return httpx.Response(200, json={"payload": {"count": 0, "listens": []}})

    client = ListenBrainzClient(
        "https://lb.test",
        "RewindTest/1.0",
        transport=httpx.MockTransport(handler),
        sleep=sleeps.append,
    )
    assert list(client.iter_listen_pages("user")) == []
    assert attempts == 2
    assert len(sleeps) == 1


def test_listenbrainz_client_404_raises() -> None:
    client = ListenBrainzClient(
        "https://lb.test",
        "RewindTest/1.0",
        transport=httpx.MockTransport(lambda request: httpx.Response(404, json={})),
    )
    with pytest.raises(ListenBrainzError):
        list(client.iter_listen_pages("missing"))


def test_listenbrainz_export_endpoints_require_token() -> None:
    client = ListenBrainzClient("https://lb.test", "RewindTest/1.0", token=None)
    with pytest.raises(ListenBrainzError, match="LISTENBRAINZ_TOKEN"):
        client.list_exports()
    with pytest.raises(ListenBrainzError, match="LISTENBRAINZ_TOKEN"):
        client.create_export()


def test_listenbrainz_export_client(tmp_path) -> None:
    seen_auth: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_auth.append(request.headers.get("Authorization", ""))
        if request.url.path == "/1/export/list":
            return httpx.Response(200, json=[])
        if request.url.path == "/1/export/" and request.method == "POST":
            return httpx.Response(
                200,
                json={
                    "export_id": 5,
                    "status": "waiting",
                    "created": "2026-12-14T10:00:00+00:00",
                    "available_until": None,
                },
            )
        if request.url.path == "/1/export/5":
            return httpx.Response(
                200,
                json={
                    "export_id": 5,
                    "status": "completed",
                    "created": "2026-12-14T10:00:00+00:00",
                    "available_until": "2027-01-13T10:00:00+00:00",
                },
            )
        if request.url.path == "/1/export/5/download":
            return httpx.Response(200, content=b"PK\x03\x04fake-zip")
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    client = ListenBrainzClient(
        "https://lb.test",
        "RewindTest/1.0",
        token="secret-token",
        transport=httpx.MockTransport(handler),
        sleep=lambda _: None,
    )
    assert client.list_exports() == []
    created = client.create_export()
    assert created["export_id"] == 5
    assert client.get_export(5)["status"] == "completed"
    destination = client.download_export(5, tmp_path / "archive.zip")
    assert destination.read_bytes() == b"PK\x03\x04fake-zip"
    assert seen_auth and all(value == "Token secret-token" for value in seen_auth)


def test_listenbrainz_create_export_with_time_bounds() -> None:
    bodies: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(request.content)
        return httpx.Response(200, json={"export_id": 8, "status": "waiting"})

    client = ListenBrainzClient(
        "https://lb.test",
        "RewindTest/1.0",
        token="secret-token",
        transport=httpx.MockTransport(handler),
    )
    client.create_export(start_time=100, end_time=200)
    assert b'"start_time":100' in bodies[0]
    assert b'"end_time":200' in bodies[0]


def test_musicbrainz_client_search_genres_and_length() -> None:
    requests: list[httpx.Request] = []
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/artist":
            if "Radiohead" in request.url.params.get("query", ""):
                return httpx.Response(
                    200,
                    json={"artists": [{"id": "mbid-rh", "name": "Radiohead"}]},
                )
            return httpx.Response(200, json={"artists": [{"id": "other", "name": "Other"}]})
        if request.url.path == "/artist/mbid-rh":
            return httpx.Response(
                200,
                json={
                    "genres": [
                        {"name": "alternative rock", "count": 10},
                        {"name": "art rock", "count": 5},
                        {"name": "Alternative Rock", "count": 4},
                    ],
                    "tags": [{"name": "seen live", "count": 20}],
                },
            )
        if request.url.path == "/artist/mbid-tags":
            return httpx.Response(
                200,
                json={"genres": [], "tags": [{"name": "dream pop", "count": 4}]},
            )
        if request.url.path == "/recording/rec-1":
            return httpx.Response(200, json={"length": 255_000})
        if request.url.path == "/recording/rec-nolen":
            return httpx.Response(200, json={"length": None})
        return httpx.Response(404, json={})

    client = MusicBrainzClient(
        "https://mb.test",
        "RewindTest/1.0",
        sleep_seconds=0,
        transport=httpx.MockTransport(handler),
        sleep=sleeps.append,
    )

    assert client.search_artist("Radiohead") == "mbid-rh"
    assert client.search_artist("Radiohea") is None
    assert client.get_artist_genres("mbid-rh") == ["alternative rock", "art rock"]
    assert client.get_artist_genres("mbid-tags") == ["dream pop"]
    assert client.get_artist_genres("mbid-nope") == []
    assert client.get_recording_length("rec-1") == 255_000
    assert client.get_recording_length("rec-nolen") is None
    assert client.get_recording_length("rec-404") is None

    assert all(request.headers["User-Agent"] == "RewindTest/1.0" for request in requests)
    assert all(request.url.params.get("fmt") == "json" for request in requests)
    assert len(sleeps) == len(requests)


def test_musicbrainz_client_search_aliases_and_recording_length() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/artist":
            if "KinokoTeikoku" in request.url.params.get("query", ""):
                return httpx.Response(
                    200,
                    json={
                        "artists": [
                            {
                                "id": "artist-kinoko",
                                "name": "きのこ帝国",
                                "sort-name": "Kinoko Teikoku",
                            }
                        ]
                    },
                )
            return httpx.Response(200, json={"artists": []})
        if request.url.path == "/recording":
            query = request.url.params.get("query", "")
            if "arid:artist-kinoko" in query and "ドライブ" in query:
                return httpx.Response(
                    200,
                    json={
                        "recordings": [
                            {
                                "title": "ドライブ",
                                "length": 263_306,
                                "releases": [{"title": "猫とアレルギー"}],
                            }
                        ]
                    },
                )
            if "arid:artist-tk" in query:
                return httpx.Response(
                    200,
                    json={
                        "recordings": [
                            {
                                "title": "film A moment",
                                "length": 100_000,
                                "releases": [{"title": "Other"}],
                            },
                            {
                                "title": "film A moment",
                                "length": 478_000,
                                "releases": [{"title": "flowering"}],
                            },
                        ]
                    },
                )
            return httpx.Response(200, json={"recordings": []})
        return httpx.Response(404)

    client = MusicBrainzClient(
        "https://mb.test",
        "RewindTest/1.0",
        sleep_seconds=0,
        transport=httpx.MockTransport(handler),
        sleep=lambda _: None,
    )

    assert client.search_artist("KinokoTeikoku") == "artist-kinoko"
    assert (
        client.search_recording_length("artist-kinoko", "ドライブ", album_name="猫とアレルギー")
        == 263_306
    )
    assert (
        client.search_recording_length(
            "artist-tk", "film A moment (album version)", album_name="flowering"
        )
        == 478_000
    )
    assert client.search_recording_length("artist-none", "Nope") is None


def test_musicbrainz_search_artist_matches_name_variants() -> None:
    queries: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        query = request.url.params.get("query", "")
        queries.append(query)
        if "\u6771\u4eac" in query:
            return httpx.Response(200, json={"artists": []})
        if "Tokyo Shoegazer" in query:
            return httpx.Response(
                200, json={"artists": [{"id": "mbid-tokyo", "name": "Tokyo Shoegazer"}]}
            )
        if "KinokoTeikoku" in query:
            return httpx.Response(
                200, json={"artists": [{"id": "mbid-kinoko", "name": "Kinokoteikoku"}]}
            )
        return httpx.Response(200, json={"artists": []})

    client = MusicBrainzClient(
        "https://mb.test",
        "RewindTest/1.0",
        sleep_seconds=0,
        transport=httpx.MockTransport(handler),
        sleep=lambda _: None,
    )

    # "東京酒吐座(Tokyo Shoegazer)" must fall back to the romanized alias in parentheses.
    japanese_name = "\u6771\u4eac\u9152\u5410\u5ea7(Tokyo Shoegazer)"
    assert client.search_artist(japanese_name) == "mbid-tokyo"
    assert client.search_artist("KinokoTeikoku") == "mbid-kinoko"
    assert client.search_artist("Nobody At All") is None
    assert any("Tokyo Shoegazer" in query for query in queries)


def test_musicbrainz_client_raises_on_server_error() -> None:
    client = MusicBrainzClient(
        "https://mb.test",
        "RewindTest/1.0",
        max_retries=1,
        sleep=lambda _: None,
        transport=httpx.MockTransport(lambda request: httpx.Response(500, text="boom")),
    )
    with pytest.raises(MusicBrainzError):
        client.search_artist("Radiohead")
