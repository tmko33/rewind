from __future__ import annotations

import json
import sys
from datetime import UTC, date, datetime
from pathlib import Path

import typer

from app.config import PROJECT_ROOT, get_settings
from app.db import session_scope
from app.services.cards import render_cards
from app.services.demo import seed_demo as run_seed_demo
from app.services.enrich import (
    DeezerDurationClient,
    ITunesDurationClient,
    ITunesGenreFallback,
    MusicBrainzClient,
    enrich_durations,
    enrich_genres,
)
from app.services.export import export_listenbrainz
from app.services.images import (
    ImageFetcher,
    attach_images,
    backfill_album_metadata_from_zip,
    fetch_album_covers,
    fetch_artist_images,
    image_data_uris,
    optimize_cached_images,
    sync_media_blobs,
)
from app.services.stats import get_dashboard_stats, refresh_stats_cache, stats_to_dict
from app.services.sync import import_lastfm_csv, sync_listenbrainz
from app.sources.listenbrainz import ListenBrainzClient, ListenBrainzError

# Windows consoles often use cp1252; never crash on a stray arrow or emoji in user data.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(errors="replace")
        except (OSError, ValueError):
            pass

app = typer.Typer(
    no_args_is_help=True,
    add_completion=False,
    help="Rewind - self-hosted listening history dashboard.",
)


def _resolve_user(user: str | None) -> str:
    return (user or get_settings().rewind_user).strip()


def _fail(error: Exception) -> None:
    typer.echo(f"Error: {error}", err=True)
    raise typer.Exit(code=1)


@app.command("init-db")
def init_db_command() -> None:
    """Create or upgrade database tables using Alembic."""
    from alembic.config import Config

    from alembic import command

    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
    command.upgrade(config, "head")
    typer.echo("Database is up to date.")


@app.command("export")
def export_command(
    user: str | None = typer.Option(
        None, "--user", "-u", help="ListenBrainz username (default: REWIND_USER)."
    ),
    fresh: bool = typer.Option(
        False, "--fresh", help="Request a new export instead of reusing a completed one."
    ),
    export_id: int | None = typer.Option(
        None, "--export-id", help="Resume polling a specific export id."
    ),
) -> None:
    """Import full history through the ListenBrainz Export API (requires LISTENBRAINZ_TOKEN)."""
    settings = get_settings()
    user_name = _resolve_user(user)
    if not settings.listenbrainz_token:
        _fail(
            ListenBrainzError(
                "LISTENBRAINZ_TOKEN is not set. Create a token at "
                "https://listenbrainz.org/settings/ and put it in .env as LISTENBRAINZ_TOKEN=..."
            )
        )
    try:
        with ListenBrainzClient(
            settings.listenbrainz_base_url,
            settings.user_agent,
            token=settings.listenbrainz_token,
            timeout=settings.request_timeout_seconds,
            page_size=settings.listenbrainz_page_size,
            request_sleep=settings.listenbrainz_request_sleep,
        ) as client:
            with session_scope() as session:
                result = export_listenbrainz(
                    session,
                    client,
                    user_name,
                    export_id=export_id,
                    fresh=fresh,
                    workdir=settings.export_dir,
                    poll_seconds=settings.listenbrainz_export_poll_seconds,
                    max_poll_seconds=settings.listenbrainz_export_max_poll_seconds,
                    progress=typer.echo,
                )
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        _fail(exc)
        return

    typer.echo(
        f"Export #{result.export_id} ({result.action}): {result.ingest.inserted:,} new listens "
        f"({result.ingest.skipped:,} skipped) from {result.archive_path}."
    )


@app.command("sync")
def sync_command(
    user: str | None = typer.Option(
        None, "--user", "-u", help="ListenBrainz username (default: REWIND_USER)."
    ),
    max_pages: int | None = typer.Option(
        None, "--max-pages", help="Maximum pages of 1000 listens to fetch (default: 10)."
    ),
) -> None:
    """Incrementally sync recent listens from ListenBrainz (public profiles need no token)."""
    settings = get_settings()
    user_name = _resolve_user(user)
    pages_limit = max_pages or settings.listenbrainz_sync_max_pages
    if pages_limit < 1:
        _fail(ValueError("--max-pages must be at least 1"))
    try:
        with ListenBrainzClient(
            settings.listenbrainz_base_url,
            settings.user_agent,
            timeout=settings.request_timeout_seconds,
            page_size=settings.listenbrainz_page_size,
            request_sleep=settings.listenbrainz_request_sleep,
        ) as client:
            with session_scope() as session:
                result = sync_listenbrainz(
                    session,
                    client,
                    user_name,
                    max_pages=pages_limit,
                    progress=lambda page, fetched, inserted: typer.echo(
                        f"  page {page}: {fetched:,} fetched, {inserted:,} new"
                    ),
                )
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        _fail(exc)
        return

    typer.echo(
        f"Synced {result.fetched:,} listens in {result.pages} page(s): "
        f"{result.inserted:,} new, {result.skipped:,} skipped."
    )
    if result.truncated:
        typer.echo(
            "Warning: reached --max-pages before catching up. For a large gap run "
            "`rewind export` (needs LISTENBRAINZ_TOKEN) or raise --max-pages.",
            err=True,
        )
    if result.pages == 0:
        typer.echo(
            "No listens returned. Check REWIND_USER and that your ListenBrainz profile is public.",
            err=True,
        )


@app.command("import-lastfm")
def import_lastfm_command(
    path: Path = typer.Argument(
        ..., exists=True, dir_okay=False, readable=True, help="Last.fm CSV export file."
    ),
    user: str | None = typer.Option(
        None, "--user", "-u", help="Username to store the listens under (default: REWIND_USER)."
    ),
) -> None:
    """Backfill listens from a Last.fm CSV export."""
    user_name = _resolve_user(user)

    def progress(received: int, inserted: int) -> None:
        if received and received % 5000 < 1000:
            typer.echo(f"  read {received:,} rows, {inserted:,} new")

    try:
        with session_scope() as session:
            result = import_lastfm_csv(session, path, user_name, progress=progress)
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        _fail(exc)
        return

    typer.echo(
        f"Imported {result.inserted:,} new listens ({result.skipped:,} skipped, "
        f"{result.received:,} rows read) from {path}."
    )


@app.command("enrich")
def enrich_command(
    user: str | None = typer.Option(None, "--user", "-u", help="Username (default: REWIND_USER)."),
    genres: bool = typer.Option(True, "--genres/--no-genres", help="Enrich artist genres."),
    durations: bool = typer.Option(
        True,
        "--durations/--no-durations",
        help="Resolve exact track durations (MusicBrainz, Deezer, iTunes).",
    ),
    genres_limit: int | None = typer.Option(
        None, "--genres-limit", help="Top artists to consider (default: 150)."
    ),
    durations_limit: int | None = typer.Option(
        None,
        "--durations-limit",
        help="Maximum unresolved tracks to resolve in this run (default: 300).",
    ),
    all_durations: bool = typer.Option(
        False,
        "--all-durations",
        help="Backfill every track missing an exact duration (ignores --durations-limit).",
    ),
    retry_unresolved: bool = typer.Option(
        False,
        "--retry-unresolved",
        help="Retry tracks checked earlier without an exact duration.",
    ),
    mb_search: bool = typer.Option(
        True,
        "--mb-search/--no-mb-search",
        help="With --retry-unresolved, search MusicBrainz for tracks without a recording MBID.",
    ),
    force: bool = typer.Option(False, "--force", help="Refetch values that are already cached."),
    retry_empty: bool = typer.Option(
        False, "--retry-empty", help="Retry artists whose previous lookup returned no genres."
    ),
) -> None:
    """Enrich genres (MusicBrainz) and exact track durations (MusicBrainz -> Deezer -> iTunes)."""
    settings = get_settings()
    user_name = _resolve_user(user)

    def genre_progress(done: int, total: int, name: str) -> None:
        if done == total or done % 10 == 0:
            typer.echo(f"  genres {done}/{total}: {name}")

    def duration_progress(done: int, total: int, name: str) -> None:
        if done == total or done % 10 == 0:
            typer.echo(f"  durations {done}/{total}: {name}")

    genre_fallback = (
        ITunesGenreFallback(
            settings.user_agent,
            timeout=settings.request_timeout_seconds,
            sleep_seconds=settings.itunes_sleep_seconds,
        )
        if genres
        else None
    )
    deezer_client = (
        DeezerDurationClient(
            user_agent=settings.user_agent,
            timeout=settings.request_timeout_seconds,
            sleep_seconds=settings.deezer_sleep_seconds,
        )
        if durations
        else None
    )
    itunes_client = (
        ITunesDurationClient(
            user_agent=settings.user_agent,
            timeout=settings.request_timeout_seconds,
            sleep_seconds=settings.itunes_sleep_seconds,
        )
        if durations
        else None
    )
    try:
        with MusicBrainzClient(
            settings.musicbrainz_base_url,
            settings.user_agent,
            timeout=settings.request_timeout_seconds,
            sleep_seconds=settings.musicbrainz_sleep_seconds,
        ) as client:
            with session_scope() as session:
                if genres:
                    total = genres_limit or settings.top_artists_genre_limit
                    per_year = settings.top_artists_per_year_limit
                    typer.echo(
                        f"Enriching genres for up to {total} artists overall "
                        f"+ top {per_year} of each year..."
                    )
                    genre_result = enrich_genres(
                        session,
                        user_name,
                        client,
                        limit=total,
                        per_year_limit=per_year,
                        tz=settings.timezone,
                        force=force,
                        retry_empty=retry_empty,
                        genre_fallback=genre_fallback,
                        progress=genre_progress,
                    )
                    typer.echo(
                        f"Genres: {genre_result.updated} updated, "
                        f"{genre_result.skipped_cached} cached, "
                        f"{genre_result.without_mbid} without MBID, "
                        f"{genre_result.no_genres} without genres, "
                        f"{genre_result.failed} failed."
                    )
                if durations:
                    batch_limit = (
                        None
                        if all_durations
                        else (durations_limit or settings.duration_batch_limit)
                    )
                    scope = (
                        "all tracks missing an exact length"
                        if batch_limit is None
                        else f"up to {batch_limit} tracks missing an exact length"
                    )
                    typer.echo(f"Enriching durations for {scope}...")
                    duration_result = enrich_durations(
                        session,
                        user_name,
                        client,
                        deezer=deezer_client,
                        itunes=itunes_client,
                        limit=batch_limit,
                        musicbrainz_limit=settings.top_tracks_duration_limit,
                        force=force,
                        retry_unresolved=retry_unresolved,
                        mb_search=mb_search,
                        progress=duration_progress,
                    )
                    typer.echo(
                        f"Durations: {duration_result.updated} updated "
                        f"(MusicBrainz {duration_result.from_musicbrainz}, "
                        f"Deezer {duration_result.from_deezer}, "
                        f"iTunes {duration_result.from_itunes}), "
                        f"{duration_result.unresolved} without match, "
                        f"{duration_result.failed} failed, "
                        f"{duration_result.skipped_cached} cached."
                    )
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        _fail(exc)
    finally:
        if genre_fallback is not None:
            genre_fallback.close()
        if deezer_client is not None:
            deezer_client.close()
        if itunes_client is not None:
            itunes_client.close()


@app.command("images")
def images_command(
    user: str | None = typer.Option(None, "--user", "-u", help="Username (default: REWIND_USER)."),
    artists_limit: int = typer.Option(
        12, "--artists-limit", help="Top artists overall to fetch photos for."
    ),
    per_year_limit: int = typer.Option(
        10, "--per-year-limit", help="Top artists of each year to fetch photos for."
    ),
    albums_limit: int = typer.Option(24, "--albums-limit", help="Top albums to fetch covers for."),
    force: bool = typer.Option(False, "--force", help="Refetch images that are already cached."),
    optimize: bool = typer.Option(
        False, "--optimize", help="Re-encode large cached JPEGs in place before syncing blobs."
    ),
) -> None:
    """Download artist photos and album covers into the local media cache (data/images)."""
    settings = get_settings()
    user_name = _resolve_user(user)

    def artist_progress(done: int, total: int, name: str) -> None:
        if done == total or done % 5 == 0:
            typer.echo(f"  artists {done}/{total}: {name}")

    def album_progress(done: int, total: int, name: str) -> None:
        if done == total or done % 5 == 0:
            typer.echo(f"  albums {done}/{total}: {name}")

    fetcher = ImageFetcher(
        settings.user_agent,
        timeout=settings.request_timeout_seconds,
        deezer_sleep=settings.deezer_sleep_seconds,
        itunes_sleep=settings.itunes_sleep_seconds,
    )
    try:
        with session_scope() as session:
            export_zips = (
                sorted(
                    settings.export_dir.glob("listenbrainz-export-*.zip"),
                    key=lambda path: path.stat().st_mtime,
                    reverse=True,
                )
                if settings.export_dir.exists()
                else []
            )
            if export_zips:
                typer.echo(f"Reading cover metadata from {export_zips[0].name}...")
                changed = backfill_album_metadata_from_zip(session, export_zips[0])
                typer.echo(f"  album metadata rows touched: {changed}")
            else:
                typer.echo(
                    "No ListenBrainz export ZIP found in data/exports; "
                    "covers will use Deezer/iTunes fallbacks."
                )

            typer.echo(
                f"Fetching artist photos (top {artists_limit} overall "
                f"+ top {per_year_limit} per year)..."
            )
            artist_result = fetch_artist_images(
                session,
                user_name,
                fetcher,
                settings,
                limit=artists_limit,
                per_year_limit=per_year_limit,
                force=force,
                progress=artist_progress,
            )
            typer.echo(
                f"Artists: {artist_result.downloaded} downloaded, "
                f"{artist_result.skipped_cached} cached, "
                f"{artist_result.missing} without photo, {artist_result.failed} failed."
            )

            typer.echo(
                f"Fetching album covers (top {albums_limit} overall, "
                f"top {per_year_limit}/year and top tracks' albums)..."
            )
            album_result = fetch_album_covers(
                session,
                user_name,
                fetcher,
                settings,
                limit=albums_limit,
                per_year_limit=per_year_limit,
                force=force,
                progress=album_progress,
            )
            typer.echo(
                f"Albums: {album_result.downloaded} downloaded, "
                f"{album_result.skipped_cached} cached, "
                f"{album_result.missing} without cover, {album_result.failed} failed."
            )

            if optimize:
                optimize_result = optimize_cached_images(session, settings.images_dir)
                typer.echo(
                    f"Optimize: {optimize_result.optimized} re-encoded "
                    f"({optimize_result.saved_bytes / 1024 / 1024:.1f} MB saved), "
                    f"{optimize_result.unchanged} unchanged, {optimize_result.missing} missing, "
                    f"{optimize_result.failed} failed."
                )

            blob_result = sync_media_blobs(session, settings.images_dir)
            typer.echo(
                f"Media storage: {blob_result.uploaded} uploaded to database, "
                f"{blob_result.unchanged} unchanged, "
                f"{blob_result.missing_files} missing locally."
            )
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        _fail(exc)
    finally:
        fetcher.close()


@app.command("refresh")
def refresh_command(
    user: str | None = typer.Option(None, "--user", "-u", help="Username (default: REWIND_USER)."),
    full_export: bool = typer.Option(
        False,
        "--full-export",
        help=(
            "Import full history via the ListenBrainz Export API first (needs LISTENBRAINZ_TOKEN)."
        ),
    ),
    all_durations: bool = typer.Option(
        False,
        "--all-durations",
        help="Backfill every track missing an exact duration (ignores the batch limit).",
    ),
    durations_limit: int | None = typer.Option(
        None, "--durations-limit", help="Maximum unresolved durations to resolve (default: 300)."
    ),
    max_pages: int | None = typer.Option(
        None,
        "--max-pages",
        help="Maximum pages of 1000 listens for incremental sync (default: 10).",
    ),
    skip_sync: bool = typer.Option(False, "--skip-sync", help="Skip incremental sync."),
    skip_enrich: bool = typer.Option(
        False, "--skip-enrich", help="Skip genre and duration enrichment."
    ),
    skip_images: bool = typer.Option(
        False, "--skip-images", help="Skip artist/album image refresh."
    ),
    retry_empty: bool = typer.Option(
        True,
        "--retry-empty/--no-retry-empty",
        help="Retry artists whose previous genre lookup returned no genres.",
    ),
) -> None:
    """Export/sync, enrich genres and durations, and refresh images in one command (cron/CI)."""
    settings = get_settings()
    user_name = _resolve_user(user)
    failures = 0

    if full_export:
        typer.echo("Exporting full history from ListenBrainz...")
        if not settings.listenbrainz_token:
            typer.echo("Error: --full-export needs LISTENBRAINZ_TOKEN.", err=True)
            raise typer.Exit(code=1)
        try:
            with ListenBrainzClient(
                settings.listenbrainz_base_url,
                settings.user_agent,
                token=settings.listenbrainz_token,
                timeout=settings.request_timeout_seconds,
                page_size=settings.listenbrainz_page_size,
                request_sleep=settings.listenbrainz_request_sleep,
            ) as client:
                with session_scope() as session:
                    export_result = export_listenbrainz(
                        session,
                        client,
                        user_name,
                        workdir=settings.export_dir,
                        poll_seconds=settings.listenbrainz_export_poll_seconds,
                        max_poll_seconds=settings.listenbrainz_export_max_poll_seconds,
                        progress=typer.echo,
                    )
            typer.echo(
                f"Export #{export_result.export_id} ({export_result.action}): "
                f"{export_result.ingest.inserted:,} new, {export_result.ingest.skipped:,} skipped."
            )
        except Exception as exc:  # noqa: BLE001 - continue with the remaining steps
            typer.echo(f"Export failed: {exc}", err=True)
            failures += 1

    if not skip_sync:
        typer.echo("Syncing recent listens...")
        pages_limit = max_pages or settings.listenbrainz_sync_max_pages
        if pages_limit < 1:
            typer.echo("Error: --max-pages must be at least 1", err=True)
            failures += 1
        else:
            try:
                with ListenBrainzClient(
                    settings.listenbrainz_base_url,
                    settings.user_agent,
                    timeout=settings.request_timeout_seconds,
                    page_size=settings.listenbrainz_page_size,
                    request_sleep=settings.listenbrainz_request_sleep,
                ) as client:
                    with session_scope() as session:
                        sync_result = sync_listenbrainz(
                            session,
                            client,
                            user_name,
                            max_pages=pages_limit,
                            progress=lambda page, fetched, inserted: typer.echo(
                                f"  sync page {page}: {fetched:,} fetched, {inserted:,} new"
                            ),
                        )
                typer.echo(
                    f"Synced {sync_result.fetched:,} listens in {sync_result.pages} page(s): "
                    f"{sync_result.inserted:,} new, {sync_result.skipped:,} skipped."
                )
                if sync_result.truncated:
                    typer.echo(
                        "Warning: reached --max-pages before catching up; use export or raise it.",
                        err=True,
                    )
            except Exception as exc:  # noqa: BLE001
                typer.echo(f"Sync failed: {exc}", err=True)
                failures += 1

    if not skip_enrich:
        typer.echo("Enriching genres and durations...")
        genre_fallback = ITunesGenreFallback(
            settings.user_agent,
            timeout=settings.request_timeout_seconds,
            sleep_seconds=settings.itunes_sleep_seconds,
        )
        deezer_client = DeezerDurationClient(
            user_agent=settings.user_agent,
            timeout=settings.request_timeout_seconds,
            sleep_seconds=settings.deezer_sleep_seconds,
        )
        itunes_client = ITunesDurationClient(
            user_agent=settings.user_agent,
            timeout=settings.request_timeout_seconds,
            sleep_seconds=settings.itunes_sleep_seconds,
        )
        try:
            with MusicBrainzClient(
                settings.musicbrainz_base_url,
                settings.user_agent,
                timeout=settings.request_timeout_seconds,
                sleep_seconds=settings.musicbrainz_sleep_seconds,
            ) as client:
                with session_scope() as session:
                    genre_result = enrich_genres(
                        session,
                        user_name,
                        client,
                        limit=settings.top_artists_genre_limit,
                        per_year_limit=settings.top_artists_per_year_limit,
                        tz=settings.timezone,
                        retry_empty=retry_empty,
                        genre_fallback=genre_fallback,
                    )
                    typer.echo(
                        f"Genres: {genre_result.updated} updated, "
                        f"{genre_result.skipped_cached} cached, "
                        f"{genre_result.no_genres} without genres, "
                        f"{genre_result.failed} failed."
                    )
                    batch_limit = (
                        None
                        if all_durations
                        else (durations_limit or settings.duration_batch_limit)
                    )
                    duration_result = enrich_durations(
                        session,
                        user_name,
                        client,
                        deezer=deezer_client,
                        itunes=itunes_client,
                        limit=batch_limit,
                        musicbrainz_limit=settings.top_tracks_duration_limit,
                    )
                    typer.echo(
                        f"Durations: {duration_result.updated} updated "
                        f"(MusicBrainz {duration_result.from_musicbrainz}, "
                        f"Deezer {duration_result.from_deezer}, "
                        f"iTunes {duration_result.from_itunes}), "
                        f"{duration_result.unresolved} without match, "
                        f"{duration_result.failed} failed, "
                        f"{duration_result.skipped_cached} cached."
                    )
        except Exception as exc:  # noqa: BLE001
            typer.echo(f"Enrich failed: {exc}", err=True)
            failures += 1
        finally:
            genre_fallback.close()
            deezer_client.close()
            itunes_client.close()

    if not skip_images:
        typer.echo("Refreshing artist photos and album covers...")
        fetcher = ImageFetcher(
            settings.user_agent,
            timeout=settings.request_timeout_seconds,
            deezer_sleep=settings.deezer_sleep_seconds,
            itunes_sleep=settings.itunes_sleep_seconds,
        )
        try:
            with session_scope() as session:
                export_zips = (
                    sorted(
                        settings.export_dir.glob("listenbrainz-export-*.zip"),
                        key=lambda path: path.stat().st_mtime,
                        reverse=True,
                    )
                    if settings.export_dir.exists()
                    else []
                )
                if export_zips:
                    backfill_album_metadata_from_zip(session, export_zips[0])
                artist_result = fetch_artist_images(
                    session,
                    user_name,
                    fetcher,
                    settings,
                    limit=12,
                    per_year_limit=10,
                )
                album_result = fetch_album_covers(
                    session,
                    user_name,
                    fetcher,
                    settings,
                    limit=24,
                    per_year_limit=10,
                )
                blob_result = sync_media_blobs(session, settings.images_dir)
            typer.echo(
                f"Artists: {artist_result.downloaded} downloaded, "
                f"{artist_result.skipped_cached} cached, {artist_result.missing} without photo, "
                f"{artist_result.failed} failed. Albums: {album_result.downloaded} downloaded, "
                f"{album_result.skipped_cached} cached, {album_result.missing} without cover, "
                f"{album_result.failed} failed. Media storage: {blob_result.uploaded} uploaded, "
                f"{blob_result.unchanged} unchanged, {blob_result.missing_files} missing locally."
            )
        except Exception as exc:  # noqa: BLE001
            typer.echo(f"Images failed: {exc}", err=True)
            failures += 1
        finally:
            fetcher.close()

    if not (skip_sync and skip_enrich and skip_images):
        typer.echo("Refreshing stats cache...")
        try:
            with session_scope() as session:
                cached_years = refresh_stats_cache(session, user_name, settings)
            typer.echo(f"Stats cache: {len(cached_years)} year(s) refreshed.")
        except Exception as exc:  # noqa: BLE001
            typer.echo(f"Stats cache failed: {exc}", err=True)
            failures += 1

    if failures:
        typer.echo(f"Refresh finished with {failures} failed step(s).", err=True)
        raise typer.Exit(code=1)
    typer.echo("Refresh complete.")


@app.command("stats")
def stats_command(
    year: int | None = typer.Option(None, "--year", "-y", help="Year to summarise."),
    user: str | None = typer.Option(None, "--user", "-u", help="Username (default: REWIND_USER)."),
    as_json: bool = typer.Option(False, "--json", help="Print the full stats payload as JSON."),
) -> None:
    """Print a summary of a year, or the full JSON payload."""
    settings = get_settings()
    user_name = _resolve_user(user)
    with session_scope() as session:
        stats = get_dashboard_stats(session, user_name, year, settings)

    if as_json:
        typer.echo(json.dumps(stats_to_dict(stats), ensure_ascii=False, indent=2))
        return

    if not stats.has_data:
        typer.echo(f"No data for {user_name} in {stats.year}.")
        return

    typer.echo(f"Rewind {stats.year} - {user_name}")
    typer.echo(f"  Scrobbles: {stats.total_scrobbles:,} across {stats.active_days} active days")
    typer.echo(
        f"  Listening time: {stats.listening_time_ms / 3_600_000:,.1f} h "
        f"(exact for {stats.duration_coverage * 100:.1f}% of scrobbles)"
    )
    if stats.top_artist:
        typer.echo(f"  Top artist: {stats.top_artist.name} ({stats.top_artist.plays} plays)")
    if stats.top_track:
        typer.echo(
            f"  Top track: {stats.top_track.track} - {stats.top_track.artist} "
            f"({stats.top_track.plays} plays)"
        )
    typer.echo(f"  Top genre: {stats.top_genre or '-'}")
    typer.echo(
        f"  Longest streak: {stats.longest_streak} days - "
        f"Longest session: {stats.longest_session_minutes} min"
    )


@app.command("seed-demo")
def seed_demo_command(
    user: str = typer.Option("demo", "--user", "-u", help="Demo username."),
    reset: bool = typer.Option(
        False, "--reset", help="Delete existing scrobbles for this user before seeding."
    ),
    years: int = typer.Option(2, "--years", help="How many years of history to generate."),
) -> None:
    """Generate deterministic synthetic scrobbles to explore the dashboard."""
    if years < 1 or years > 10:
        _fail(ValueError("--years must be between 1 and 10"))
        return
    settings = get_settings()
    tz = settings.timezone
    today = datetime.now(tz).date()
    start = date(today.year - (years - 1), 1, 1)
    try:
        with session_scope() as session:
            inserted = run_seed_demo(
                session,
                user,
                reset=reset,
                start_date=start,
                end_date=today,
                tz=tz,
                now=datetime.now(UTC),
            )
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        _fail(exc)
        return

    typer.echo(f"Seeded {inserted:,} demo scrobbles for '{user}' ({start} to {today}).")
    typer.echo("Set REWIND_USER=demo in .env, run `rewind serve`, and open http://127.0.0.1:8000")


@app.command("cards")
def cards_command(
    year: int | None = typer.Option(None, "--year", "-y", help="Year to render."),
    user: str | None = typer.Option(None, "--user", "-u", help="Username (default: REWIND_USER)."),
    out: Path | None = typer.Option(
        None, "--out", "-o", help="Output directory (default: ./cards)."
    ),
    templates: str | None = typer.Option(
        None,
        "--templates",
        help=(
            "Comma-separated: summary, summary_square, top_artists, top_tracks, top_albums, "
            "genres, listening_clock, year_in_numbers, og."
        ),
    ),
) -> None:
    """Render share cards as PNG files with Playwright."""
    settings = get_settings()
    user_name = _resolve_user(user)
    with session_scope() as session:
        stats = get_dashboard_stats(session, user_name, year, settings)
        attach_images(session, stats, settings)
        card_images = image_data_uris(session, stats, settings)
    if not stats.has_data:
        typer.echo(f"No data for {user_name} in {stats.year}; nothing to render.")
        raise typer.Exit(code=1)

    selected = (
        [name.strip() for name in templates.split(",") if name.strip()] if templates else None
    )
    output_dir = out or settings.cards_dir
    try:
        outputs = render_cards(stats, output_dir, templates=selected, images=card_images)
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        _fail(exc)
        return
    for path in outputs:
        typer.echo(f"Wrote {path}")


@app.command("serve")
def serve_command(
    host: str = typer.Option("127.0.0.1", "--host", help="Bind host."),
    port: int = typer.Option(8000, "--port", help="Bind port."),
    reload: bool = typer.Option(False, "--reload", help="Reload on code changes."),
) -> None:
    """Run the web dashboard with uvicorn."""
    import uvicorn

    uvicorn.run("app.main:app", host=host, port=port, reload=reload)


if __name__ == "__main__":
    app()
