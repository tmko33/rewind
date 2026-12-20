from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime

import pytest
from fastapi.testclient import TestClient

from app.db import get_db
from app.main import app
from app.services.cards import CARD_SPECS
from app.services.demo import seed_demo

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


@pytest.fixture
def client(session_factory) -> Iterator[TestClient]:
    with session_factory() as db_session:
        seed_demo(
            db_session,
            "test",
            start_date=date(2025, 1, 1),
            end_date=date(2026, 12, 14),
            now=NOW,
        )

    def override_get_db():
        with session_factory() as db_session:
            yield db_session

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def test_dashboard_renders_full_page(client: TestClient) -> None:
    response = client.get("/?year=2026")

    assert response.status_code == 200
    html = response.text
    assert "<!doctype html>" in html
    assert "Your 2026" in html
    assert "Top artists" in html
    assert "Top tracks" in html
    assert "Monthly rhythm" in html
    assert "Listening clock" in html
    assert "Artist of the month" in html
    assert 'id="rewind-chart-data"' in html
    assert 'id="monthlyChart"' in html
    assert 'id="hourChart"' in html
    assert "You press play most on" in html
    assert "exact for 100% of scrobbles" in html
    assert "sum of each track's length" in html
    assert "Take the year with you" in html
    assert "data-share-panel" in html
    assert 'data-card="listening_clock"' in html
    assert 'data-card="top_tracks"' in html
    assert "Download PNG" in html
    assert "p3r-hero.jpg" in html
    assert 'hx-get="/?year=2025"' in html
    assert "/static/css/app.css" in html


def test_dashboard_htmx_returns_partial(client: TestClient) -> None:
    response = client.get("/?year=2026", headers={"HX-Request": "true"})

    assert response.status_code == 200
    assert "<html" not in response.text
    assert 'id="dashboard"' in response.text
    assert "Your 2026" in response.text


def test_dashboard_year_switch_and_empty_year(client: TestClient) -> None:
    other_year = client.get("/?year=2025", headers={"HX-Request": "true"})
    assert other_year.status_code == 200
    assert "Your 2025" in other_year.text

    empty_year = client.get("/?year=1999", headers={"HX-Request": "true"})
    assert empty_year.status_code == 200
    assert "Nothing scrobbled in 1999" in empty_year.text


def test_dashboard_unknown_user_shows_onboarding(client: TestClient) -> None:
    response = client.get("/?user=ghost")

    assert response.status_code == 200
    assert "No listening history yet" in response.text
    assert "rewind seed-demo" in response.text


def test_cards_render_all_templates(client: TestClient) -> None:
    for name in CARD_SPECS:
        response = client.get(f"/cards/2026/{name}")
        assert response.status_code == 200, name
        assert "<!doctype html>" in response.text
        assert "2026" in response.text

    summary = client.get("/cards/2026/summary").text
    assert "MY YEAR IN MUSIC" in summary
    assert "Radiohead" in summary
    assert "/static/js/html-to-image.js" in summary
    assert "/static/js/card-export.js" in summary
    og = client.get("/cards/2026/og").text
    assert "TOP ARTIST" in og
    assert "TOP TRACK" in og

    square = client.get("/cards/2026/summary_square").text
    assert "card--square" in square
    assert "card-square-artist" in square
    tracks = client.get("/cards/2026/top_tracks").text
    assert "ON REPEAT" in tracks
    assert "card-media-list" in tracks
    albums = client.get("/cards/2026/top_albums").text
    assert "TOP ALBUMS" in albums
    assert "card-album-grid" in albums
    clock = client.get("/cards/2026/listening_clock").text
    assert "LISTENING CLOCK" in clock
    assert "card-clock-plot" in clock
    numbers = client.get("/cards/2026/year_in_numbers").text
    assert "THE YEAR IN NUMBERS" in numbers
    assert "card-numbers-grid" in numbers


def test_card_unknown_template_returns_404(client: TestClient) -> None:
    assert client.get("/cards/2026/nope").status_code == 404


def test_card_without_data_still_renders(client: TestClient) -> None:
    response = client.get("/cards/1999/summary")
    assert response.status_code == 200
    assert "No scrobbles recorded in 1999" in response.text


def test_api_stats_endpoint(client: TestClient) -> None:
    response = client.get("/api/stats/2026")
    assert response.status_code == 200
    payload = response.json()
    assert payload["year"] == 2026
    assert payload["total_scrobbles"] > 0
    assert payload["duration_coverage"] == 1.0
    assert payload["top_artist"]["name"]
    assert payload["genres"]
    assert isinstance(payload["generated_at"], str)


def test_healthz_and_static_assets(client: TestClient) -> None:
    health = client.get("/healthz")
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}
    assert client.get("/health").json() == {"status": "ok"}

    css = client.get("/static/css/app.css")
    assert css.status_code == 200
    assert "--pink" in css.text
    assert css.headers["cache-control"] == "public, max-age=3600"

    js = client.get("/static/js/app.js")
    assert js.status_code == 200
    assert "buildCharts" in js.text
    assert "initSharePanel" in js.text
    exporter = client.get("/static/js/html-to-image.js")
    assert exporter.status_code == 200
    assert "htmlToImage" in exporter.text

    hero = client.get("/static/img/p3r-hero.jpg")
    assert hero.status_code == 200
    assert hero.headers["cache-control"] == "public, max-age=604800"

    cards_css = client.get("/static/css/cards.css")
    assert cards_css.status_code == 200
    assert ".card--story" in cards_css.text
