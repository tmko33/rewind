# Rewind

**Your listening year, self-hosted.** A Wrapped-style dashboard built from your ListenBrainz history, enriched with MusicBrainz, with shareable cards — wrapped in a Persona 3 Reload-inspired interface (cobalt blue, cyan, sharp diagonals, condensed italic type) for a personal fan project.

<p>
  <img src="docs/dashboard.png" alt="Rewind dashboard" width="760">
  <img src="docs/card-summary.png" alt="Rewind summary card" width="200">
</p>

<p>
  <img src="docs/card-og.png" alt="Rewind Open Graph card" width="420">
  <img src="docs/card-top-artists.png" alt="Rewind top artists card" width="140">
  <img src="docs/card-genres.png" alt="Rewind genres card" width="140">
</p>

## Why ListenBrainz?

Since December 2026, reading from the Last.fm API requires a Last.fm Pro subscription; only scrobbling stays free. Rewind is built on open data instead:

- **ListenBrainz** is the source of truth for listens. It has a free API, and its official [Export API](https://listenbrainz.readthedocs.io/en/latest/users/api/export.html) gives you your full history as a ZIP of JSONL files.
- **MusicBrainz** enriches artists with genres and recordings with exact durations (1 request/second, cached locally).
- You can also backfill from a **Last.fm CSV export**; deduplication works across sources.

Rewind reads recent listens without a token for public ListenBrainz profiles. Only the full-history export needs a ListenBrainz user token.

## Features

- Full-history import through the ListenBrainz Export API: reuse a completed archive, resume a pending job, poll, download, import.
- Incremental sync through the listens endpoint, stopping at the last known timestamp.
- Last.fm CSV backfill (header-based or positional exports).
- Year dashboard: totals, top artists/albums/tracks, monthly chart, genre map, streaks, sessions, new-artist discoveries, artist of the month, and superlatives.
- **Listening clock**: clear hourly bar chart plus a weekday breakdown, with a plain-language peak sentence ("You press play most on Sat around 20:00").
- **Persona 3 Reload-inspired interface**: cobalt/cyan palette, angular cut panels, condensed italic display type, the key art as hero, and playfully skewed accents. No blurry gradient soup.
- MusicBrainz enrichment: genres for the top 150 artists and exact durations for the top 300 tracks. Remaining tracks use an estimated default duration that is clearly labelled.
- Share cards rendered to PNG with Playwright: 1080×1920 story cards and a 1200×630 Open Graph card, using the same P3R-inspired visual language.
- HTMX year switching with partial swaps; Chart.js charts; JSON stats endpoint.
- Postgres + Alembic, CLI, Docker Compose, pytest suite and GitHub Actions.

## Stack

FastAPI · Jinja2 + HTMX · Chart.js · SQLAlchemy 2 · PostgreSQL · Alembic · Playwright · Typer · httpx · pytest · ruff

## Architecture

```mermaid
flowchart LR
    LB[ListenBrainz API<br/>Export ZIP + listens] --> SYNC[Sync + CSV import<br/>dedupe by fingerprint]
    CSV[Last.fm CSV export] --> SYNC
    SYNC --> DB[(PostgreSQL<br/>scrobbles / artists / tracks / sync_state)]
    MB[MusicBrainz API<br/>genres + durations] --> ENRICH[Enrichment<br/>1 req/s + cache]
    ENRICH --> DB
    DB --> STATS[Stats service<br/>year, streaks, sessions, genres]
    STATS --> WEB[FastAPI + HTMX dashboard]
    STATS --> API[JSON stats API]
    STATS --> CARDS[Playwright share cards]
```

## Quick start with demo data

Requirements: Python 3.12+, Docker (for PostgreSQL).

```bash
cp .env.example .env
docker compose up -d --wait db

python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[dev]"

alembic upgrade head
rewind seed-demo --reset
rewind serve
```

Open <http://127.0.0.1:8000>. The default `.env` uses `REWIND_USER=demo`, so the seeded synthetic history shows up immediately. Switch years with the tabs: HTMX swaps the dashboard partial and updates the URL.

Prefer containers for everything?

```bash
docker compose up --build -d
docker compose exec app rewind seed-demo --reset
```

## Use your own ListenBrainz history

1. Create a ListenBrainz account and connect Last.fm under *Settings → Connect services*. ListenBrainz imports your history and keeps adding new scrobbles. Keep your profile public so Rewind can read recent listens without a token.
2. Set your username and timezone in `.env`:
   ```dotenv
   REWIND_USER=your_listenbrainz_username
   REWIND_TIMEZONE=Europe/Madrid
   ```
3. Create a ListenBrainz user token at <https://listenbrainz.org/settings/> and put it in `.env`:
   ```dotenv
   LISTENBRAINZ_TOKEN=...
   ```
   Never commit `.env`. The token is only used for full-history exports.
4. Import your data:
   ```bash
   rewind export     # full history via the Export API (polling can take a minute)
   rewind sync       # incremental: recent listens (no token needed for public profiles)
   rewind enrich     # MusicBrainz genres + durations (1 req/s, cached; can take minutes)
   ```
5. Explore:
   ```bash
   rewind stats --year 2026
   rewind serve
   ```
6. Render share cards:
   ```bash
   pip install -e ".[cards]"
   playwright install chromium
   rewind cards --year 2026
   ```
   Cards are written to `cards/rewind-<year>-<template>.png`.

`rewind export` reuses a completed, unexpired archive when one exists; use `--fresh` to request a new export or `--export-id N` to resume a specific job. The archive is streamed to `data/exports/`.

### Last.fm CSV backfill

Already have a Last.fm CSV export? Import it as a backfill source:

```bash
rewind import-lastfm export.csv --user your_listenbrainz_username
```

Supported inputs:

- Header-based CSV with `artist`, `track`/`title`/`song`/`name`, optional `album`, and `uts`/`timestamp`/`date`/`utc_time`/`time`.
- Positional `Artist,Album,Track,Timestamp` files (the `lastfm-to-csv` format).

Timestamps can be Unix seconds or milliseconds, ISO-8601, or formats such as `15 Jun 2007 22:30` (treated as UTC). Listens are deduplicated across sources.

## CLI

| Command | What it does |
|---|---|
| `rewind init-db` | Run Alembic migrations (`alembic upgrade head`). |
| `rewind export` | Full-history import through the ListenBrainz Export API (requires `LISTENBRAINZ_TOKEN`). |
| `rewind sync` | Incremental sync of recent listens; stops at the last stored timestamp. `--max-pages` caps a large gap. |
| `rewind import-lastfm FILE` | Import a Last.fm CSV export. |
| `rewind enrich` | Fetch MusicBrainz genres (top artists) and exact durations (top tracks). `--no-genres`, `--no-durations`, `--genres-limit`, `--durations-limit`, `--force`. |
| `rewind stats` | Print a year summary; `--json` prints the full stats payload. |
| `rewind seed-demo` | Deterministic synthetic history (2 years by default, `--years`, `--reset`). |
| `rewind cards` | Render PNG share cards with Playwright (`--year`, `--out`, `--templates`). |
| `rewind serve` | Start the web dashboard with uvicorn (`--host`, `--port`, `--reload`). |

Every command accepts `--user` where it makes sense; otherwise `REWIND_USER` is used.

## Configuration

| Variable | Default | Notes |
|---|---|---|
| `DATABASE_URL` | `postgresql+psycopg://rewind:rewind@localhost:5432/rewind` | SQLAlchemy URL. Tests use SQLite. |
| `REWIND_USER` | `demo` | Default username for CLI/web. |
| `REWIND_TIMEZONE` | `UTC` | IANA timezone used for year boundaries, days, streaks, and the heatmap. |
| `LISTENBRAINZ_TOKEN` | empty | Only needed for `rewind export`. Never commit it. |
| `LISTENBRAINZ_PAGE_SIZE` | `1000` | Max listens per incremental request (API max 1000). |
| `LISTENBRAINZ_SYNC_MAX_PAGES` | `10` | Safety cap for incremental sync; use `export` for big gaps. |
| `LISTENBRAINZ_EXPORT_POLL_SECONDS` | `30` | Initial export poll delay (API recommends ≥30s, then grows to 120s). |
| `MUSICBRAINZ_SLEEP_SECONDS` | `1.1` | MusicBrainz rate limit is 1 request/second. |
| `DEFAULT_TRACK_DURATION_MS` | `210000` | Fallback duration for tracks without exact metadata. |
| `TOP_ARTISTS_GENRE_LIMIT` | `150` | Top artists considered for genre enrichment. |
| `TOP_TRACKS_DURATION_LIMIT` | `300` | Top tracks considered for duration enrichment. |

Optional card extras are installed with `pip install -e ".[cards]"`.

## How the stats are computed

- **Year filter:** listens are stored in UTC and converted to `REWIND_TIMEZONE` before deciding whether they belong to the selected year, day, or hour. A listen at 02:00 UTC on Jan 1 belongs to the previous year in `America/Bogota`.
- **Listening time:** exact duration comes from ListenBrainz metadata (`duration_ms`) when present and from MusicBrainz for the top `TOP_TRACKS_DURATION_LIMIT` tracks. Anything else uses `DEFAULT_TRACK_DURATION_MS` and is reported as estimated. The dashboard shows how many scrobbles were estimated.
- **Sessions:** consecutive listens with a gap of more than 30 minutes start a new session. A session spans from the first listen to the end of its last track (exact or estimated duration).
- **Streaks:** consecutive local calendar days with at least one scrobble, computed within the selected year.
- **New artists:** artists whose first listen in your full history falls in the selected year. This is why the year-end view needs history from earlier years.
- **Genres:** MusicBrainz genres/tags for the top artists. Each play is split evenly across the artist's genres; coverage is the share of plays whose artist has genre data.
- **On repeat:** the most-played track in a single local day (ties go to the earliest day).
- **Top lists:** ranked by plays, ties broken alphabetically; the dashboard shows the top 10.

## HTTP endpoints

| Route | Description |
|---|---|
| `GET /` | Dashboard. With `HX-Request: true`, returns only the dashboard partial (used by the year tabs). `?year=YYYY` and `?user=name` are supported. |
| `GET /cards/{year}/{summary\|top_artists\|genres\|og}` | HTML preview of a share card (rendered PNGs come from `rewind cards`). |
| `GET /api/stats/{year}` | Full year stats as JSON. |
| `GET /healthz` | Health check. |

## GitHub Actions

- **`ci.yml`** runs on push/PR: installs the package, runs `ruff check` and `ruff format --check`, applies Alembic migrations to a Postgres service, seeds demo data and runs `rewind stats` against Postgres, then runs `pytest` with coverage.
- **`sync.yml`** runs nightly (and on manual dispatch). Configure:
  - secret `DATABASE_URL`: a hosted Postgres (Neon, Supabase, …). GitHub-hosted runners cannot reach `localhost`.
  - repository variable `REWIND_USER` and optionally `REWIND_TIMEZONE`.
  - optional secret `LISTENBRAINZ_TOKEN` and manual dispatch input `full_export=true` to run a full export before the incremental sync.
  - The workflow runs `rewind sync` and `rewind enrich`.

## Project structure

```text
app/
├── cli.py                 # Typer CLI
├── config.py              # pydantic-settings
├── db.py                  # engine, session helpers
├── models.py              # Scrobble, Artist, TrackMeta, SyncState
├── main.py                # FastAPI app factory + static mount
├── sources/
│   ├── listenbrainz.py    # listens client + Export API client + parser
│   └── lastfm_csv.py      # Last.fm CSV parser
├── services/
│   ├── ingest.py          # fingerprints, dedupe, upsert caches
│   ├── sync.py            # incremental sync + CSV import
│   ├── export.py          # export polling, download, ZIP import
│   ├── enrich.py          # MusicBrainz client + genres/durations
│   ├── stats.py           # pure year-stats computation + DB loaders
│   ├── demo.py            # deterministic synthetic data
│   └── cards.py           # Playwright card renderer
└── web/
    ├── routes.py          # dashboard, cards preview, API
    ├── filters.py         # Jinja filters
    ├── templates/         # base, dashboard partial, cards
    └── static/
        ├── css/           # app.css, cards.css
        ├── js/app.js      # Chart.js setup (monthly, genres, hour clock)
        ├── img/           # Persona 3 Reload hero key art
        └── fonts/         # self-hosted Barlow / Barlow Condensed (OFL)
alembic/                   # migration 0001_initial
tests/                     # 60 pytest tests
```

## Development

```bash
pip install -e ".[dev]"
pytest
ruff check .
ruff format --check .
```

Tests use a temporary SQLite database for speed; CI additionally exercises the Postgres migration and CLI smoke path. Playwright is optional for tests; card HTML rendering is covered without a browser.

## Roadmap

- Multi-user accounts and authentication (v1 is single-user by design).
- More card templates and a live Open Graph PNG endpoint.
- Materialized daily aggregates for very large histories.
- Optional Last.fm API adapter if a Pro key is available.
- Richer MusicBrainz enrichment: release dates, cover art, artist images.
- Compare with friends and multi-year recaps.

## Credits & fan-project notice

- **Persona 3 Reload** key art and logo (`app/web/static/img/p3r-hero.jpg`) are © ATLUS / SEGA. They are included here for a personal, non-commercial fan project, with credit. If you publish or redistribute this project, replace that image with artwork you have rights to (or keep it only if you are comfortable with the fan-use context).
- **Barlow** and **Barlow Condensed** fonts are self-hosted under the SIL Open Font License 1.1.
- Dashboard data and stats are yours; nothing leaves your machine except the ListenBrainz and MusicBrainz API calls you run.

## License

MIT (code only; third-party artwork and fonts remain under their own terms).
