from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.db import get_db
from app.main import app


def _client(session_factory) -> TestClient:
    def override_get_db():
        with session_factory() as db_session:
            yield db_session

    app.dependency_overrides[get_db] = override_get_db
    return TestClient(app)


@pytest.fixture
def auth_client(session_factory, monkeypatch) -> Iterator[TestClient]:
    settings = get_settings()
    monkeypatch.setattr(settings, "basic_auth_username", "owner")
    monkeypatch.setattr(settings, "basic_auth_password", "s3cret")
    with _client(session_factory) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def test_basic_auth_protects_dashboard_api_and_cards(auth_client: TestClient) -> None:
    for path in ("/", "/api/stats/2026", "/cards/2026/summary"):
        response = auth_client.get(path)
        assert response.status_code == 401, path
        assert response.headers["www-authenticate"].startswith("Basic")
        assert auth_client.get(path, auth=("owner", "wrong")).status_code == 401
        assert auth_client.get(path, headers={"Authorization": "Bearer nope"}).status_code == 401
        assert (
            auth_client.get(path, headers={"Authorization": "Basic !!!not-base64!!!"}).status_code
            == 401
        )

    ok = auth_client.get("/", auth=("owner", "s3cret"))
    assert ok.status_code == 200
    assert "No listening history yet" in ok.text
    assert auth_client.get("/api/stats/2026", auth=("owner", "s3cret")).status_code == 200
    assert auth_client.get("/cards/2026/summary", auth=("owner", "s3cret")).status_code == 200


def test_basic_auth_leaves_health_static_media_and_public_routes_open(
    auth_client: TestClient,
) -> None:
    assert auth_client.get("/healthz").status_code == 200
    assert auth_client.get("/health").status_code == 200
    assert auth_client.get("/static/css/app.css").status_code == 200
    # 404/redirects (not 401) prove these paths bypass Basic Auth.
    assert auth_client.get("/media/albums/missing.jpg").status_code == 404
    explore = auth_client.get("/explore")
    assert explore.status_code == 200
    assert "www-authenticate" not in explore.headers
    redirect = auth_client.get("/u", follow_redirects=False)
    assert redirect.status_code == 303
    assert redirect.headers["location"] == "/explore"


def test_basic_auth_disabled_without_both_credentials(session_factory, monkeypatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "basic_auth_username", "owner")
    monkeypatch.setattr(settings, "basic_auth_password", "")
    with _client(session_factory) as test_client:
        assert test_client.get("/").status_code == 200
    app.dependency_overrides.clear()
