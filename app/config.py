from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """Runtime configuration. Every field can be set through an environment variable."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Rewind"
    database_url: str = "postgresql+psycopg://rewind:rewind@localhost:5432/rewind"

    # Single-user mode for v1. Multi-user auth comes later.
    rewind_user: str = "demo"
    rewind_timezone: str = "UTC"
    # Optional HTTP Basic Auth for the dashboard/API/cards; disabled unless both are set.
    basic_auth_username: str | None = None
    basic_auth_password: str | None = None

    listenbrainz_base_url: str = "https://api.listenbrainz.org"
    # Needed only for full-history exports (and private data). Public listens need no token.
    listenbrainz_token: str | None = None
    listenbrainz_page_size: int = 1000
    listenbrainz_sync_max_pages: int = 10
    listenbrainz_request_sleep: float = 0.2
    listenbrainz_export_poll_seconds: float = 30.0
    listenbrainz_export_max_poll_seconds: float = 120.0

    # Public recent-wrap preview (/explore, /u/{username})
    public_preview_max_pages: int = 10
    public_preview_ttl_hours: int = 18
    public_preview_rate_limit: int = 30

    musicbrainz_base_url: str = "https://musicbrainz.org/ws/2"
    musicbrainz_sleep_seconds: float = 1.1
    user_agent: str = "Rewind/0.1 (+https://github.com/tmko33/rewind)"

    default_track_duration_ms: int = 210_000
    # MusicBrainz is slow (1 req/s), so only the most played tracks are resolved there.
    top_tracks_duration_limit: int = 300
    # Default batch size for `rewind enrich` when resolving missing durations.
    duration_batch_limit: int = 300
    top_artists_genre_limit: int = 150
    top_artists_per_year_limit: int = 20

    request_timeout_seconds: float = 30.0
    export_dir: Path = PROJECT_ROOT / "data" / "exports"
    images_dir: Path = PROJECT_ROOT / "data" / "images"
    cards_dir: Path = PROJECT_ROOT / "cards"
    # Playwright uses the already-installed Microsoft Edge by default. No browser downloads.
    cards_browser_channel: str = "msedge"
    deezer_sleep_seconds: float = 0.25
    itunes_sleep_seconds: float = 2.0

    @property
    def timezone(self) -> ZoneInfo:
        return ZoneInfo(self.rewind_timezone)


@lru_cache
def get_settings() -> Settings:
    return Settings()
