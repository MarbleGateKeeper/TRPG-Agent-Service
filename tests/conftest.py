from pathlib import Path
import os

import pytest

from trpg_service.config import Settings
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope


# 测试进程强制封闭：不读仓库 .env、不打真实模型、不碰真实库。
os.environ["MODEL_PROVIDER"] = "fake"
os.environ["NAPCAT_ACCESS_TOKEN"] = "test-token"
os.environ.pop("OPENAI_API_KEY", None)
os.environ.pop("TRPG_DB_URL", None)
Settings.model_config["env_file"] = None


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
