from sqlalchemy import text

from trpg_service.storage.db import create_sqlite_engine


def test_file_backed_sqlite_uses_wal_and_busy_timeout(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'pragma.db'}")
    with engine.connect() as connection:
        assert connection.execute(text("PRAGMA journal_mode")).scalar() == "wal"
        assert connection.execute(text("PRAGMA busy_timeout")).scalar() == 15000
        assert connection.execute(text("PRAGMA foreign_keys")).scalar() == 1
        assert connection.execute(text("PRAGMA synchronous")).scalar() == 1
