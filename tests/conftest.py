import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlmodel import Session, SQLModel

from api.main import create_app
from evals.harness import Env
from mcp_server.database import init_db, make_engine
from settings import Settings


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    # CI sets TEST_DATABASE_URL to run this same suite against PostgreSQL.
    url = os.environ.get("TEST_DATABASE_URL", f"sqlite:///{tmp_path / 'test.db'}")
    return Settings(_env_file=None, database_url=url, export_dir=tmp_path / "exports")


@pytest.fixture
def engine(settings: Settings) -> Iterator[Engine]:
    engine = make_engine(settings.database_url)
    SQLModel.metadata.drop_all(engine)
    init_db(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def env(engine: Engine, settings: Settings) -> Iterator[Env]:
    with Session(engine) as session:
        yield Env(session, settings)


@pytest.fixture
def client(engine: Engine, settings: Settings) -> Iterator[TestClient]:
    app = create_app(settings)
    with TestClient(app) as client:
        yield client
    app.state.engine.dispose()
