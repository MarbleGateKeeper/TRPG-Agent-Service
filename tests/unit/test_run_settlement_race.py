from sqlalchemy import inspect

from trpg_service.storage.db import create_sqlite_engine, create_tables


def test_run_durability_columns_exist_and_migration_is_idempotent(tmp_path):
    url = f"sqlite:///{tmp_path / 'runs.db'}"
    engine = create_sqlite_engine(url)
    create_tables(engine)
    create_tables(engine)  # second call must be a no-op, not raise

    columns = {c["name"] for c in inspect(engine).get_columns("runs")}
    assert {"last_applied_turn_key", "lease_token", "lease_expires_at"} <= columns
