# Rewind

**Your listening year, self-hosted.** A Wrapped-style dashboard built from your ListenBrainz history, enriched with MusicBrainz, with shareable cards — wrapped in a Persona 3 Reload-inspired interface (cobalt blue, cyan, sharp diagonals, condensed italic type) for a personal fan project.

**Live public preview:** [rewind-tmko33-fntr.onrender.com/explore](https://rewind-tmko33-fntr.onrender.com/explore)  
**Case study:** [English](docs/CASE_STUDY.md) · [Español](docs/CASE_STUDY.es.md)

<p>
  <img src="docs/dashboard.png" alt="Rewind dashboard" width="760">
  <img src="docs/card-summary-square.png" alt="Rewind square recap card" width="260">
</p>

<p>
  <img src="docs/share-panel.png" alt="Rewind share panel with nine card downloads" width="720">
</p>

<p>
  <img src="docs/card-top-tracks.png" alt="Rewind top tracks card" width="128">
  <img src="docs/card-listening-clock.png" alt="Rewind listening clock card" width="128">
  <img src="docs/card-year-in-numbers.png" alt="Rewind year in numbers card" width="128">
  <img src="docs/card-summary.png" alt="Rewind summary card" width="128">
  <img src="docs/card-og.png" alt="Rewind Open Graph card" width="270">
</p>

<p>
  <img src="docs/explore.png" alt="Rewind public preview landing page" width="620">
</p>

*Screenshots use the synthetic `demo` user, not personal listening data.*

## Why ListenBrainz?

Since December 2026, reading from the Last.fm API requires a Last.fm Pro subscription; only scrobbling stays free. Rewind is built on open data instead:

- **ListenBrainz** is the source of truth for listens. It has a free API, and its official [Export API](https://listenbrainz.readthedocs.io/en/latest/users/api/export.html) gives you your full history as a ZIP of JSONL files.
- **MusicBrainz** enriches artists with genres and top tracks with exact durations (1 request/second, cached locally). Tracks outside that top are resolved through **Deezer** (album tracklists / track search) and **iTunes Search**.
- You can also backfill from a **Last.fm CSV export**; deduplication works across sources.

Rewind reads recent listens without a token for public ListenBrainz profiles. Only the full-history export needs a ListenBrainz user token.

## Features

- Full-history import through the ListenBrainz Export API: reuse a completed archive, resume a pending job, poll, download, import.
- Incremental sync through the listens endpoint, stopping at the last known timestamp.
- Last.fm CSV backfill (header-based or positional exports).
- Year dashboard: totals, top artists/albums/tracks, monthly chart, genre map, streaks, sessions, new-artist discoveries, artist of the month, and superlatives.
- **Listening clock**: clear hourly bar chart plus a weekday breakdown, with a plain-language peak sentence ("You press play most on Sat around 20:00").
- **Persona 3 Reload-inspired interface**: cobalt/cyan palette, angular cut panels, condensed italic display type, the key art as hero, and playfully skewed accents. No blurry gradient soup.
- **Artist photos and album covers**: fetched once by `rewind images` and cached locally in `data/images/` (served from `/media`). Top artists get Deezer photos; album covers come from the Cover Art Archive (using ListenBrainz `caa_id` metadata), falling back to Deezer and iTunes. Artwork is also mirrored into the `media_blobs` table in Postgres, so ephemeral hosts like Render keep serving images after deploys and restarts. Missing artwork gracefully falls back to angular initial/note tiles.
- MusicBrainz enrichment: genres for the top 150 artists overall **plus the top 20 of each year**, with name-variant matching (e.g. `東京酒吐座(Tokyo Shoegazer)` → `Tokyo Shoegazer`). When MusicBrainz has no genres/tags for an artist, an iTunes album-genre fallback fills the tag.
- **Exact durations at scale:** ListenBrainz listen metadata first, then MusicBrainz for the top 300 tracks (1 req/s), then Deezer (album tracklist first, strict track search as fallback) and iTunes Search with strict artist/title matching (bracketed title variants such as “album version” are matched too). `rewind enrich --all-durations` backfills every unresolved track in resumable batches; `--retry-unresolved` revisits previously checked tracks, resolves every stored recording MBID through MusicBrainz and searches MusicBrainz by artist + release for tracks without one (`--no-mb-search` skips the search). Anything still unresolved is estimated from the artist's median exact duration (or 3:30 if the artist has none) and clearly labelled; the dashboard shows **“exact for X% of scrobbles”**.
- **Nine share cards** with the same P3R-inspired visual language: story cards (1080×1920) for `summary`, `top_artists`, `top_tracks`, `top_albums`, `genres`, `listening_clock` and `year_in_numbers`; a square feed card (`summary_square`, 1080×1080); and an Open Graph card (`og`, 1200×630). Artist photos and album covers are embedded as data URIs (local cache or Postgres `media_blobs`), fonts too, so cards are self-contained.
- **Share panel in the dashboard:** open any card in a new tab or download its PNG rendered **in your browser** with the vendored `html-to-image` library (no headless browser on the server). CLI `rewind cards` still renders PNGs with Playwright driving installed **Microsoft Edge** (`channel="msedge"`); no Chromium download needed.
- HTMX year switching with partial swaps; Chart.js charts; JSON stats endpoint.
- **Public recent-wrap preview:** `/explore` lets anyone type a public ListenBrainz username and `/u/{username}` builds a quick "Recent preview" from up to 10,000 newest public listens (at most 10 pages, no token) — clearly labelled as newest listens, not a complete year. Only aggregated stats are cached for 18 hours (`preview_cache`), album covers come from Cover Art Archive URLs (no blobs stored for third parties), and requests are rate-limited per IP. The owner dashboard, API and card previews stay private.
- **Optional HTTP Basic Auth** (`BASIC_AUTH_USERNAME` / `BASIC_AUTH_PASSWORD`) protecting the dashboard, JSON API and share card previews while keeping health checks, static files, `/media`, `/explore` and `/u/*` public. Disabled when either variable is empty.
- **Render-ready**: Dockerfile honors `$PORT`, applies migrations on boot, `render.yaml` Blueprint, `/healthz` health check, and Postgres-backed media for ephemeral filesystems. Pair it with hosted Postgres (Neon).
- **Fast pages:** `rewind refresh` precomputes yearly stats into `stats_cache` so the dashboard, API and cards read cached JSON instead of scanning every scrobble; artwork is resized to compact progressive JPEGs (artists ≤320px, albums ≤480px), served from an in-process blob cache when stored in Postgres, and sent with long-lived browser cache headers. Static fonts/artwork are cached for 7 days, CSS/JS for 1 hour.
- Postgres + Alembic, CLI, Docker Compose, pytest suite and GitHub Actions.

## Stack

FastAPI · Jinja2 + HTMX · Chart.js · SQLAlchemy 2 · PostgreSQL · Alembic · Playwright · Pillow · html-to-image · Typer · httpx · pytest · ruff

## Architecture

```mermaid
flowchart LR
    LB[ListenBrainz API<br/>Export ZIP + listens] --> SYNC[Sync + CSV import<br/>dedupe by fingerprint]
    CSV[Last.fm CSV export] --> SYNC
    SYNC --> DB[(PostgreSQL<br/>scrobbles / artists / tracks / media_blobs / sync_state)]
    MB[MusicBrainz API<br/>genres + top durations] --> ENRICH[Enrichment<br/>rate-limited + cached]
    DZ[Deezer + iTunes Search<br/>remaining durations] --> ENRICH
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
   rewind enrich     # genres + durations (next 300 unresolved tracks; cached, resumable)
   rewind enrich --all-durations   # optional: backfill every track missing an exact length
   rewind enrich --all-durations --retry-unresolved   # retry checked tracks (MusicBrainz MBID/search)
   rewind images     # artist photos + album covers into data/images/ (cached, resumable)
   ```
   `rewind enrich --all-durations` is resumable and safe to re-run: every checked track is marked so the next run continues where the last one stopped. It can take a while on large libraries (Deezer/iTunes are rate-limited on purpose). If you imported listens before genre enrichment improved, run `rewind enrich --retry-empty` to retry artists whose genre lookup previously came back empty. `rewind images` automatically reads Cover Art Archive ids from the newest export ZIP in `data/exports/`.
5. Explore:
   ```bash
   rewind stats --year 2026
   rewind serve
   ```
6. Render share cards:
   ```bash
   pip install -e ".[cards]"
   rewind cards --year 2026
   ```
   Cards are written to `cards/rewind-<year>-<template>.png`. Playwright launches your installed **Microsoft Edge** (`CARDS_BROWSER_CHANNEL=msedge` by default); it does **not** download Chrome/Chromium. Set `CARDS_BROWSER_CHANNEL=` (empty) only if you already have a Playwright-managed browser you want to use instead. Run all nine templates, or pick a subset with `--templates summary,summary_square,top_tracks,listening_clock`.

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
| `rewind enrich` | Fetch MusicBrainz genres (top artists overall + top artists of each year, with an iTunes fallback) and exact durations (MusicBrainz top tracks → Deezer → iTunes). Resolves the next 300 unresolved tracks by default; `--all-durations` backfills all of them; `--retry-unresolved` retries tracks checked earlier without an exact length and enables MusicBrainz MBID + artist/recording search (`--no-mb-search` skips the search). `--no-genres`, `--no-durations`, `--genres-limit`, `--durations-limit`, `--retry-empty`, `--force`. |
| `rewind images` | Populate the local media cache (`data/images/`): artist photos (Deezer) and album covers (Cover Art Archive → Deezer → iTunes), downscaled to compact JPEGs, then mirror referenced files into Postgres `media_blobs`. `--optimize` re-encodes existing large cached JPEGs in place before syncing; `--artists-limit`, `--per-year-limit`, `--albums-limit`, `--force`. |
| `rewind refresh` | Automation pipeline for cron/CI: optional full export (`--full-export`), incremental sync, genres + duration batch enrichment (`--retry-empty` by default) and images + `media_blobs` sync. `--all-durations`, `--durations-limit`, `--max-pages`, `--skip-sync`, `--skip-enrich`, `--skip-images`, `--no-retry-empty`. |
| `rewind stats` | Print a year summary; `--json` prints the full stats payload. |
| `rewind seed-demo` | Deterministic synthetic history (2 years by default, `--years`, `--reset`). |
| `rewind cards` | Render PNG share cards with Playwright (`--year`, `--out`, `--templates`). Templates: `summary`, `summary_square`, `top_artists`, `top_tracks`, `top_albums`, `genres`, `listening_clock`, `year_in_numbers`, `og`; photos/covers are embedded from the local cache or `media_blobs`. |
| `rewind serve` | Start the web dashboard with uvicorn (`--host`, `--port`, `--reload`). |

Every command accepts `--user` where it makes sense; otherwise `REWIND_USER` is used.

## Configuration

| Variable | Default | Notes |
|---|---|---|
| `DATABASE_URL` | `postgresql+psycopg://rewind:rewind@localhost:5432/rewind` | SQLAlchemy URL. Tests use SQLite. |
| `REWIND_USER` | `demo` | Default username for CLI/web. |
| `REWIND_TIMEZONE` | `UTC` | IANA timezone used for year boundaries, days, streaks, and the clock. |
| `BASIC_AUTH_USERNAME` | empty | Optional HTTP Basic Auth user. Auth is active only when both username and password are set. |
| `BASIC_AUTH_PASSWORD` | empty | Optional HTTP Basic Auth password. Uses HTTPS on Render. |
| `LISTENBRAINZ_TOKEN` | empty | Only needed for `rewind export`. Never commit it. |
| `LISTENBRAINZ_PAGE_SIZE` | `1000` | Max listens per incremental request (API max 1000). |
| `LISTENBRAINZ_SYNC_MAX_PAGES` | `10` | Safety cap for incremental sync; use `export` for big gaps. |
| `LISTENBRAINZ_EXPORT_POLL_SECONDS` | `30` | Initial export poll delay (API recommends ≥30s, then grows to 120s). |
| `MUSICBRAINZ_SLEEP_SECONDS` | `1.1` | MusicBrainz rate limit is 1 request/second. |
| `DEFAULT_TRACK_DURATION_MS` | `210000` | Last-resort duration (3:30) when neither exact metadata nor an artist median exists. |
| `TOP_ARTISTS_GENRE_LIMIT` | `150` | Top artists (all-time) considered for genre enrichment. |
| `TOP_ARTISTS_PER_YEAR_LIMIT` | `20` | Top artists of each year also considered for genres/photos. |
| `TOP_TRACKS_DURATION_LIMIT` | `300` | Most played tracks resolved through MusicBrainz (1 req/s). |
| `DURATION_BATCH_LIMIT` | `300` | Unresolved tracks processed per `rewind enrich` run unless `--all-durations` is used. |
| `PUBLIC_PREVIEW_MAX_PAGES` | `10` | Maximum ListenBrainz pages (1,000 listens each) fetched for a public `/u/{username}` preview. |
| `PUBLIC_PREVIEW_TTL_HOURS` | `18` | Cache lifetime for preview stats in `preview_cache` (raw listens are not stored). |
| `PUBLIC_PREVIEW_RATE_LIMIT` | `30` | Preview requests allowed per client IP per minute (in-process limiter). |
| `CARDS_BROWSER_CHANNEL` | `msedge` | Playwright browser channel for share cards: installed Microsoft Edge. No browser download. |
| `DEEZER_SLEEP_SECONDS` | `0.25` | Politeness pause between Deezer lookups (`rewind images`, duration enrichment). |
| `ITUNES_SLEEP_SECONDS` | `2.0` | Politeness pause between iTunes lookups (duration enrichment, genre fallback, covers). |
| `IMAGES_DIR` | `data/images` | Local cache for downloaded artist photos and album covers (served from `/media`). |

Optional card extras are installed with `pip install -e ".[cards]"`.

## How the stats are computed

- **Year filter:** listens are stored in UTC and converted to `REWIND_TIMEZONE` before deciding whether they belong to the selected year, day, or hour. A listen at 02:00 UTC on Jan 1 belongs to the previous year in `America/Bogota`.
- **Listening time:** the sum of each track's length (not wall-clock playback time). Exact duration comes from ListenBrainz listen metadata (`duration_ms`) when present, then MusicBrainz for the top `TOP_TRACKS_DURATION_LIMIT` tracks, then Deezer (album tracklist before strict track search) and iTunes Search (`trackTimeMillis`, strict artist/title match). Tracks checked by all providers with no match are marked (`duration_checked_at`) and skipped on later runs. Anything unresolved is estimated from the artist's median exact duration, or `DEFAULT_TRACK_DURATION_MS` when the artist has none; both count as estimated. `duration_coverage` (shown as “exact for X% of scrobbles”) is the share of plays with an exact length.
- **Sessions:** consecutive listens with a gap of more than 30 minutes start a new session. A session spans from the first listen to the end of its last track (exact or estimated duration).
- **Streaks:** consecutive local calendar days with at least one scrobble, computed within the selected year.
- **New artists:** artists whose first listen in your full history falls in the selected year. This is why the year-end view needs history from earlier years.
- **Genres:** MusicBrainz genres/tags for the top artists overall and the top artists of each year (so every yearly top 10 gets tags), matched by name variants when an artist is written with an alias. If MusicBrainz has nothing for an artist, the album genre from the iTunes Search API is used as a fallback. Each play is split evenly across the artist's genres; coverage is the share of plays whose artist has genre data.
- **Images:** `rewind images` caches artist photos from Deezer and album covers from the Cover Art Archive (using `caa_id` / `caa_release_mbid` metadata stored from ListenBrainz listens), falling back to Deezer and iTunes album search. Images are downscaled to progressive JPEGs (≤320px artists, ≤480px albums) on download, stored in `data/images/`, mirrored into `media_blobs` in Postgres, and served from `/media` (local file → process blob cache → Postgres); the dashboard never calls external image APIs while rendering. Missing images fall back to initials/note tiles.
- **Stats cache:** `rewind refresh` writes yearly JSON payloads to `stats_cache`; `/`, `/api/stats/{year}` and `/cards/{year}/*` read that cache and compute/store on a miss. The cached payload includes `duration_coverage` (share of scrobbles with exact durations).
- **On repeat:** the most-played track in a single local day (ties go to the earliest day).
- **Top lists:** ranked by plays, ties broken alphabetically; the dashboard shows the top 10.

## HTTP endpoints

| Route | Description |
|---|---|
| `GET /` | Dashboard. With `HX-Request: true`, returns only the dashboard partial (used by the year tabs). `?year=YYYY` and `?user=name` are supported. |
| `GET /cards/{year}/{template}` | HTML preview of a share card (`summary`, `summary_square`, `top_artists`, `top_tracks`, `top_albums`, `genres`, `listening_clock`, `year_in_numbers`, `og`) with embedded images/fonts and the browser PNG export bridge. Supports `?user=name`; PNGs for CLI come from `rewind cards`. |
| `GET /media/{path}` | Cached artist photos and album covers: local `data/images/` first, then `media_blobs` in Postgres. Public and long-cacheable; path traversal rejected. |
| `GET /explore` | Public landing page with a ListenBrainz username search form. |
| `GET /u?user=name` | Public redirect to `/u/{username}` (validates the username; `/explore?invalid=1` otherwise). |
| `GET /u/{username}` | Public "Recent preview" wrap built from up to 10,000 newest public ListenBrainz listens; cached 18 h, rate-limited; friendly 404/503/empty states and clear "not a complete year" label. |
| `GET /api/stats/{year}` | Full year stats as JSON (includes `image_url` fields when cached art exists). |
| `GET /healthz` | Health check. |

## Deploy on Render + Neon

Rewind is ready for a free Render web service backed by a hosted Postgres database (Neon recommended, since Render's free Postgres expires after 30 days):

1. Create a free **Neon** project and copy its Postgres connection string; use it as `DATABASE_URL` (for example `postgresql+psycopg://USER:PASSWORD@HOST/DBNAME?sslmode=require`).
2. In Render, create a **Blueprint** from this GitHub repository; `render.yaml` defines the Docker web service (`rewind-tmko33`, free plan, Virginia, health check `/healthz`, auto-deploy on `main`).
3. Fill the environment variables requested by the Blueprint:
   - `DATABASE_URL`: your Neon connection string.
   - `BASIC_AUTH_USERNAME` / `BASIC_AUTH_PASSWORD`: credentials for the dashboard (leave them empty to disable Basic Auth; see below).
   - `REWIND_USER` and `REWIND_TIMEZONE` are preset in `render.yaml` to `MawaruKuro` and `America/Bogota`; edit them there or in the Render dashboard.
4. First boot runs `alembic upgrade head` and `uvicorn` on Render's `$PORT`. Check `https://<service>.onrender.com/healthz`.

Notes:

- Render free web services spin down after 15 minutes without traffic and wake in about one minute on the next request, so the first visit after an idle period can take 30–60 s. Keeping a free instance warm 24/7 would consume almost all 750 free instance hours in a 31-day month, so Rewind lets the service sleep instead; cached stats and artwork make the first page after wake-up fast.
- The container filesystem is ephemeral, so downloaded artwork is served from `media_blobs` in Postgres when the local `data/images/` cache is gone. `rewind images` uploads referenced files automatically, so run it from CI or against the hosted `DATABASE_URL`.
- The web service never needs `LISTENBRAINZ_TOKEN`; keep it in GitHub Actions secrets for sync/export jobs.
- If a push does not trigger Render's auto-deploy, start a manual deploy in the dashboard or with the Render CLI: `render deploys create <service-id> --commit <sha> --confirm --wait`.
- `rewind refresh` warms `stats_cache` after every run, so the first page view after a wake-up does not have to scan all scrobbles. If you run CLI updates manually, run `rewind refresh` (or hit the page) to refresh the cache.

**Basic Auth rules:** when both `BASIC_AUTH_USERNAME` and `BASIC_AUTH_PASSWORD` are set, requests to `/`, `/api/*` and `/cards/*` require HTTP Basic credentials. Always-public paths are `/healthz`, `/health`, `/static/*`, `/media/*`, and the public preview routes `/explore`, `/u` and `/u/*`. Missing/wrong credentials get `401` with a `WWW-Authenticate: Basic` challenge. Passwords are compared in constant time; use HTTPS only (Render provides it).

## GitHub Actions

- **`ci.yml`** runs on push/PR: installs the package, runs `ruff check` and `ruff format --check`, applies Alembic migrations to a Postgres service, seeds demo data and runs `rewind stats` against Postgres, then runs `pytest` with coverage.
- **`sync.yml`** runs nightly at 05:00 UTC (00:00 in `America/Bogota`) and on manual dispatch. Configure:
  - secret `DATABASE_URL`: a hosted Postgres (Neon). GitHub-hosted runners cannot reach `localhost`.
  - secret `LISTENBRAINZ_TOKEN`: needed for `full_export=true`; never exposed to the web service.
  - repository variables `REWIND_USER` and `REWIND_TIMEZONE`.
  - Each run applies migrations (`alembic upgrade head`), retries incremental `rewind sync` up to 3 times (the public ListenBrainz endpoint can serve an anti-bot HTML challenge to datacenter IPs), then executes `rewind refresh --skip-sync` for genre/duration batch enrichment, image refresh mirrored into `media_blobs`, and the stats cache. If sync still fails, the job stays green with a warning annotation and the next run catches up.
  - Manual dispatch inputs: `full_export=true` imports the full history through the ListenBrainz Export API before refreshing; `all_durations=true` backfills every unresolved track duration (slow, resumable).
  - A `rewind-sync` concurrency group prevents overlapping runs, and the job timeout is 300 minutes.

## Project structure

```text
app/
├── cli.py                 # Typer CLI
├── config.py              # pydantic-settings
├── db.py                  # engine, session helpers
├── models.py              # Scrobble, Artist, TrackMeta, StatsCache, PreviewCache, MediaBlob, SyncState
├── main.py                # FastAPI app factory + static mount
├── sources/
│   ├── listenbrainz.py    # listens client + Export API client + parser
│   └── lastfm_csv.py      # Last.fm CSV parser
├── services/
│   ├── ingest.py          # fingerprints, dedupe, upsert caches
│   ├── sync.py            # incremental sync + CSV import
│   ├── export.py          # export polling, download, ZIP import
│   ├── enrich.py          # MusicBrainz genres/top durations + Deezer/iTunes duration chain + iTunes genre fallback
│   ├── images.py          # Deezer/iTunes/Cover Art Archive fetcher + local media cache + card data URIs
│   ├── public_preview.py  # public /u/{username} recent preview: ListenBrainz fetch, stats, TTL cache
│   ├── stats.py           # pure year-stats computation + DB loaders
│   ├── demo.py            # deterministic synthetic data
│   └── cards.py           # Playwright card renderer (uses installed Microsoft Edge)
└── web/
    ├── routes.py          # dashboard, cards, API, /media, /explore, /u/{username}
    ├── auth.py            # optional HTTP Basic Auth middleware
    ├── filters.py         # Jinja filters
    ├── templates/         # base, dashboard partial, cards
    └── static/
        ├── css/           # app.css, cards.css
        ├── js/app.js      # Chart.js setup (monthly, genres, hour clock)
        ├── img/           # Persona 3 Reload hero key art
        └── fonts/         # self-hosted Barlow / Barlow Condensed (OFL)
alembic/                   # migrations 0001_initial .. 0006_preview_cache
tests/                     # 99 pytest tests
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
- Token-based full-year wrap for any username: user-supplied ListenBrainz token → Export API job → aggregated stats only (current `/u/{username}` is a recent-listen preview).
- Live Open Graph PNG endpoint.
- Materialized daily aggregates for very large histories.
- Optional Last.fm API adapter if a Pro key is available.
- Richer MusicBrainz enrichment: release dates, cover art, artist images.
- Compare with friends and multi-year recaps.

## Credits & fan-project notice

- **Persona 3 Reload** key art and logo (`app/web/static/img/p3r-hero.jpg`) are © ATLUS / SEGA. They are included here for a personal, non-commercial fan project, with credit. If you publish or redistribute this project, replace that image with artwork you have rights to (or keep it only if you are comfortable with the fan-use context).
- **Barlow** and **Barlow Condensed** fonts are self-hosted under the SIL Open Font License 1.1.
- Artist photos are fetched from **Deezer**; album covers from the **Cover Art Archive**, **Deezer** and the **iTunes Search API** as fallbacks. Artwork remains the property of its respective owners and is cached locally for personal, non-commercial use.
- Share cards are rendered with Playwright driving the installed **Microsoft Edge**; no browser download is required. Browser-side PNG export uses [html-to-image](https://github.com/bubkoo/html-to-image) (MIT, vendored at `app/web/static/js/html-to-image.js`, license alongside it).
- Dashboard data and stats are yours; nothing leaves your machine except the ListenBrainz, MusicBrainz, Deezer, iTunes and Cover Art Archive API calls you run.

## License

MIT (code only; third-party artwork and fonts remain under their own terms).
