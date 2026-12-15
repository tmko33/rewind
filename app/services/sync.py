from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.orm import Session

from app.models import SyncState
from app.services.ingest import IngestResult, ensure_utc, insert_scrobbles
from app.sources.lastfm_csv import parse_lastfm_csv
from app.sources.listenbrainz import ListenBrainzClient


@dataclass(slots=True)
class SyncResult:
    fetched: int = 0
    inserted: int = 0
    skipped: int = 0
    pages: int = 0
    newest_listened_at: datetime | None = None
    reached_previous_sync: bool = False
    truncated: bool = False


def _get_or_create_state(session: Session, user_name: str) -> SyncState:
    state = session.get(SyncState, user_name)
    if state is None:
        state = SyncState(user_name=user_name)
        session.add(state)
    return state


def _latest(datetime_a: datetime | None, datetime_b: datetime | None) -> datetime | None:
    if datetime_a is None:
        return datetime_b
    if datetime_b is None:
        return datetime_a
    return max(ensure_utc(datetime_a), ensure_utc(datetime_b))


def sync_listenbrainz(
    session: Session,
    client: ListenBrainzClient,
    user_name: str,
    *,
    max_pages: int = 10,
    now: datetime | None = None,
    progress: Callable[[int, int, int], None] | None = None,
) -> SyncResult:
    """Incrementally sync recent listens using the public listens endpoint.

    It walks backwards from the newest listen and stops as soon as it reaches the
    last timestamp stored in sync_state. Full history should be imported with the
    Export API first (see app.services.export).
    """
    state = _get_or_create_state(session, user_name)
    last_ts: int | None = None
    if state.last_listened_at is not None:
        last_ts = int(ensure_utc(state.last_listened_at).timestamp())

    result = SyncResult()
    now = now or datetime.now(UTC)

    for page in client.iter_listen_pages(user_name, max_pages=max_pages):
        result.pages += 1
        result.fetched += len(page)
        if not page:
            continue

        page_newest = max(ensure_utc(item.listened_at) for item in page)
        result.newest_listened_at = _latest(result.newest_listened_at, page_newest)

        if last_ts is not None:
            new_payloads = [
                item for item in page if int(ensure_utc(item.listened_at).timestamp()) > last_ts
            ]
            filtered_out = len(page) - len(new_payloads)
            if filtered_out:
                result.reached_previous_sync = True
            batch = (
                insert_scrobbles(session, user_name, new_payloads, source="listenbrainz")
                if new_payloads
                else IngestResult()
            )
            result.inserted += batch.inserted
            result.skipped += batch.skipped + filtered_out
        else:
            batch = insert_scrobbles(session, user_name, page, source="listenbrainz")
            result.inserted += batch.inserted
            result.skipped += batch.skipped

        state.last_listened_at = _latest(state.last_listened_at, page_newest)
        state.last_synced_at = now
        state.last_source = "listenbrainz"
        session.commit()

        if progress is not None:
            progress(result.pages, result.fetched, result.inserted)

        if result.reached_previous_sync:
            break

    if result.pages >= max_pages and not result.reached_previous_sync:
        result.truncated = True

    state.last_synced_at = now
    session.commit()
    return result


def import_lastfm_csv(
    session: Session,
    path: Path,
    user_name: str,
    *,
    batch_size: int = 1000,
    now: datetime | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> IngestResult:
    """Import a Last.fm CSV export as a backfill source."""
    state = _get_or_create_state(session, user_name)
    now = now or datetime.now(UTC)
    total = IngestResult()
    batch = []
    newest: datetime | None = None

    def flush() -> None:
        nonlocal total
        if not batch:
            return
        result = insert_scrobbles(session, user_name, batch, source="lastfm_csv")
        total.merge(result)
        for payload in batch:
            nonlocal newest
            newest = _latest(newest, payload.listened_at)
        batch.clear()
        state.last_listened_at = _latest(state.last_listened_at, newest)
        state.last_synced_at = now
        state.last_source = "lastfm_csv"
        session.commit()
        if progress is not None:
            progress(total.received, total.inserted)

    for payload in parse_lastfm_csv(path):
        batch.append(payload)
        if len(batch) >= batch_size:
            flush()
    flush()

    state.last_synced_at = now
    session.commit()
    return total
