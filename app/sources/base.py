from dataclasses import dataclass
from datetime import datetime


@dataclass(slots=True, frozen=True)
class ScrobblePayload:
    """A listen normalised from any source (ListenBrainz API, export ZIP or Last.fm CSV)."""

    listened_at: datetime
    artist_name: str
    track_name: str
    album_name: str | None = None
    artist_mbid: str | None = None
    recording_mbid: str | None = None
    duration_ms: int | None = None
    release_mbid: str | None = None
    caa_release_mbid: str | None = None
    caa_id: str | None = None
