from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.config import get_settings
from app.web.routes import router

WEB_DIR = Path(__file__).resolve().parent / "web"
STATIC_DIR = WEB_DIR / "static"


def create_app() -> FastAPI:
    settings = get_settings()
    settings.images_dir.mkdir(parents=True, exist_ok=True)
    application = FastAPI(
        title=settings.app_name,
        version=__version__,
        description="A self-hosted, open-source listening history dashboard.",
    )
    application.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    # Locally cached artist photos and album covers (downloaded by `rewind images`).
    application.mount("/media", StaticFiles(directory=settings.images_dir), name="media")
    application.include_router(router)
    return application


app = create_app()
