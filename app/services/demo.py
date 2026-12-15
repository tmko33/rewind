from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models import Artist, Scrobble, SyncState, TrackMeta
from app.services.ingest import artist_key, ensure_utc, insert_scrobbles, track_key
from app.sources.base import ScrobblePayload


@dataclass(slots=True)
class DemoTrack:
    title: str
    album: str
    duration_seconds: int


@dataclass(slots=True)
class DemoArtist:
    name: str
    weight: float
    genres: list[str]
    tracks: list[DemoTrack]


def demo_catalog() -> list[DemoArtist]:
    """A small, deterministic catalogue used to make the dashboard look alive without network."""
    return [
        DemoArtist(
            "Radiohead",
            10.0,
            ["alternative rock", "art rock", "electronic"],
            [
                DemoTrack("Paranoid Android", "OK Computer", 387),
                DemoTrack("Karma Police", "OK Computer", 261),
                DemoTrack("Weird Fishes/Arpeggi", "In Rainbows", 320),
                DemoTrack("Nude", "In Rainbows", 255),
            ],
        ),
        DemoArtist(
            "Portishead",
            7.0,
            ["trip hop", "electronic", "downtempo"],
            [
                DemoTrack("Glory Box", "Dummy", 306),
                DemoTrack("Sour Times", "Dummy", 254),
                DemoTrack("Roads", "Dummy", 305),
            ],
        ),
        DemoArtist(
            "Massive Attack",
            6.0,
            ["trip hop", "downtempo", "electronic"],
            [
                DemoTrack("Teardrop", "Mezzanine", 330),
                DemoTrack("Angel", "Mezzanine", 379),
                DemoTrack("Protection", "Protection", 465),
            ],
        ),
        DemoArtist(
            "Björk",
            6.0,
            ["art pop", "electronic", "experimental"],
            [
                DemoTrack("Jóga", "Homogenic", 305),
                DemoTrack("Bachelorette", "Homogenic", 318),
                DemoTrack("Hyperballad", "Post", 322),
            ],
        ),
        DemoArtist(
            "Aphex Twin",
            5.0,
            ["electronic", "ambient", "idm"],
            [
                DemoTrack("Xtal", "Selected Ambient Works 85-92", 292),
                DemoTrack("Windowlicker", "Windowlicker", 366),
                DemoTrack("Avril 14th", "Drukqs", 125),
            ],
        ),
        DemoArtist(
            "Boards of Canada",
            5.0,
            ["electronic", "ambient", "idm"],
            [
                DemoTrack("Roygbiv", "Music Has the Right to Children", 151),
                DemoTrack("Dayvan Cowboy", "The Campfire Headphase", 301),
                DemoTrack("Everything You Do Is a Balloon", "Hi Scores", 423),
            ],
        ),
        DemoArtist(
            "Daft Punk",
            6.0,
            ["electronic", "house", "disco"],
            [
                DemoTrack("Digital Love", "Discovery", 301),
                DemoTrack("Something About Us", "Discovery", 232),
                DemoTrack("Veridis Quo", "Discovery", 345),
            ],
        ),
        DemoArtist(
            "Tame Impala",
            7.0,
            ["psychedelic rock", "indie rock"],
            [
                DemoTrack("The Less I Know the Better", "Currents", 216),
                DemoTrack("Let It Happen", "Currents", 467),
                DemoTrack("Eventually", "Currents", 319),
            ],
        ),
        DemoArtist(
            "Kendrick Lamar",
            6.0,
            ["hip hop", "conscious hip hop"],
            [
                DemoTrack("Alright", "To Pimp a Butterfly", 219),
                DemoTrack("HUMBLE.", "DAMN.", 177),
                DemoTrack("Money Trees", "good kid, m.A.A.d city", 386),
            ],
        ),
        DemoArtist(
            "Frank Ocean",
            6.0,
            ["r&b", "neo soul"],
            [
                DemoTrack("Nights", "Blonde", 307),
                DemoTrack("Thinkin Bout You", "Channel Orange", 200),
                DemoTrack("Pink + White", "Blonde", 184),
            ],
        ),
        DemoArtist(
            "Phoebe Bridgers",
            5.0,
            ["indie folk", "indie rock"],
            [
                DemoTrack("Motion Sickness", "Stranger in the Alps", 234),
                DemoTrack("Kyoto", "Punisher", 184),
                DemoTrack("Scott Street", "Stranger in the Alps", 305),
            ],
        ),
        DemoArtist(
            "Rosalía",
            5.0,
            ["flamenco pop", "latin", "art pop"],
            [
                DemoTrack("MALAMENTE", "El Mal Querer", 180),
                DemoTrack("LA FAMA", "MOTOMAMI", 188),
                DemoTrack("DESPECHÁ", "Motomami +", 168),
            ],
        ),
        DemoArtist(
            "Khruangbin",
            5.0,
            ["psychedelic", "funk", "ambient"],
            [
                DemoTrack("A Calf Born in Winter", "The Universe Smiles Upon You", 193),
                DemoTrack("María También", "Con Todo El Mundo", 194),
                DemoTrack("Texas Sun", "Texas Sun", 252),
            ],
        ),
        DemoArtist(
            "Nils Frahm",
            4.0,
            ["ambient", "modern classical"],
            [
                DemoTrack("Says", "Spaces", 498),
                DemoTrack("All Melody", "All Melody", 228),
                DemoTrack("Sunson", "All Melody", 310),
            ],
        ),
        DemoArtist(
            "Fontaines D.C.",
            4.0,
            ["post-punk", "indie rock"],
            [
                DemoTrack("Boys in the Better Land", "Dogrel", 300),
                DemoTrack("Jackie Down the Line", "Skinty Fia", 198),
                DemoTrack("Starburster", "Romance", 221),
            ],
        ),
        DemoArtist(
            "Lana Del Rey",
            5.0,
            ["pop", "dream pop", "indie pop"],
            [
                DemoTrack("Video Games", "Born to Die", 282),
                DemoTrack("Summertime Sadness", "Born to Die", 265),
                DemoTrack("Mariners Apartment Complex", "Norman Fucking Rockwell!", 247),
            ],
        ),
    ]


_HOUR_WEIGHTS = [
    1.0,
    0.5,
    0.2,
    0.1,
    0.1,
    0.3,
    1.0,
    2.5,
    4.0,
    3.5,
    3.0,
    3.0,
    3.5,
    4.0,
    3.0,
    2.5,
    3.0,
    5.0,
    7.0,
    8.0,
    7.5,
    6.5,
    5.0,
    3.0,
]


def seed_demo(
    session: Session,
    user_name: str = "demo",
    *,
    reset: bool = False,
    start_date: date | None = None,
    end_date: date | None = None,
    tz: ZoneInfo = UTC,
    seed: int = 42,
    now: datetime | None = None,
    progress: Callable[[int], None] | None = None,
) -> int:
    """Generate deterministic synthetic listening history for demo purposes."""
    now = now or datetime.now(UTC)
    if end_date is None:
        end_date = now.astimezone(tz).date()
    if start_date is None:
        start_date = date(end_date.year - 1, 1, 1)

    if reset:
        session.execute(delete(Scrobble).where(Scrobble.user_name == user_name))
        state = session.get(SyncState, user_name)
        if state is not None:
            session.delete(state)
        session.commit()

    catalog = demo_catalog()

    # Upsert the catalogue metadata used by stats (durations + genres).
    for artist in catalog:
        akey = artist_key(artist.name)
        artist_row = session.scalar(select(Artist).where(Artist.artist_key == akey))
        if artist_row is None:
            artist_row = Artist(artist_key=akey, name=artist.name, genres=[])
            session.add(artist_row)
        artist_row.name = artist.name
        artist_row.genres = artist.genres
        artist_row.genres_fetched_at = now
        for track in artist.tracks:
            tkey = track_key(artist.name, track.title)
            track_row = session.scalar(select(TrackMeta).where(TrackMeta.track_key == tkey))
            if track_row is None:
                track_row = TrackMeta(
                    track_key=tkey, artist_name=artist.name, track_name=track.title
                )
                session.add(track_row)
            track_row.duration_ms = track.duration_seconds * 1000
            track_row.duration_source = "demo"
            track_row.mb_fetched_at = now
    session.commit()

    rng = random.Random(seed)
    weights = [artist.weight for artist in catalog]

    def pick_artist() -> DemoArtist:
        return rng.choices(catalog, weights=weights, k=1)[0]

    buffer: list[ScrobblePayload] = []
    inserted = 0
    newest: datetime | None = None

    def flush() -> None:
        nonlocal inserted
        if not buffer:
            return
        result = insert_scrobbles(session, user_name, buffer, source="demo")
        inserted += result.inserted
        buffer.clear()
        session.commit()
        if progress is not None:
            progress(inserted)

    day = start_date
    while day <= end_date:
        is_weekend = day.weekday() >= 5
        skip_probability = 0.16 if is_weekend else 0.26
        if rng.random() < skip_probability:
            day += timedelta(days=1)
            continue

        sessions = rng.choices(
            [1, 2, 3],
            weights=[0.70, 0.25, 0.05] if is_weekend else [0.82, 0.16, 0.02],
            k=1,
        )[0]

        for _ in range(sessions):
            hour = rng.choices(range(24), weights=_HOUR_WEIGHTS, k=1)[0]
            minute = rng.randrange(60)
            local_start = datetime(day.year, day.month, day.day, hour, minute, tzinfo=tz)
            cursor = local_start.astimezone(UTC)
            session_len = rng.randint(4, 9) if is_weekend else rng.randint(2, 7)
            last_pick: tuple[DemoArtist, DemoTrack] | None = None

            for _ in range(session_len):
                if cursor.astimezone(tz).date() != day:
                    break
                if last_pick is not None and rng.random() < 0.08:
                    artist, track = last_pick
                else:
                    artist = pick_artist()
                    track = rng.choice(artist.tracks)
                    last_pick = (artist, track)

                duration_ms = track.duration_seconds * 1000
                buffer.append(
                    ScrobblePayload(
                        listened_at=cursor,
                        artist_name=artist.name,
                        track_name=track.title,
                        album_name=track.album,
                        duration_ms=duration_ms,
                    )
                )
                newest = max(newest, cursor) if newest is not None else cursor
                cursor += timedelta(milliseconds=duration_ms + rng.randint(0, 12) * 1000)

        if len(buffer) >= 500:
            flush()
        day += timedelta(days=1)

    flush()

    state = session.get(SyncState, user_name)
    if state is None:
        state = SyncState(user_name=user_name)
        session.add(state)
    if newest is not None:
        state.last_listened_at = (
            max(ensure_utc(state.last_listened_at), ensure_utc(newest))
            if state.last_listened_at is not None
            else ensure_utc(newest)
        )
    state.last_synced_at = now
    state.last_source = "demo"
    session.commit()
    return inserted
