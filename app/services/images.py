from __future__ import annotations

import base64
import hashlib
import json
import time
import zipfile
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import AlbumCover, Artist, MediaBlob, Scrobble
from app.services.enrich import match_key, name_variants, select_artist_candidates
from app.services.ingest import album_key, artist_key, ensure_utc, track_key
from app.sources.listenbrainz import parse_listen

_IMAGE_EXTENSIONS = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
}
_CONTENT_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
}
# Artwork is displayed in small tiles; keep payloads light for slow connections and free hosts.
_MAX_IMAGE_SIDE = {"artists": 320, "albums": 480}
_JPEG_QUALITY = 82


def _optimize_image_bytes(raw: bytes, *, max_side: int) -> bytes | None:
    """Resize and re-encode an image as a compact progressive JPEG."""
    try:
        with Image.open(BytesIO(raw)) as source:
            image = ImageOps.exif_transpose(source)
            if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
                rgba = image.convert("RGBA")
                background = Image.new("RGB", rgba.size, (10, 16, 32))
                background.paste(rgba, mask=rgba.getchannel("A"))
                image = background
            elif image.mode != "RGB":
                image = image.convert("RGB")
            image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
            output = BytesIO()
            image.save(
                output, format="JPEG", quality=_JPEG_QUALITY, optimize=True, progressive=True
            )
            return output.getvalue()
    except (UnidentifiedImageError, OSError, ValueError):
        return None


class ImageFetcher:
    """Resolve artist photos and album covers on free, no-key endpoints and cache them locally.

    Cover lookup order: Cover Art Archive (via ListenBrainz ``caa_id`` metadata),
    then Deezer, then iTunes. Artist photos come from Deezer.
    Nothing is scraped and no browser is involved.
    """

    def __init__(
        self,
        user_agent: str,
        *,
        timeout: float = 30.0,
        deezer_sleep: float = 0.25,
        itunes_sleep: float = 2.0,
        sleep: Callable[[float], None] = time.sleep,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._deezer_sleep = deezer_sleep
        self._itunes_sleep = itunes_sleep
        self._sleep = sleep
        self._client = httpx.Client(
            headers={"User-Agent": user_agent, "Accept": "application/json,image/*"},
            timeout=timeout,
            follow_redirects=True,
            transport=transport,
        )

    def __enter__(self) -> ImageFetcher:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def _get_json(self, url: str, params: dict[str, Any], *, sleep_after: float) -> Any:
        try:
            response = self._client.get(url, params=params)
        except httpx.HTTPError:
            return None
        finally:
            if sleep_after > 0:
                self._sleep(sleep_after)
        if response.status_code != 200:
            return None
        try:
            return response.json()
        except ValueError:
            return None

    def find_artist_image_url(self, name: str) -> str | None:
        variants = name_variants(name)
        target_keys = {match_key(variant) for variant in variants}
        for variant in variants:
            data = self._get_json(
                "https://api.deezer.com/search/artist",
                {"q": variant, "limit": 8},
                sleep_after=self._deezer_sleep,
            )
            if not isinstance(data, dict):
                continue
            for item in data.get("data") or []:
                if match_key(str(item.get("name") or "")) in target_keys:
                    url = (
                        item.get("picture_xl")
                        or item.get("picture_big")
                        or item.get("picture_medium")
                    )
                    if url:
                        return str(url)
        return None

    def find_album_cover_url(self, artist: str, album: str) -> tuple[str, str] | None:
        album_keys = {match_key(variant) for variant in name_variants(album)}
        artist_keys = {match_key(variant) for variant in name_variants(artist)}
        query = f"{artist} {album}"

        data = self._get_json(
            "https://api.deezer.com/search/album",
            {"q": query, "limit": 10},
            sleep_after=self._deezer_sleep,
        )
        if isinstance(data, dict):
            for item in data.get("data") or []:
                title = str(item.get("title") or "")
                artist_name = str((item.get("artist") or {}).get("name") or "")
                if match_key(title) in album_keys and match_key(artist_name) in artist_keys:
                    url = item.get("cover_xl") or item.get("cover_big") or item.get("cover_medium")
                    if url:
                        return "deezer", str(url)

        data = self._get_json(
            "https://itunes.apple.com/search",
            {"term": query, "entity": "album", "limit": 10},
            sleep_after=self._itunes_sleep,
        )
        if isinstance(data, dict):
            for item in data.get("results") or []:
                title = str(item.get("collectionName") or "")
                artist_name = str(item.get("artistName") or "")
                if match_key(title) in album_keys and match_key(artist_name) in artist_keys:
                    url = str(item.get("artworkUrl100") or "")
                    if url:
                        return "itunes", url.replace("100x100bb", "600x600bb")
        return None

    @staticmethod
    def coverart_urls(cover: AlbumCover) -> list[str]:
        urls: list[str] = []
        if cover.caa_release_mbid and cover.caa_id:
            urls.append(
                f"https://coverartarchive.org/release/{cover.caa_release_mbid}/{cover.caa_id}-500.jpg"
            )
            urls.append(
                f"https://coverartarchive.org/release/{cover.caa_release_mbid}/{cover.caa_id}-250.jpg"
            )
        if cover.release_mbid:
            urls.append(f"https://coverartarchive.org/release/{cover.release_mbid}/front-500")
        return list(dict.fromkeys(urls))

    def download(self, url: str, images_dir: Path, category: str, key: str) -> str | None:
        """Download, downscale and re-encode an image as JPEG; return its relative path."""
        dest_dir = images_dir / category
        dest_dir.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:20]
        try:
            with self._client.stream("GET", url, headers={"Accept": "image/*"}) as response:
                if response.status_code != 200:
                    return None
                content_type = (
                    response.headers.get("content-type", "").split(";")[0].strip().lower()
                )
                extension = _IMAGE_EXTENSIONS.get(content_type)
                if extension is None:
                    return None
                buffer = bytearray()
                for chunk in response.iter_bytes(64 * 1024):
                    buffer.extend(chunk)
                    if len(buffer) > 12 * 1024 * 1024:
                        return None
                if not buffer:
                    return None
        except (httpx.HTTPError, OSError):
            return None

        raw = bytes(buffer)
        optimized = _optimize_image_bytes(raw, max_side=_MAX_IMAGE_SIDE.get(category, 480))
        if optimized is not None:
            payload, extension = optimized, ".jpg"
        else:
            payload = raw
        destination = dest_dir / f"{digest}{extension}"
        try:
            destination.write_bytes(payload)
        except OSError:
            return None
        return f"{category}/{destination.name}"


@dataclass(slots=True)
class ArtistImageResult:
    candidates: int = 0
    downloaded: int = 0
    skipped_cached: int = 0
    missing: int = 0
    failed: int = 0


@dataclass(slots=True)
class AlbumCoverResult:
    candidates: int = 0
    downloaded: int = 0
    skipped_cached: int = 0
    missing: int = 0
    failed: int = 0


@dataclass(slots=True)
class MediaBlobSyncResult:
    uploaded: int = 0
    unchanged: int = 0
    missing_files: int = 0


@dataclass(slots=True)
class ImageOptimizeResult:
    optimized: int = 0
    unchanged: int = 0
    missing: int = 0
    failed: int = 0
    saved_bytes: int = 0


def optimize_cached_images(session: Session, images_dir: Path) -> ImageOptimizeResult:
    """Re-encode large cached JPEGs in place; run `rewind images --optimize` then sync blobs."""
    result = ImageOptimizeResult()
    artist_paths = session.scalars(
        select(Artist.image_path).where(Artist.image_path.is_not(None))
    ).all()
    cover_paths = session.scalars(
        select(AlbumCover.cover_path).where(AlbumCover.cover_path.is_not(None))
    ).all()
    for relative in sorted(
        {str(path).replace("\\", "/") for path in (*artist_paths, *cover_paths) if path}
    ):
        local_path = images_dir / relative
        if not local_path.is_file():
            result.missing += 1
            continue
        if local_path.suffix.lower() not in (".jpg", ".jpeg"):
            result.unchanged += 1
            continue
        max_side = _MAX_IMAGE_SIDE.get(relative.split("/", 1)[0], 480)
        try:
            raw = local_path.read_bytes()
            with Image.open(BytesIO(raw)) as image:
                largest = max(image.size)
        except (UnidentifiedImageError, OSError):
            result.failed += 1
            continue
        if largest <= max_side and len(raw) <= 90_000:
            result.unchanged += 1
            continue
        optimized = _optimize_image_bytes(raw, max_side=max_side)
        if optimized is None:
            result.failed += 1
            continue
        if len(optimized) >= len(raw):
            result.unchanged += 1
            continue
        try:
            local_path.write_bytes(optimized)
        except OSError:
            result.failed += 1
            continue
        result.optimized += 1
        result.saved_bytes += len(raw) - len(optimized)
    return result


def sync_media_blobs(session: Session, images_dir: Path) -> MediaBlobSyncResult:
    """Copy locally cached artwork referenced by the DB into ``media_blobs``.

    Ephemeral hosts (Render free, containers without volumes) lose ``data/images`` on
    every deploy or restart, so images are also stored in Postgres and served from
    there when the local file is missing. Idempotent: unchanged files are skipped.
    """
    result = MediaBlobSyncResult()
    artist_paths = session.scalars(
        select(Artist.image_path).where(Artist.image_path.is_not(None))
    ).all()
    cover_paths = session.scalars(
        select(AlbumCover.cover_path).where(AlbumCover.cover_path.is_not(None))
    ).all()
    paths = sorted({str(path).replace("\\", "/") for path in (*artist_paths, *cover_paths) if path})
    if not paths:
        return result

    existing = dict(
        session.execute(
            select(MediaBlob.path, MediaBlob.size_bytes).where(MediaBlob.path.in_(paths))
        ).all()
    )
    for relative in paths:
        local_path = images_dir / relative
        if not local_path.is_file():
            if relative not in existing:
                result.missing_files += 1
            continue
        content_type = _CONTENT_TYPES.get(local_path.suffix.lower())
        if content_type is None:
            continue
        size = local_path.stat().st_size
        if existing.get(relative) == size:
            result.unchanged += 1
            continue
        data = local_path.read_bytes()
        blob = session.get(MediaBlob, relative)
        if blob is None:
            session.add(
                MediaBlob(path=relative, content_type=content_type, size_bytes=len(data), data=data)
            )
        else:
            blob.content_type = content_type
            blob.size_bytes = len(data)
            blob.data = data
        result.uploaded += 1
    session.commit()
    return result


def backfill_album_metadata_from_zip(session: Session, zip_path: Path) -> int:
    """Read release/Cover Art Archive ids from a ListenBrainz export ZIP (no network)."""
    metadata: dict[str, tuple[str, str, str | None, str | None, str | None]] = {}
    with zipfile.ZipFile(zip_path) as archive:
        names = sorted(
            name
            for name in archive.namelist()
            if name.startswith("listens/") and name.endswith(".jsonl")
        )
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
                    if payload is None or not payload.album_name:
                        continue
                    if not (payload.release_mbid or payload.caa_release_mbid or payload.caa_id):
                        continue
                    key = album_key(payload.artist_name, payload.album_name)
                    current = metadata.get(key)
                    if current is None:
                        metadata[key] = (
                            payload.artist_name.strip(),
                            payload.album_name.strip(),
                            payload.release_mbid,
                            payload.caa_release_mbid,
                            payload.caa_id,
                        )
                    else:
                        metadata[key] = (
                            current[0],
                            current[1],
                            current[2] or payload.release_mbid,
                            current[3] or payload.caa_release_mbid,
                            current[4] or payload.caa_id,
                        )

    changed = 0
    keys = list(metadata)
    for start in range(0, len(keys), 400):
        chunk = keys[start : start + 400]
        existing = {
            row.album_key: row
            for row in session.scalars(
                select(AlbumCover).where(AlbumCover.album_key.in_(chunk))
            ).all()
        }
        for key in chunk:
            artist_name, album_name, release_mbid, caa_release_mbid, caa_id = metadata[key]
            cover = existing.get(key)
            if cover is None:
                session.add(
                    AlbumCover(
                        album_key=key,
                        artist_name=artist_name,
                        album_name=album_name,
                        release_mbid=release_mbid,
                        caa_release_mbid=caa_release_mbid,
                        caa_id=caa_id,
                    )
                )
                changed += 1
            else:
                updated = False
                for attr, value in (
                    ("release_mbid", release_mbid),
                    ("caa_release_mbid", caa_release_mbid),
                    ("caa_id", caa_id),
                ):
                    if value and not getattr(cover, attr):
                        setattr(cover, attr, value)
                        updated = True
                if updated:
                    changed += 1
        session.commit()
    return changed


def fetch_artist_images(
    session: Session,
    user_name: str,
    fetcher: ImageFetcher,
    settings: Settings,
    *,
    limit: int = 12,
    per_year_limit: int = 10,
    force: bool = False,
    now: datetime | None = None,
    progress: Callable[[int, int, str], None] | None = None,
) -> ArtistImageResult:
    now = now or datetime.now(UTC)
    names = select_artist_candidates(
        session,
        user_name,
        overall_limit=limit,
        per_year_limit=per_year_limit,
        tz=settings.timezone,
    )
    result = ArtistImageResult(candidates=len(names))
    for index, name in enumerate(names, start=1):
        key = artist_key(name)
        artist = session.scalar(select(Artist).where(Artist.artist_key == key))
        if artist is None:
            artist = Artist(artist_key=key, name=name.strip(), genres=[])
            session.add(artist)
            session.flush()

        if not force and (artist.image_path or artist.image_checked_at is not None):
            result.skipped_cached += 1
            if progress is not None:
                progress(index, len(names), artist.name)
            continue

        try:
            url = fetcher.find_artist_image_url(artist.name or name)
            relative = fetcher.download(url, settings.images_dir, "artists", key) if url else None
        except Exception:
            result.failed += 1
            if progress is not None:
                progress(index, len(names), artist.name)
            continue

        artist.image_checked_at = now
        if relative:
            artist.image_path = relative
            artist.image_source = "deezer"
            result.downloaded += 1
        else:
            artist.image_path = None
            result.missing += 1

        if index % 5 == 0:
            session.commit()
        if progress is not None:
            progress(index, len(names), artist.name)

    session.commit()
    return result


def _album_candidates(
    session: Session,
    user_name: str,
    *,
    limit: int,
    per_year_limit: int = 10,
    track_limit: int = 10,
    tz: ZoneInfo = UTC,
) -> dict[str, tuple[str, str]]:
    """Albums shown in the yearly dashboard: all-time top, per-year top and top tracks' albums."""
    rows = session.execute(
        select(
            Scrobble.artist_name,
            Scrobble.album_name,
            Scrobble.track_name,
            Scrobble.listened_at,
        ).where(Scrobble.user_name == user_name)
    ).all()

    overall_albums: Counter[str] = Counter()
    year_albums: dict[int, Counter[str]] = defaultdict(Counter)
    overall_tracks: Counter[str] = Counter()
    year_tracks: dict[int, Counter[str]] = defaultdict(Counter)
    album_names: dict[str, tuple[str, str]] = {}
    track_albums: dict[str, set[str]] = defaultdict(set)

    for artist_name, album_name, track_name, listened_at in rows:
        tkey = track_key(artist_name, track_name)
        overall_tracks[tkey] += 1
        local_year = ensure_utc(listened_at).astimezone(tz).year
        year_tracks[local_year][tkey] += 1
        if album_name and album_name.strip():
            akey = album_key(artist_name, album_name)
            album_names.setdefault(akey, (artist_name.strip(), album_name.strip()))
            track_albums[tkey].add(akey)
            overall_albums[akey] += 1
            year_albums[local_year][akey] += 1

    selected: dict[str, tuple[str, str]] = {}

    def add(akey: str) -> None:
        if akey in album_names:
            selected.setdefault(akey, album_names[akey])

    def album_sort(item: tuple[str, int]) -> tuple[int, str, str]:
        akey, plays = item
        return (-plays, album_names[akey][0].casefold(), album_names[akey][1].casefold())

    for akey, _ in sorted(overall_albums.items(), key=album_sort)[:limit]:
        add(akey)
    if per_year_limit:
        for year in sorted(year_albums, reverse=True):
            for akey, _ in sorted(year_albums[year].items(), key=album_sort)[:per_year_limit]:
                add(akey)
    overall_top_tracks = sorted(overall_tracks.items(), key=lambda item: (-item[1], item[0]))
    for tkey, _ in overall_top_tracks[:track_limit]:
        for akey in track_albums.get(tkey, set()):
            add(akey)
    if per_year_limit:
        for year in sorted(year_tracks, reverse=True):
            year_top = sorted(year_tracks[year].items(), key=lambda item: (-item[1], item[0]))
            for tkey, _ in year_top[:track_limit]:
                for akey in track_albums.get(tkey, set()):
                    add(akey)
    return selected


def fetch_album_covers(
    session: Session,
    user_name: str,
    fetcher: ImageFetcher,
    settings: Settings,
    *,
    limit: int = 24,
    per_year_limit: int = 10,
    force: bool = False,
    now: datetime | None = None,
    progress: Callable[[int, int, str], None] | None = None,
) -> AlbumCoverResult:
    now = now or datetime.now(UTC)
    candidates = _album_candidates(
        session,
        user_name,
        limit=limit,
        per_year_limit=per_year_limit,
        tz=settings.timezone,
    )
    result = AlbumCoverResult(candidates=len(candidates))
    total = len(candidates)

    for index, (key, (artist_name, album_name)) in enumerate(candidates.items(), start=1):
        cover = session.scalar(select(AlbumCover).where(AlbumCover.album_key == key))
        if cover is None:
            cover = AlbumCover(album_key=key, artist_name=artist_name, album_name=album_name)
            session.add(cover)
            session.flush()

        if not force and (cover.cover_path or cover.checked_at is not None):
            result.skipped_cached += 1
            if progress is not None:
                progress(index, total, album_name)
            continue

        relative: str | None = None
        source: str | None = None
        try:
            for url in fetcher.coverart_urls(cover):
                relative = fetcher.download(url, settings.images_dir, "albums", key)
                if relative:
                    source = "coverartarchive"
                    break
            if not relative:
                found = fetcher.find_album_cover_url(artist_name, album_name)
                if found is not None:
                    source, image_url = found
                    relative = fetcher.download(image_url, settings.images_dir, "albums", key)
        except Exception:
            result.failed += 1
            if progress is not None:
                progress(index, total, album_name)
            continue

        cover.checked_at = now
        if relative:
            cover.cover_path = relative
            cover.cover_source = source
            result.downloaded += 1
        else:
            cover.cover_path = None
            cover.cover_source = None
            result.missing += 1

        if index % 5 == 0:
            session.commit()
        if progress is not None:
            progress(index, total, album_name)

    session.commit()
    return result


def attach_images(session: Session, stats: Any, settings: Settings) -> None:
    """Populate ``image_url`` on the stats objects so templates can render cached artwork."""
    del settings  # URLs are served from the /media mount; kept for a future absolute-URL option.

    def media_url(relative: str | None) -> str | None:
        if not relative:
            return None
        return f"/media/{relative.replace(chr(92), '/')}"

    artist_rows = session.execute(
        select(Artist.artist_key, Artist.image_path).where(Artist.image_path.is_not(None))
    ).all()
    artist_images = {key: path for key, path in artist_rows if path}
    album_rows = session.execute(
        select(AlbumCover.album_key, AlbumCover.cover_path).where(
            AlbumCover.cover_path.is_not(None)
        )
    ).all()
    album_images = {key: path for key, path in album_rows if path}

    for artist in stats.top_artists:
        artist.image_url = media_url(artist_images.get(artist_key(artist.name)))
    for album in stats.top_albums:
        album.image_url = media_url(album_images.get(album_key(album.artist, album.album)))
    for track in stats.top_tracks:
        if track.album:
            track.image_url = media_url(album_images.get(album_key(track.artist, track.album)))
    for item in stats.artist_of_month:
        if item is not None:
            item.image_url = media_url(artist_images.get(artist_key(item.artist)))


def image_data_uris(session: Session | None, stats: Any, settings: Settings) -> dict[str, str]:
    """Embed artwork referenced by ``stats`` as data URIs for self-contained share cards.

    Local ``data/images`` files take precedence; otherwise blobs are read from Postgres so
    cards render on ephemeral hosts too. Keys are the original ``/media/...`` URLs.
    """
    urls: list[str] = []

    def add(url: object) -> None:
        if isinstance(url, str) and url.startswith("/media/") and url not in urls:
            urls.append(url)

    for key in ("top_artist", "top_album", "top_track"):
        item = getattr(stats, key, None)
        add(getattr(item, "image_url", None) if item is not None else None)
    for key in ("top_artists", "top_albums", "top_tracks", "new_artists_top"):
        for item in getattr(stats, key, None) or []:
            add(getattr(item, "image_url", None))
    for item in getattr(stats, "artist_of_month", None) or []:
        if item is not None:
            add(getattr(item, "image_url", None))

    embedded: dict[str, str] = {}
    for url in urls:
        relative = url[len("/media/") :].replace("\\", "/")
        data: bytes | None = None
        content_type = "image/jpeg"
        local_path = settings.images_dir / relative
        if local_path.is_file():
            try:
                data = local_path.read_bytes()
            except OSError:
                data = None
            content_type = _CONTENT_TYPES.get(local_path.suffix.lower(), content_type)
        elif session is not None:
            blob = session.get(MediaBlob, relative)
            if blob is not None:
                data = bytes(blob.data)
                content_type = blob.content_type
        if data:
            encoded = base64.b64encode(data).decode("ascii")
            embedded[url] = f"data:{content_type};base64,{encoded}"
    return embedded
