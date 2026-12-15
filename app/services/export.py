from __future__ import annotations

import json
import random
import time
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Scrobble, SyncState
from app.services.ingest import IngestResult, ensure_utc, insert_scrobbles
from app.sources.listenbrainz import ListenBrainzClient, ListenBrainzError, parse_listen


@dataclass(slots=True)
class ExportResult:
    export_id: int
    status: str
    action: str
    archive_path: Path
    ingest: IngestResult
    newest_listened_at: datetime | None


def _parse_iso(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return ensure_utc(parsed)


def _latest(a: datetime | None, b: datetime | None) -> datetime | None:
    if a is None:
        return b
    if b is None:
        return a
    return max(ensure_utc(a), ensure_utc(b))


def _select_export(
    client: ListenBrainzClient, now: datetime, *, fresh: bool
) -> tuple[dict[str, Any], str]:
    if not fresh:
        exports = client.list_exports()

        def sort_key(item: dict[str, Any]) -> datetime:
            return _parse_iso(item.get("created")) or datetime.min.replace(tzinfo=UTC)

        completed = []
        for item in exports:
            if item.get("status") != "completed":
                continue
            available_until = _parse_iso(item.get("available_until"))
            if available_until is None or available_until > now:
                completed.append(item)
        if completed:
            return max(completed, key=sort_key), "reused"

        pending = [item for item in exports if item.get("status") in ("waiting", "in_progress")]
        if pending:
            return max(pending, key=sort_key), "resumed"

    return client.create_export(), "created"


def import_export_zip(
    session: Session,
    zip_path: Path,
    user_name: str,
    *,
    batch_size: int = 1000,
    progress: Callable[[int, int], None] | None = None,
) -> IngestResult:
    """Import listens/<year>/<month>.jsonl files from a ListenBrainz export archive."""
    total = IngestResult()
    with zipfile.ZipFile(zip_path) as archive:
        names = sorted(
            name
            for name in archive.namelist()
            if name.startswith("listens/") and name.endswith(".jsonl")
        )
        if not names:
            raise ListenBrainzError(
                "The ListenBrainz export archive does not contain listens/*.jsonl files."
            )

        batch = []
        for name in names:
            with archive.open(name) as handle:
                for raw_line in handle:
                    line = raw_line.decode("utf-8", "replace").strip()
                    if not line:
                        continue
                    try:
                        raw = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(raw, dict):
                        continue
                    payload = parse_listen(raw)
                    if payload is None:
                        continue
                    batch.append(payload)
                    if len(batch) >= batch_size:
                        total.merge(
                            insert_scrobbles(
                                session, user_name, batch, source="listenbrainz_export"
                            )
                        )
                        session.commit()
                        batch.clear()
                        if progress is not None:
                            progress(total.received, total.inserted)

        if batch:
            total.merge(insert_scrobbles(session, user_name, batch, source="listenbrainz_export"))
            session.commit()
            if progress is not None:
                progress(total.received, total.inserted)

    return total


def export_listenbrainz(
    session: Session,
    client: ListenBrainzClient,
    user_name: str,
    *,
    export_id: int | None = None,
    fresh: bool = False,
    workdir: Path,
    poll_seconds: float = 30.0,
    max_poll_seconds: float = 120.0,
    sleep: Callable[[float], None] = time.sleep,
    rng: random.Random | None = None,
    now: datetime | None = None,
    progress: Callable[[str], None] | None = None,
) -> ExportResult:
    """Request (or reuse) a ListenBrainz full-history export, wait, download and import it."""
    now = now or datetime.now(UTC)
    rng = rng or random.Random()

    if export_id is not None:
        export = client.get_export(export_id)
        action = "provided"
    else:
        export, action = _select_export(client, now, fresh=fresh)

    current_id = int(export["export_id"])
    status = str(export.get("status", ""))
    delay = max(poll_seconds, 0.0)

    while status != "completed":
        if status == "failed":
            raise ListenBrainzError(f"ListenBrainz export #{current_id} failed.")
        if status not in ("waiting", "in_progress"):
            raise ListenBrainzError(f"Unexpected ListenBrainz export status: {status!r}")
        if progress is not None:
            progress(f"Export #{current_id} is {status}; waiting {delay:.0f}s...")
        jitter = rng.uniform(0.0, min(5.0, delay * 0.1)) if delay > 0 else 0.0
        sleep(delay + jitter)
        export = client.get_export(current_id)
        status = str(export.get("status", ""))
        delay = min(max(delay * 2.0, poll_seconds), max_poll_seconds)

    workdir.mkdir(parents=True, exist_ok=True)
    archive_path = workdir / f"listenbrainz-export-{current_id}.zip"
    if not (archive_path.exists() and archive_path.stat().st_size > 0):
        if progress is not None:
            progress(f"Downloading export #{current_id} to {archive_path}...")
        client.download_export(current_id, archive_path)

    ingest = import_export_zip(
        session,
        archive_path,
        user_name,
        progress=(
            (
                lambda received, inserted: progress(
                    f"Imported {inserted:,} / {received:,} listens..."
                )
            )
            if progress is not None
            else None
        ),
    )

    newest = session.scalar(
        select(func.max(Scrobble.listened_at)).where(Scrobble.user_name == user_name)
    )
    state = session.get(SyncState, user_name)
    if state is None:
        state = SyncState(user_name=user_name)
        session.add(state)
    state.last_listened_at = _latest(state.last_listened_at, newest)
    state.last_synced_at = now
    state.last_source = "listenbrainz_export"
    session.commit()

    return ExportResult(
        export_id=current_id,
        status=status,
        action=action,
        archive_path=archive_path,
        ingest=ingest,
        newest_listened_at=newest,
    )
