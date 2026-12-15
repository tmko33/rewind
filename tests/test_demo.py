from __future__ import annotations

from datetime import UTC, date, datetime

from app.config import Settings
from app.models import Artist, Scrobble, SyncState, TrackMeta
from app.services.demo import seed_demo
from app.services.stats import get_dashboard_stats

NOW = datetime(2026, 12, 14, tzinfo=UTC)


def test_seed_demo_is_deterministic_and_idempotent(session) -> None:
    first = seed_demo(
        session,
        "demo",
        start_date=date(2025, 1, 1),
        end_date=date(2026, 12, 14),
        now=NOW,
    )
    second = seed_demo(
        session,
        "demo",
        start_date=date(2025, 1, 1),
        end_date=date(2026, 12, 14),
        now=NOW,
    )

    assert first > 2500
    assert second == 0
    assert session.query(Scrobble).filter(Scrobble.user_name == "demo").count() == first
    assert session.query(Artist).count() == 16
    assert session.query(TrackMeta).count() == 49
    state = session.get(SyncState, "demo")
    assert state is not None
    assert state.last_source == "demo"
    assert state.last_listened_at is not None


def test_seed_demo_reset_and_stats(session) -> None:
    seed_demo(session, "demo", start_date=date(2025, 1, 1), end_date=date(2026, 12, 14), now=NOW)
    seed_demo(
        session,
        "demo",
        reset=True,
        start_date=date(2025, 1, 1),
        end_date=date(2026, 12, 14),
        now=NOW,
    )

    settings = Settings(
        database_url="sqlite+pysqlite:///:memory:",
        rewind_user="demo",
        rewind_timezone="UTC",
    )
    stats_2026 = get_dashboard_stats(session, "demo", 2026, settings, now=NOW)
    stats_2025 = get_dashboard_stats(session, "demo", 2025, settings, now=NOW)

    assert stats_2026.has_data is True
    assert stats_2025.has_data is True
    assert stats_2026.total_scrobbles > 1000
    assert stats_2025.total_scrobbles > 1000
    assert stats_2026.estimated_scrobbles == 0
    assert stats_2026.listening_time_ms > 0
    assert stats_2026.top_artist is not None
    assert stats_2026.top_genre is not None
    assert stats_2026.genre_coverage == 1.0
    assert len(stats_2026.genres) > 3
    assert stats_2026.available_years == [2026, 2025]
    assert stats_2026.new_artists_count == 0 or stats_2025.new_artists_count == 16


def test_seed_demo_same_seed_same_stats(session_factory) -> None:
    results = []
    for _ in range(2):
        with session_factory() as db_session:
            seed_demo(
                db_session,
                "demo",
                start_date=date(2025, 1, 1),
                end_date=date(2026, 12, 14),
                now=NOW,
                seed=7,
            )
            settings = Settings(
                database_url="sqlite+pysqlite:///:memory:",
                rewind_user="demo",
                rewind_timezone="UTC",
            )
            stats = get_dashboard_stats(db_session, "demo", 2026, settings, now=NOW)
            results.append((stats.total_scrobbles, stats.listening_time_ms, stats.top_artist.name))
    assert results[0] == results[1]
