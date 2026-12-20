from __future__ import annotations

import random
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from app.sources.base import ScrobblePayload


class ListenBrainzError(RuntimeError):
    pass


def _clean_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def parse_listen(raw: dict[str, Any]) -> ScrobblePayload | None:
    """Normalise one ListenBrainz listen JSON object."""
    try:
        timestamp = raw.get("listened_at")
        if timestamp is None:
            return None
        listened_at = datetime.fromtimestamp(int(timestamp), tz=UTC)
        metadata = raw.get("track_metadata") or {}
        artist_name = _clean_str(metadata.get("artist_name"))
        track_name = _clean_str(metadata.get("track_name"))
        if not artist_name or not track_name:
            return None
        album_name = _clean_str(metadata.get("release_name"))

        additional = metadata.get("additional_info") or {}
        mapping = metadata.get("mbid_mapping") or {}

        recording_mbid = _clean_str(
            mapping.get("recording_mbid") or additional.get("recording_mbid")
        )
        artist_mbids = mapping.get("artist_mbids") or additional.get("artist_mbids") or []
        artist_mbid = None
        if isinstance(artist_mbids, list) and artist_mbids:
            artist_mbid = _clean_str(artist_mbids[0])
        release_mbid = _clean_str(mapping.get("release_mbid") or additional.get("release_mbid"))
        caa_release_mbid = _clean_str(mapping.get("caa_release_mbid"))
        raw_caa_id = mapping.get("caa_id")
        caa_id = str(raw_caa_id) if raw_caa_id not in (None, "") else None

        duration_ms: int | None = None
        raw_duration = additional.get("duration_ms")
        if raw_duration is None and additional.get("duration") is not None:
            try:
                raw_duration = int(additional["duration"]) * 1000
            except (TypeError, ValueError):
                raw_duration = None
        if raw_duration is not None:
            try:
                duration_ms = int(raw_duration)
            except (TypeError, ValueError):
                duration_ms = None
            if duration_ms is not None and duration_ms <= 0:
                duration_ms = None

        return ScrobblePayload(
            listened_at=listened_at,
            artist_name=artist_name,
            track_name=track_name,
            album_name=album_name,
            artist_mbid=artist_mbid,
            recording_mbid=recording_mbid,
            duration_ms=duration_ms,
            release_mbid=release_mbid,
            caa_release_mbid=caa_release_mbid,
            caa_id=caa_id,
        )
    except (TypeError, ValueError, KeyError):
        return None


class ListenBrainzClient:
    """Thin client for ListenBrainz listens + history exports.

    The full-history Export API needs a user token (LISTENBRAINZ_TOKEN). The public
    listens endpoint used for incremental sync does not.
    """

    def __init__(
        self,
        base_url: str,
        user_agent: str,
        *,
        token: str | None = None,
        timeout: float = 30.0,
        page_size: int = 1000,
        request_sleep: float = 0.2,
        max_retries: int = 3,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._token = token.strip() if token else None
        self._page_size = page_size
        self._request_sleep = request_sleep
        self._max_retries = max_retries
        self._sleep = sleep
        self._client = httpx.Client(
            base_url=self._base_url,
            headers={"User-Agent": user_agent, "Accept": "application/json"},
            timeout=timeout,
            transport=transport,
            follow_redirects=True,
        )

    def __enter__(self) -> ListenBrainzClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def _retry_delay(self, attempt: int) -> float:
        return min(2**attempt, 10.0) + random.uniform(0.0, 0.5)

    def _auth_headers(self) -> dict[str, str]:
        if not self._token:
            raise ListenBrainzError(
                "LISTENBRAINZ_TOKEN is required for full-history exports. "
                "Create a token at https://listenbrainz.org/settings/ and put it in .env."
            )
        return {"Authorization": f"Token {self._token}"}

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        last_error: Exception | None = None
        for attempt in range(self._max_retries):
            try:
                response = self._client.request(
                    method, path, params=params, headers=headers, json=json_body
                )
            except httpx.HTTPError as exc:
                last_error = exc
                if attempt + 1 < self._max_retries:
                    self._sleep(self._retry_delay(attempt))
                    continue
                break

            if response.status_code == 404:
                raise ListenBrainzError(f"ListenBrainz resource not found: {path}")

            if response.status_code == 429 or response.status_code >= 500:
                last_error = ListenBrainzError(
                    f"ListenBrainz HTTP {response.status_code} for {path}: {response.text[:200]}"
                )
                if attempt + 1 < self._max_retries:
                    delay = self._retry_delay(attempt)
                    reset_header = response.headers.get("X-RateLimit-Reset-In")
                    if reset_header:
                        try:
                            delay = float(reset_header) + 0.5
                        except ValueError:
                            pass
                    self._sleep(delay)
                    continue

            if response.status_code >= 400:
                raise ListenBrainzError(
                    f"ListenBrainz HTTP {response.status_code} for {path}: {response.text[:200]}"
                )

            try:
                return response.json()
            except ValueError as exc:
                last_error = ListenBrainzError(
                    f"ListenBrainz returned invalid JSON for {path}: {response.text[:200]}"
                )
                if attempt + 1 < self._max_retries:
                    self._sleep(self._retry_delay(attempt))
                    continue
                raise last_error from exc

        raise ListenBrainzError(f"ListenBrainz request failed: {last_error}")

    def iter_listen_pages(
        self,
        user_name: str,
        *,
        max_pages: int | None = None,
    ) -> Iterator[list[ScrobblePayload]]:
        """Yield recent listens newest-first, paginating with max_ts.

        The listens endpoint is meant for recent/bounded queries and incremental
        updates. Use the export API for a full history.
        """
        quoted_user = quote(user_name, safe="")
        max_ts: int | None = None
        pages = 0

        while True:
            if max_pages is not None and pages >= max_pages:
                break

            params: dict[str, Any] = {"count": self._page_size}
            if max_ts is not None:
                params["max_ts"] = max_ts

            data = self._request_json("GET", f"/1/user/{quoted_user}/listens", params=params)
            payload = data.get("payload") if isinstance(data, dict) else None
            raw_listens = payload.get("listens") if isinstance(payload, dict) else None
            if not raw_listens:
                break

            pages += 1
            timestamps: list[int] = []
            parsed: list[ScrobblePayload] = []
            for item in raw_listens:
                if not isinstance(item, dict):
                    continue
                if item.get("listened_at") is not None:
                    try:
                        timestamps.append(int(item["listened_at"]))
                    except (TypeError, ValueError):
                        pass
                scrobble = parse_listen(item)
                if scrobble is not None:
                    parsed.append(scrobble)

            if parsed:
                yield parsed

            if not timestamps:
                break
            oldest = min(timestamps)
            if max_ts is not None and oldest >= max_ts:
                break
            max_ts = oldest

            if len(raw_listens) < self._page_size:
                break
            if max_pages is None or pages < max_pages:
                self._sleep(self._request_sleep)

    # --- History export API (token required) -------------------------------------------------

    def list_exports(self) -> list[dict[str, Any]]:
        data = self._request_json("GET", "/1/export/list", headers=self._auth_headers())
        return data if isinstance(data, list) else []

    def create_export(
        self, *, start_time: int | None = None, end_time: int | None = None
    ) -> dict[str, Any]:
        body: dict[str, int] = {}
        if start_time is not None:
            body["start_time"] = int(start_time)
        if end_time is not None:
            body["end_time"] = int(end_time)
        headers = self._auth_headers()
        if body:
            headers = {**headers, "Content-Type": "application/json"}
        data = self._request_json("POST", "/1/export/", headers=headers, json_body=body or None)
        if not isinstance(data, dict) or "export_id" not in data:
            raise ListenBrainzError("Unexpected response while creating a ListenBrainz export.")
        return data

    def get_export(self, export_id: int) -> dict[str, Any]:
        data = self._request_json(
            "GET", f"/1/export/{int(export_id)}", headers=self._auth_headers()
        )
        if not isinstance(data, dict):
            raise ListenBrainzError("Unexpected response while reading a ListenBrainz export.")
        return data

    def download_export(self, export_id: int, destination: Path) -> Path:
        destination.parent.mkdir(parents=True, exist_ok=True)
        headers = self._auth_headers()
        last_error: Exception | None = None
        for attempt in range(self._max_retries):
            try:
                with self._client.stream(
                    "GET", f"/1/export/{int(export_id)}/download", headers=headers
                ) as response:
                    if response.status_code == 404:
                        raise ListenBrainzError(
                            "Export archive is not available yet, has expired, "
                            "or is still processing."
                        )
                    if response.status_code >= 400:
                        body = response.read().decode("utf-8", "replace")[:200]
                        raise ListenBrainzError(
                            f"ListenBrainz download failed ({response.status_code}): {body}"
                        )
                    with destination.open("wb") as handle:
                        for chunk in response.iter_bytes(1024 * 1024):
                            handle.write(chunk)
                return destination
            except (httpx.HTTPError, OSError) as exc:
                last_error = exc
                if attempt + 1 < self._max_retries:
                    self._sleep(self._retry_delay(attempt))
                    continue
        raise ListenBrainzError(f"ListenBrainz export download failed: {last_error}")
