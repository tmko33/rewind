from __future__ import annotations

import time
from collections import defaultdict, deque
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
)
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import MediaBlob
from app.services.cards import CARD_META, CARD_SPECS, render_card_html
from app.services.images import attach_images, image_data_uris
from app.services.public_preview import (
    USERNAME_RE,
    PreviewNotFoundError,
    PreviewUnavailableError,
    get_public_preview,
)
from app.services.stats import YearStats, get_cached_stats, stats_to_dict
from app.web.filters import MONTHS, WEEKDAYS, register_filters

WEB_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=WEB_DIR / "templates")
register_filters(templates.env)

router = APIRouter()

# Process-local cache for artwork served from Postgres (Neon). Production uses Postgres;
# tests use throwaway SQLite databases and bypass this cache.
_MEDIA_CACHE: dict[str, tuple[bytes, str]] = {}
_MEDIA_CACHE_LIMIT = 256


class _PreviewRateLimiter:
    """Small in-process sliding-window limiter for public preview lookups."""

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str, limit: int, window: float = 60.0) -> bool:
        now = time.monotonic()
        hits = self._hits[key]
        while hits and hits[0] <= now - window:
            hits.popleft()
        if len(hits) >= limit:
            return False
        hits.append(now)
        if len(self._hits) > 2048:
            stale = [item for item, bucket in self._hits.items() if not bucket]
            for item in stale[:1024]:
                self._hits.pop(item, None)
        return True

    def reset(self) -> None:
        self._hits.clear()


_preview_limiter = _PreviewRateLimiter()


def _clock_totals(stats: YearStats) -> tuple[list[int], list[int]]:
    weekday_totals = [sum(row) for row in stats.weekday_hour]
    hour_totals = [sum(stats.weekday_hour[day][hour] for day in range(7)) for hour in range(24)]
    return weekday_totals, hour_totals


def _chart_payload(stats: YearStats, hour_totals: list[int]) -> dict[str, Any]:
    return {
        "months": MONTHS,
        "monthly": stats.monthly_counts,
        "hours": hour_totals,
        "peak_hour": stats.busiest_hour,
        "genres": [{"name": genre.name, "value": round(genre.weight, 2)} for genre in stats.genres],
    }


def _base_context(request: Request, stats: YearStats, user_name: str) -> dict[str, Any]:
    year_tabs = list(stats.available_years)
    if stats.has_data and stats.year not in year_tabs:
        year_tabs = sorted({*year_tabs, stats.year}, reverse=True)
    if stats.has_data:
        description = (
            f"{stats.total_scrobbles:,} scrobbles · {stats.unique_artists} artists · "
            f"top artist: {stats.top_artist.name if stats.top_artist else '—'}"
        )
    else:
        description = "Your year in music, self-hosted."
    weekday_totals, hour_totals = _clock_totals(stats)
    return {
        "request": request,
        "stats": stats,
        "user_name": user_name,
        "months": MONTHS,
        "weekdays": WEEKDAYS,
        "year_tabs": year_tabs,
        "weekday_totals": weekday_totals,
        "weekday_peak": max(weekday_totals, default=0) or 1,
        "chart_data": _chart_payload(stats, hour_totals),
        "share_cards": [
            {
                "name": name,
                "label": CARD_META[name][0],
                "note": CARD_META[name][1],
                "width": spec.width,
                "height": spec.height,
            }
            for name, spec in CARD_SPECS.items()
        ],
        "og_title": f"Rewind {stats.year} · {user_name}",
        "og_description": description,
    }


@router.get("/", response_class=HTMLResponse)
def dashboard(
    request: Request,
    year: int | None = Query(default=None),
    user: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    settings = get_settings()
    user_name = (user or settings.rewind_user).strip()
    stats = get_cached_stats(db, user_name, year, settings)
    attach_images(db, stats, settings)
    context = _base_context(request, stats, user_name)
    if request.headers.get("HX-Request") == "true":
        return templates.TemplateResponse(request, "partials/dashboard.html", context)
    return templates.TemplateResponse(request, "dashboard.html", context)


@router.get("/cards/{year}/{template_name}", response_class=HTMLResponse)
def card_preview(
    year: int,
    template_name: str,
    user: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    if template_name not in CARD_SPECS:
        raise HTTPException(status_code=404, detail="Unknown card template")
    settings = get_settings()
    user_name = (user or settings.rewind_user).strip()
    stats = get_cached_stats(db, user_name, year, settings)
    attach_images(db, stats, settings)
    images = image_data_uris(db, stats, settings)
    return HTMLResponse(render_card_html(stats, template_name, images=images, interactive=True))


@router.get("/api/stats/{year}")
def stats_api(
    year: int,
    user: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> JSONResponse:
    settings = get_settings()
    user_name = (user or settings.rewind_user).strip()
    stats = get_cached_stats(db, user_name, year, settings)
    attach_images(db, stats, settings)
    return JSONResponse(stats_to_dict(stats))


@router.get("/media/{media_path:path}", include_in_schema=False)
def media_file(media_path: str, db: Session = Depends(get_db)) -> Response:
    """Serve cached artwork from local disk, falling back to Postgres media_blobs."""
    normalized = media_path.replace("\\", "/")
    candidate = PurePosixPath(normalized)
    if (
        not normalized
        or candidate.is_absolute()
        or any(part in ("", ".", "..") for part in candidate.parts)
    ):
        raise HTTPException(status_code=404, detail="Not found")
    relative = candidate.as_posix()
    headers = {"Cache-Control": "public, max-age=86400"}
    root = get_settings().images_dir.resolve()
    local_path = (root / relative).resolve()
    if local_path.is_relative_to(root) and local_path.is_file():
        return FileResponse(local_path, headers=headers)

    use_cache = db.get_bind().dialect.name == "postgresql"
    cached = _MEDIA_CACHE.get(relative) if use_cache else None
    if cached is not None:
        data, content_type = cached
        return Response(content=data, media_type=content_type, headers=headers)

    blob = db.get(MediaBlob, relative)
    if blob is None:
        raise HTTPException(status_code=404, detail="Not found")
    data = bytes(blob.data)
    if use_cache:
        if len(_MEDIA_CACHE) >= _MEDIA_CACHE_LIMIT:
            _MEDIA_CACHE.clear()
        _MEDIA_CACHE[relative] = (data, blob.content_type)
    return Response(content=data, media_type=blob.content_type, headers=headers)


@router.get("/explore", response_class=HTMLResponse)
def explore(request: Request) -> Response:
    return templates.TemplateResponse(
        request,
        "explore.html",
        {
            "request": request,
            "og_title": "Explore a recent wrap · Rewind",
            "og_description": (
                "Preview a public ListenBrainz user's recent listening wrap — "
                "up to 10,000 newest listens."
            ),
            "invalid": request.query_params.get("invalid") == "1",
        },
    )


@router.get("/u")
def preview_redirect(user: str = Query(default="")) -> RedirectResponse:
    username = user.strip()
    if not username:
        return RedirectResponse(url="/explore", status_code=303)
    if not USERNAME_RE.fullmatch(username):
        return RedirectResponse(url="/explore?invalid=1", status_code=303)
    return RedirectResponse(url=f"/u/{quote(username, safe='')}", status_code=303)


def _preview_error(
    request: Request, message: str, status_code: int = 200, *, retry_after: int | None = None
) -> Response:
    response = templates.TemplateResponse(
        request,
        "public_preview.html",
        {
            "request": request,
            "og_title": "Recent preview · Rewind",
            "og_description": message,
            "preview_error": message,
            "username": request.path_params.get("username", ""),
        },
        status_code=status_code,
    )
    if retry_after is not None:
        response.headers["Retry-After"] = str(retry_after)
    return response


@router.get("/u/{username}", response_class=HTMLResponse)
def public_preview(request: Request, username: str, db: Session = Depends(get_db)) -> Response:
    settings = get_settings()
    if not USERNAME_RE.fullmatch(username):
        return _preview_error(request, "That doesn't look like a ListenBrainz username.", 400)
    forwarded = request.headers.get("x-forwarded-for", "")
    client_ip = (
        forwarded.split(",")[0].strip()
        if forwarded
        else (request.client.host if request.client else "unknown")
    )
    if not _preview_limiter.allow(client_ip, settings.public_preview_rate_limit):
        return _preview_error(
            request,
            "Too many preview requests from this connection. Wait a minute and try again.",
            429,
            retry_after=60,
        )
    try:
        preview = get_public_preview(db, username, settings)
    except PreviewNotFoundError:
        return _preview_error(
            request,
            f"We couldn't find a public ListenBrainz profile for “{username}”.",
            404,
        )
    except PreviewUnavailableError:
        return _preview_error(
            request,
            "ListenBrainz is not responding right now. Try again in a moment.",
            503,
        )
    if preview.empty or preview.stats is None:
        return _preview_error(request, f"“{username}” has no public listens to preview yet.", 200)
    stats = preview.stats
    context = _base_context(request, stats, username)
    context.update(
        {
            "year_tabs": [],
            "share_cards": [],
            "preview": preview,
            "public_preview": True,
        }
    )
    context["og_title"] = f"Rewind recent preview · {preview.username}"
    context["og_description"] = (
        f"Recent listening preview for {preview.username}: "
        f"{stats.total_scrobbles:,} listens in {stats.year}, top artist "
        f"{stats.top_artist.name if stats.top_artist else '—'}."
    )
    return templates.TemplateResponse(request, "public_preview.html", context)


@router.get("/healthz")
@router.get("/health", include_in_schema=False)
def healthz() -> dict[str, str]:
    return {"status": "ok"}
