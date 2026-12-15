from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.sources.lastfm_csv import parse_lastfm_csv, parse_timestamp


def test_parse_timestamp_formats() -> None:
    assert parse_timestamp("1710000000") == datetime(2024, 3, 9, 16, 0, tzinfo=UTC)
    assert parse_timestamp("1710000000000") == datetime(2024, 3, 9, 16, 0, tzinfo=UTC)
    assert parse_timestamp("2026-01-02T03:04:05Z") == datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    assert parse_timestamp("15 Jun 2007 22:30") == datetime(2007, 6, 15, 22, 30, tzinfo=UTC)
    assert parse_timestamp("2024-03-09 16:00:00") == datetime(2024, 3, 9, 16, 0, tzinfo=UTC)
    with pytest.raises(ValueError):
        parse_timestamp("not a date")


def test_parse_header_based_csv(tmp_path) -> None:
    path = tmp_path / "lastfm.csv"
    path.write_text(
        "uts,utc_time,artist,album,track\n"
        "1710000000,2024-03-09 16:00:00,Radiohead,OK Computer,Paranoid Android\n"
        "1710000300,2024-03-09 16:05:00,Portishead,Dummy,Glory Box\n",
        encoding="utf-8",
    )

    rows = list(parse_lastfm_csv(path))

    assert len(rows) == 2
    assert rows[0].artist_name == "Radiohead"
    assert rows[0].album_name == "OK Computer"
    assert rows[0].track_name == "Paranoid Android"
    assert rows[0].listened_at == datetime(2024, 3, 9, 16, 0, tzinfo=UTC)
    assert rows[1].artist_name == "Portishead"


def test_parse_positional_csv_and_quoted_fields(tmp_path) -> None:
    path = tmp_path / "positional.csv"
    path.write_text(
        "\n"
        "Radiohead,OK Computer,Paranoid Android,15 Jun 2007 22:30\n"
        '"Artist, The","Album, Vol. 1","Track, Part 2",2026-01-02T03:04:05Z\n',
        encoding="utf-8",
    )

    rows = list(parse_lastfm_csv(path))

    assert len(rows) == 2
    assert rows[0].listened_at == datetime(2007, 6, 15, 22, 30, tzinfo=UTC)
    assert rows[1].artist_name == "Artist, The"
    assert rows[1].album_name == "Album, Vol. 1"
    assert rows[1].track_name == "Track, Part 2"


def test_parse_csv_reports_line_number_for_bad_timestamp(tmp_path) -> None:
    path = tmp_path / "bad.csv"
    path.write_text(
        "artist,album,track,uts\n"
        "Radiohead,OK Computer,Paranoid Android,1710000000\n"
        "Radiohead,OK Computer,Nude,not-a-date\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="line 3"):
        list(parse_lastfm_csv(path))


def test_parse_csv_rejects_missing_columns(tmp_path) -> None:
    path = tmp_path / "missing.csv"
    path.write_text("artist,album,uts\nRadiohead,OK Computer,1710000000\n", encoding="utf-8")
    with pytest.raises(ValueError, match="missing artist, track or timestamp"):
        list(parse_lastfm_csv(path))
