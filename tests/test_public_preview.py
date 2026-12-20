from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.db import get_db
from app.main import app
from app.models import PreviewCache
from app.services import public_preview
from app.services.public_preview import (
    PreviewNotFoundError,
    PreviewUnavailableError,
    get_public_preview,
)
from app.services.stats import stats_from_dict
from app.sources.base import ScrobblePayload
from app.sources.listenbrainz import ListenBrainzError
from app.web import routes

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)


def make_payloads() -> list[ScrobblePayload]:
    return [
        ScrobblePayload(
            listened_at=datetime(2026, 12, 18, 15, 0, tzinfo=UTC),
            artist_name="KinokoTeikoku",
            track_name="ドライブ",
            album_name="猫とアレルギー",
            caa_release_mbid="caa-rel-1",
            caa_id="123",
            duration_ms=263_000,
        ),
        ScrobblePayload(
            listened_at=datetime(2026, 12, 19, 16, 0, tzinfo=UTC),
            artist_name="KinokoTeikoku",
            track_name="ドライブ",
            album_name="猫とアレルギー",
            caa_release_mbid="caa-rel-1",
            caa_id="123",
            duration_ms=263_000,
        ),
        ScrobblePayload(
            listened_at=datetime(2026, 12, 19, 16, 10, tzinfo=UTC),
            artist_name="KinokoTeikoku",
            track_name="名前を呼んで",
            album_name="猫とアレルギー",
            release_mbid="rel-2",
            duration_ms=240_000,
        ),
    ]


def test_public_preview_service_computes_caches_and_expires(session, monkeypatch) -> None:
    calls: list[tuple[str, datetime | None]] = []

    def fake_fetch(username: str, settings: Settings):
        calls.append((username, datetime.now(UTC)))
        return make_payloads(), 1

    monkeypatch.setattr(public_preview, "fetch_recent_listens", fake_fetch)
    settings = Settings(
        database_url="sqlite+pysqlite:///:memory:",
        rewind_user="owner",
        rewind_timezone="America/Bogota",
        public_preview_ttl_hours=18,
        public_preview_max_pages=10,
    )
    session.add(
        PreviewCache(
            username="stale-user",
            listens_fetched=0,
            pages=0,
            payload=None,
            fetched_at=NOW - timedelta(days=2),
            expires_at=NOW - timedelta(days=1),
        )
    )
    session.commit()

    first = get_public_preview(session, "Listener", settings, now=NOW)

    assert first.from_cache is False
    assert first.empty is False
    assert first.listens_fetched == 3
    assert first.pages == 1
    assert first.stats is not None
    assert first.stats.total_scrobbles == 3
    assert first.stats.top_artist is not None
    assert first.stats.top_artist.name == "KinokoTeikoku"
    assert first.stats.top_album is not None
    assert first.stats.top_album.image_url == (
        "https://coverartarchive.org/release/caa-rel-1/123-500.jpg"
    )
    assert len(calls) == 1
    assert session.get(PreviewCache, "stale-user") is None
    row = session.get(PreviewCache, "listener")
    assert row is not None and row.payload is not None

    cached = get_public_preview(session, "listener", settings, now=NOW + timedelta(hours=1))
    assert cached.from_cache is True
    assert cached.stats is not None
    assert cached.stats.total_scrobbles == 3
    assert len(calls) == 1
    assert stats_from_dict(row.payload).top_artist.name == "KinokoTeikoku"

    expired = get_public_preview(session, "Listener", settings, now=NOW + timedelta(hours=19))
    assert expired.from_cache is False
    assert len(calls) == 2


def test_public_preview_handles_empty_and_errors(session, monkeypatch) -> None:
    settings = Settings(
        database_url="sqlite+pysqlite:///:memory:",
        rewind_user="owner",
        rewind_timezone="UTC",
    )

    monkeypatch.setattr(public_preview, "fetch_recent_listens", lambda u, s: ([], 0))
    empty = get_public_preview(session, "quiet", settings, now=NOW)
    assert empty.empty is True
    assert empty.stats is None
    row = session.get(PreviewCache, "quiet")
    assert row is not None and row.payload is None
    again = get_public_preview(session, "quiet", settings, now=NOW + timedelta(hours=1))
    assert again.empty is True and again.from_cache is True

    def not_found(username: str, settings: Settings):
        raise ListenBrainzError("ListenBrainz resource not found: /1/user/ghost/listens")

    monkeypatch.setattr(public_preview, "fetch_recent_listens", not_found)
    with pytest.raises(PreviewNotFoundError):
        get_public_preview(session, "ghost", settings, now=NOW)

    def unavailable(username: str, settings: Settings):
        raise ListenBrainzError("ListenBrainz HTTP 503 for /1/user/x/listens")

    monkeypatch.setattr(public_preview, "fetch_recent_listens", unavailable)
    with pytest.raises(PreviewUnavailableError):
        get_public_preview(session, "busy", settings, now=NOW)


@pytest.fixture
def preview_client(session_factory, monkeypatch) -> Iterator[TestClient]:
    def override_get_db():
        with session_factory() as db_session:
            yield db_session

    app.dependency_overrides[get_db] = override_get_db
    routes._preview_limiter.reset()
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()
    routes._preview_limiter.reset()


def test_explore_page_and_redirect(preview_client: TestClient) -> None:
    page = preview_client.get("/explore")
    assert page.status_code == 200
    assert "Any username" in page.text
    assert 'action="/u"' in page.text
    assert "Explore a public username" in page.text

    redirect = preview_client.get("/u?user=Listener", follow_redirects=False)
    assert redirect.status_code == 303
    assert redirect.headers["location"] == "/u/Listener"

    invalid = preview_client.get("/u?user=bad%20name", follow_redirects=False)
    assert invalid.status_code == 303
    assert invalid.headers["location"] == "/explore?invalid=1"


def test_public_preview_route_renders_and_caches(preview_client: TestClient, monkeypatch) -> None:
    calls = {"count": 0}

    def fake_fetch(username: str, settings: Settings):
        calls["count"] += 1
        return make_payloads(), 1

    monkeypatch.setattr(public_preview, "fetch_recent_listens", fake_fetch)

    response = preview_client.get("/u/Listener")
    assert response.status_code == 200
    assert "Recent preview" in response.text
    assert "not a complete year" in response.text
    assert "KinokoTeikoku" in response.text
    assert "ListenBrainz username" not in response.text
    assert "Take the year with you" not in response.text
    assert "cached preview" not in response.text

    second = preview_client.get("/u/Listener")
    assert second.status_code == 200
    assert calls["count"] == 1
    assert "cached preview" in second.text


def test_public_preview_route_errors_and_rate_limit(
    preview_client: TestClient, monkeypatch
) -> None:
    def not_found(username: str, settings: Settings):
        raise ListenBrainzError("ListenBrainz resource not found")

    monkeypatch.setattr(public_preview, "fetch_recent_listens", not_found)
    missing = preview_client.get("/u/ghost")
    assert missing.status_code == 404
    assert "Couldn't build that preview" in missing.text

    def unavailable(username: str, settings: Settings):
        raise ListenBrainzError("ListenBrainz HTTP 503")

    monkeypatch.setattr(public_preview, "fetch_recent_listens", unavailable)
    down = preview_client.get("/u/busy", headers={"X-Forwarded-For": "198.51.100.7"})
    assert down.status_code == 503
    assert "not responding" in down.text

    assert preview_client.get("/u/bad!name").status_code == 400

    settings = get_settings()
    monkeypatch.setattr(settings, "public_preview_rate_limit", 2)
    routes._preview_limiter.reset()
    headers = {"X-Forwarded-For": "203.0.113.9"}
    for _ in range(2):
        response = preview_client.get("/u/anyone", headers=headers)
        assert response.status_code != 429
    limited = preview_client.get("/u/anyone", headers=headers)
    assert limited.status_code == 429
    assert limited.headers["Retry-After"] == "60"
    assert "Too many preview requests" in limited.text
