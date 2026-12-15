from __future__ import annotations

import csv
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

from app.sources.base import ScrobblePayload

_ARTIST_COLS = {"artist", "artist_name", "artistname"}
_ALBUM_COLS = {"album", "album_name", "release_name", "release"}
_TRACK_COLS = {"track", "track_name", "title", "song", "name"}
_TS_COLS = {"uts", "timestamp", "unix_ts", "date", "utc_time", "time", "datetime"}
_ALL_COLUMNS = _ARTIST_COLS | _ALBUM_COLS | _TRACK_COLS | _TS_COLS


def _normalize_header(value: str) -> str:
    return value.strip().lower().replace(" ", "_").replace("-", "_")


def _find_column(headers: list[str], candidates: set[str]) -> int | None:
    for index, header in enumerate(headers):
        if header in candidates:
            return index
    return None


def parse_timestamp(value: str) -> datetime:
    raw = value.strip()
    if not raw:
        raise ValueError("empty timestamp")

    try:
        numeric = float(raw)
    except ValueError:
        numeric = None
    if numeric is not None:
        if numeric > 10_000_000_000:  # milliseconds
            numeric /= 1000.0
        return datetime.fromtimestamp(numeric, tz=UTC)

    cleaned = raw.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(cleaned)
        return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
    except ValueError:
        pass

    for fmt in (
        "%d %b %Y %H:%M:%S",
        "%d %b %Y %H:%M",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
    ):
        try:
            return datetime.strptime(raw, fmt).replace(tzinfo=UTC)
        except ValueError:
            continue

    raise ValueError(f"unrecognized timestamp: {raw!r}")


def _row_to_payload(
    row: list[str],
    line_number: int,
    artist_idx: int,
    album_idx: int | None,
    track_idx: int,
    ts_idx: int,
) -> ScrobblePayload:
    required = max(artist_idx, track_idx, ts_idx, album_idx or 0)
    if len(row) <= required:
        raise ValueError(
            f"line {line_number}: expected at least {required + 1} columns, got {len(row)}"
        )

    artist = row[artist_idx].strip()
    track = row[track_idx].strip()
    if not artist or not track:
        raise ValueError(f"line {line_number}: missing artist or track")

    album = None
    if album_idx is not None and album_idx < len(row):
        album = row[album_idx].strip() or None

    try:
        listened_at = parse_timestamp(row[ts_idx])
    except ValueError as exc:
        raise ValueError(f"line {line_number}: {exc}") from exc

    return ScrobblePayload(
        listened_at=listened_at,
        artist_name=artist,
        track_name=track,
        album_name=album,
    )


def parse_lastfm_csv(path: Path) -> Iterator[ScrobblePayload]:
    """Parse common Last.fm CSV exports (header-based or Artist,Album,Track,Timestamp)."""
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.reader(handle)
        header: list[str] | None = None
        first_data: list[str] | None = None

        for row in reader:
            if not row or not any(cell.strip() for cell in row):
                continue
            normalized = [_normalize_header(cell) for cell in row]
            known_columns = sum(1 for cell in normalized if cell in _ALL_COLUMNS)
            if known_columns >= 2:
                header = normalized
            else:
                first_data = row
            break

        if header is not None:
            artist_idx = _find_column(header, _ARTIST_COLS)
            album_idx = _find_column(header, _ALBUM_COLS)
            track_idx = _find_column(header, _TRACK_COLS)
            ts_idx = _find_column(header, _TS_COLS)
            if artist_idx is None or track_idx is None or ts_idx is None:
                raise ValueError("CSV header is missing artist, track or timestamp columns")
        else:
            # Positional format used by lastfm-to-csv: Artist,Album,Track,Timestamp
            artist_idx, album_idx, track_idx, ts_idx = 0, 1, 2, 3
            if first_data is not None:
                yield _row_to_payload(first_data, 1, artist_idx, album_idx, track_idx, ts_idx)

        for line_number, row in enumerate(reader, start=2):
            if not row or not any(cell.strip() for cell in row):
                continue
            yield _row_to_payload(row, line_number, artist_idx, album_idx, track_idx, ts_idx)
