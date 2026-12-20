from __future__ import annotations

import os
from collections.abc import Iterator

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

os.environ["REWIND_USER"] = "test"
os.environ["REWIND_TIMEZONE"] = "UTC"
os.environ["DATABASE_URL"] = "sqlite+pysqlite:///:memory:"
os.environ["BASIC_AUTH_USERNAME"] = ""
os.environ["BASIC_AUTH_PASSWORD"] = ""
os.environ["PUBLIC_PREVIEW_RATE_LIMIT"] = "1000"

import app.models  # noqa: E402, F401
from app.db import Base  # noqa: E402


@pytest.fixture
def session_factory(tmp_path) -> Iterator[sessionmaker[Session]]:
    engine = create_engine(
        f"sqlite+pysqlite:///{tmp_path / 'test.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    yield factory
    engine.dispose()


@pytest.fixture
def session(session_factory: sessionmaker[Session]) -> Iterator[Session]:
    with session_factory() as db_session:
        yield db_session
