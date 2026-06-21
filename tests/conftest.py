from pathlib import Path

import pytest

from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope


@pytest.fixture()
def db_session(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'test.db'}")
    create_tables(engine)
    with session_scope(engine) as session:
        yield session


@pytest.fixture()
def artifact_root(tmp_path) -> Path:
    root = tmp_path / "artifacts"
    root.mkdir()
    return root
