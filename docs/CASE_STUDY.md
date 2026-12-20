# Rewind: a self-hosted Wrapped-style dashboard on open music data

*Case study · December 2026 · [Español](CASE_STUDY.es.md)*

![Rewind dashboard](dashboard.png)

## At a glance

Rewind turns a ListenBrainz listening history into a year-in-music dashboard with a Persona 3 Reload-inspired interface, exact track durations, artist and album artwork, nine shareable cards, and a public recent-wrap preview for any public ListenBrainz username.

| | |
|---|---|
| **Stack** | FastAPI · Jinja2 + HTMX · Chart.js · SQLAlchemy 2 · PostgreSQL (Neon) · Alembic · Pillow · Playwright |
| **Hosting** | Render free Docker web service (Virginia) + Neon free Postgres (us-east-1) + GitHub Actions |
| **Data sources** | ListenBrainz (listens + Export API), MusicBrainz, Deezer, iTunes Search, Cover Art Archive |
| **Code** | [github.com/tmko33/rewind](https://github.com/tmko33/rewind) · MIT |
| **Quality gates** | 99 pytest tests, ruff lint/format, Alembic migration + seed smoke test on PostgreSQL in CI |

## The problem: Wrapped envy and a paywall

I wanted my own end-of-year listening recap: top artists, hours, streaks, a listening clock, and something nice enough to share. In December 2026 that got harder for a specific reason: **Last.fm put API reads behind Last.fm Pro**, while scrobbling stayed free. Scraping was not an option, and a recap built on a closed read API would always be one pricing change away from breaking.

Spotify-style Wrapped also assumes the provider will give you both the data and the story. I wanted the opposite: open data, self-hosted code, no paid API keys, and a result that still looks like a product rather than a CSV export.

## Why ListenBrainz and MusicBrainz

ListenBrainz is the source of truth for listens. It exposes two useful surfaces:

- a public listens endpoint for recent history — no token needed for public profiles;
- an Export API that returns the full history as a ZIP of JSONL files — this one requires a user token.

MusicBrainz sits next to it as the open metadata layer: artist genres/tags and recording durations, linked through MBIDs that ListenBrainz passes along. Where open metadata stops, the pipeline falls back to Deezer and the iTunes Search API, with no API keys.

The result is a one-way data flow: **open listening data in, a private dashboard and optional public preview out**.

## Architecture

```mermaid
flowchart LR
    LB[ListenBrainz<br/>Export ZIP + listens] --> SYNC[Sync + import<br/>SHA-1 fingerprint dedupe]
    CSV[Last.fm CSV export] --> SYNC
    SYNC --> DB[(PostgreSQL<br/>scrobbles · artists · tracks<br/>stats_cache · preview_cache<br/>media_blobs)]
    MB[MusicBrainz<br/>genres + top durations] --> ENRICH[Enrichment<br/>1 req/s + caches]
    DZ[Deezer + iTunes Search<br/>remaining durations] --> ENRICH
    CAA[Cover Art Archive<br/>Deezer · iTunes] --> IMG[Image fetcher<br/>Pillow JPEG resize + media_blobs]
    ENRICH --> DB
    IMG --> DB
    DB --> STATS[Stats service<br/>year, streaks, sessions, genres]
    STATS --> WEB[FastAPI + HTMX dashboard]
    STATS --> CARDS[9 share cards<br/>browser PNG + Playwright CLI]
    WEB --> PUBLIC[Public recent preview<br/>/explore · /u/{username}]
    GH[GitHub Actions<br/>nightly refresh] --> DB
    WEB --> RENDER[Render free web service]
    PUBLIC --> RENDER
```

## Data pipeline

### Ingestion

`rewind export` polls the ListenBrainz Export API, downloads the ZIP once, and imports `listens/YYYY/MM.jsonl` in batches. `rewind sync` uses the public endpoint for incremental updates and stops at the last known timestamp. A Last.fm CSV importer remains available as a backfill source.

Deduplication is a SHA-1 **fingerprint** over user, timestamp, artist, and track. This makes repeated imports idempotent across sources, and it lets the importer merge partial metadata: the same listen from an export, an incremental sync, or a CSV lands once.

### Genres

Genres are fetched from MusicBrainz for the top 150 artists overall **plus the top 20 of every year**, so yearly top 10s do not end up with blank tags. Artist names are matched with variants: bracket stripping and alias variants handle cases like `東京酒吐座(Tokyo Shoegazer)` → `Tokyo Shoegazer`. If MusicBrainz has no genres or tags, an iTunes album-genre lookup fills the gap. Genre shares weight every play across the artist's tags.

### Exact durations: the hard part

A scrobble says *what* played and *when*; it does not necessarily say how long the track was. My initial dashboard had a 3:30 fallback, and **85% of plays were estimated** — too inaccurate for long post-rock and shoegaze tracks. The fix was a layered resolver, cached per track:

1. **ListenBrainz metadata** when a listen carries a duration.
2. **MusicBrainz** for the top 300 tracks (1 request/second), both by stored recording MBID and by artist/recording search for tracks without one.
3. **Deezer**: album tracklist first (one lookup covers a whole album), then strict track search; bracketed title variants such as “album version” are matched.
4. **iTunes Search** with strict artist/title/album matching.
5. **Artist median** of exact durations as the final estimate, falling back to 3:30 only when the artist has no exact tracks at all.

Tracks are checked in batches and marked with `duration_checked_at`, so a backfill is resumable. `rewind enrich --all-durations` processes every unresolved track; `--retry-unresolved` revisits previously checked misses and enables MusicBrainz artist/recording search. The web dashboard shows **“exact for X% of scrobbles”**, and the JSON API exposes `duration_coverage`.

In practice, the first full pass resolved about 15% of 2026 plays through metadata and MusicBrainz. Multi-source backfill plus a targeted MusicBrainz retry (paused after 480 of 1,192 unresolved tracks once the coverage goal was met) raised exact coverage to **91.7% all-time** and **92.0% in 2026**, with alternate versions and Japanese metadata lacking MBIDs accounting for most remaining misses. The retry is resumable: unresolved tracks keep their checked marker and `rewind enrich --all-durations --retry-unresolved` continues where it left off; MusicBrainz MBIDs do the heavy lifting where romanized title matching fails.

## Design: Persona 3 Reload, not another Bootstrap dashboard

The visual language is deliberate: cobalt and cyan panels, sharp clipped corners, condensed italic display type, halftone corners, and a hero using Persona 3 Reload key art. The brief was “a fan project with a strong identity”, not a generic analytics template.

Three interface choices came directly from using it:

- The **listening clock** started as a 7×24 heatmap that was hard to read on a phone. It became a 24-hour bar chart, a weekday breakdown, and a plain-language sentence (“You press play most on Sunday around 00:00”). Changing the timezone to `America/Bogota` made the whole dashboard tell the truth about when I listen.
- Artist photos and album covers come from the Cover Art Archive (using `caa_id` metadata), then Deezer and iTunes. Artwork is also stored in Postgres (`media_blobs`) because free hosts have ephemeral filesystems.
- The **share cards** keep the same design system. There are nine: a story summary, a square recap, top artists, top tracks, top albums, genres, listening clock, year in numbers, and an Open Graph card. Photos, covers, and fonts are embedded as data URIs, so each card is a self-contained HTML document.

## Performance: making the page feel fast

The first live version was not fast. Measurements found three separate causes:

1. **Render's free web service sleeps after 15 minutes** without traffic, and the first request can take 30–60 seconds to wake it.
2. **Every request recomputed stats** from ~90k scrobbles, including on `/api/stats/{year}` and card previews. On Render's fractional free CPU that took 9–11 seconds.
3. **Artwork was heavier than it needed to be**: 26 dashboard images weighed 4.6 MB, and every `/media` request consulted Postgres.

The fixes were pragmatic:

- **Precomputed stats cache:** `rewind refresh` writes per-year JSON into `stats_cache`; the dashboard, API, and cards read that cache. Measured on the live service: a warm page **0.18 s**, year switch **0.32 s**, API **0.17 s**; the first request after a deploy was 1.59 s instead of 9–11 s.
- **Image pipeline:** Pillow resizes artist photos to 320 px and covers to 480 px, re-encodes them as progressive JPEGs, and mirrors them into `media_blobs`. All 88 images dropped from **11.75 MB to 2.81 MB**; the 26 images on the dashboard fell from **4.6 MB to 0.85 MB**. `/media` now checks the local file, then an in-process blob cache, then Postgres, with browser cache headers (24 h for media, 7 days for fonts/artwork, 1 h for CSS/JS).
- **Keepalive removed on purpose:** a GitHub Actions workflow pinging `/healthz` looked tempting, but scheduled workflows are throttled and keeping a free instance warm 24/7 consumes almost all 750 monthly free instance hours. I removed it and accepted occasional cold starts instead of adding an unreliable dependency.

The lesson was that “the page is slow” is rarely one thing. Here it was cold start plus CPU-bound recomputation plus payload size, and only one of those was the obvious suspect.

## Sharing cards without a browser server

Server-side Playwright rendering remains available in the CLI (`rewind cards`, using installed Microsoft Edge; no Chromium download). For the deployed web app, running headless Chromium on a free 512 MB container was not attractive.

Instead, `/cards/{year}/{template}` renders a self-contained HTML page. The dashboard's Share panel opens a hidden iframe, posts a `rewind:export` message, and the card page uses the vendored [`html-to-image`](https://github.com/bubkoo/html-to-image) library to rasterize its own DOM with `toPng`, then posts the data URL back for download. I verified this on the live Render site with Playwright driving Edge: the **Square recap** downloaded as a 1080×1080 PNG and **Top tracks** as 1080×1920, with status feedback and no console errors.

![Share panel](share-panel.png)

## Public preview: any username, with an honest limit

The most requested product idea was “everyone sees their wrap by entering their username”. ListenBrainz's public API supports that only within limits: it paginates listens, but full history is meant to go through the Export API, which requires the user's own token.

The compromise is `/explore` and `/u/{username}`:

- fetch at most **10 pages / 10,000 listens** from the public endpoint (no token, no credentials);
- compute the recent wrap on the server, cache **aggregated stats only** in `preview_cache` for 18 hours;
- rate-limit preview requests per IP (in-process sliding window, 30/min by default);
- label it clearly as **Recent preview** — newest listens, not a complete year — and show the fetched count and UTC range;
- use Cover Art Archive URLs for covers without storing third-party blobs, falling back to initial tiles;
- keep `/`, `/api/*`, and `/cards/*` behind optional Basic Auth; `/explore` and `/u/*` stay public.

A cached preview renders in under a second. A cold preview fetched 10 pages in about 18 seconds in testing, which is acceptable for a cached public utility but not instant; a full-year token flow (user supplies token, background export job, aggregated stats only) is the next step, not a promise of this version.

![Explore page](explore.png)

## Deployment and operations

The app runs as a Docker web service on Render's free plan in Virginia:

- `Dockerfile` runs `alembic upgrade head` then uvicorn on `${PORT:-8000}`.
- `render.yaml` is the Blueprint: health check `/healthz`, auto-deploy config, and environment variables for `DATABASE_URL`, `REWIND_USER`, `REWIND_TIMEZONE`, and optional Basic Auth.
- Postgres lives in **Neon** (free, us-east-1) because Render's free Postgres expires after 30 days. Artwork is mirrored into `media_blobs` so the ephemeral container restart still serves images.
- **GitHub Actions** runs two workflows: CI on pushes/PRs (Postgres service, migrations, seed/smoke, 99 tests) and a nightly sync at 05:00 UTC (00:00 in Bogotá). The nightly job retries incremental sync (the public ListenBrainz endpoint occasionally serves an anti-bot HTML challenge to datacenter IPs), then always runs `rewind refresh --skip-sync` so enrichment, images, and the stats cache still update with a warning annotation. Secrets (`DATABASE_URL`, `LISTENBRAINZ_TOKEN`) and repository variables (`REWIND_USER`, `REWIND_TIMEZONE`) keep credentials out of the code and out of Render.
- `rewind refresh` is the one-command pipeline: optional full export → incremental sync → genres + duration batch → images → stats cache. Manual dispatch inputs enable `full_export` and `all_durations` for bootstrap or repair.

## Results and lessons

- **Personal data:** 87,486 all-time scrobbles (45,112 in 2025 and 42,374 in 2026 at measurement); top artist TK from Ling tosite sigure; top genre rock.
- **Duration coverage:** from 15.3% exact in 2026 to **92.0% in 2026** and **91.7% all-time** after multi-source backfill and the MusicBrainz retry.
- **Speed:** warm dashboard 0.18 s; API 0.17 s; artwork payload reduced by ~80%.
- **Sharing:** 9 card templates; browser-side PNG export verified at 1080×1080 and 1080×1920.
- **Public preview:** any public username via `/u/{username}`, cached 18 h, aggregated-only cache.
- **Engineering:** 99 tests, ruff-clean, migrations on Postgres, Docker build verified, CI green.

What I would tell another developer building on open music APIs:

1. **Design for a fallback chain.** Strict matching is great until a title says “(album version)” or an artist is written in another script. Identity (MBIDs) beats string matching.
2. **Cache at the right layer.** Caching images was not enough; caching the computed stats JSON was what made the app feel immediate.
3. **Measure the platform.** “It is slow” was Render's sleep, CPU-bound Python, and payload size together.
4. **Be explicit about data limits.** A preview that says “newest 10,000 listens” is more trustworthy than calling a partial history a full year.
5. **Keep secrets off the box that serves HTML.** The ListenBrainz token lives in GitHub Actions, not in the Render web service.

## What is next

- Token-based full-year wrap for any username (background export job, aggregated stats, no raw listens retained).
- Live Open Graph PNG endpoint from the card renderer.
- More per-year comparisons and multi-year recaps.
- Friend comparisons and a hosted demo account for visitors who do not have a ListenBrainz profile.

The project is deliberately small: one FastAPI app, one Postgres database, one nightly workflow, and a lot of care about what happens between an open API response and the moment someone smiles at their own listening clock.
