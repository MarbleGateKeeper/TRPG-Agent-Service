from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.db import create_sqlite_engine, create_tables
from trpg_service.storage.repositories import (
    add_artifact,
    create_run,
    create_table,
    get_run,
    get_seat_binding_by_user,
    get_table,
    upsert_seat_binding,
)


def prepared_bundle_artifact() -> ArtifactRecord:
    return ArtifactRecord(
        kind="prepared-bundle",
        project_id=None,
        path="memory://prepared.zip",
        sha256="0" * 64,
        size_bytes=1,
        schema_name=None,
        validation_status="skipped",
        validation_report=None,
        bundle_status="valid",
        bundle_manifest=None,
        source={"type": "imported-local", "sourcePath": "memory://prepared.zip"},
    )


def test_create_table_persists_lobby_table(db_session):
    table = create_table(db_session, name="Evening Table")

    loaded = get_table(db_session, table.id)

    assert loaded is not None
    assert loaded.id.startswith("tbl_")
    assert loaded.name == "Evening Table"
    assert loaded.status == "lobby"


def test_create_run_from_prepared_bundle(db_session):
    artifact = add_artifact(db_session, prepared_bundle_artifact())
    table = create_table(
        db_session,
        name="Evening Table",
        prepared_bundle_artifact_id=artifact.id,
    )

    run = create_run(
        db_session,
        table_id=table.id,
        current_run_artifact_id=artifact.id,
    )
    loaded = get_run(db_session, run.id)

    assert loaded is not None
    assert loaded.id.startswith("run_")
    assert loaded.table_id == table.id
    assert loaded.current_run_artifact_id == artifact.id
    assert loaded.status == "ready"
    assert loaded.turn_index == 0


def test_upsert_seat_binding_persists_private_message_context(db_session):
    artifact = add_artifact(db_session, prepared_bundle_artifact())
    table = create_table(
        db_session,
        name="Evening Table",
        prepared_bundle_artifact_id=artifact.id,
    )
    run = create_run(
        db_session,
        table_id=table.id,
        current_run_artifact_id=artifact.id,
    )

    upsert_seat_binding(
        db_session,
        platform="napcat",
        group_id="100",
        table_id=table.id,
        run_id=run.id,
        user_id="200",
        seat_key="s1",
    )

    loaded = get_seat_binding_by_user(db_session, platform="napcat", user_id="200")

    assert loaded is not None
    assert loaded.group_id == "100"
    assert loaded.table_id == table.id
    assert loaded.run_id == run.id
    assert loaded.seat_key == "s1"


def test_sqlite_engine_creates_parent_directory(tmp_path):
    db_path = tmp_path / "missing" / "service.db"
    engine = create_sqlite_engine(f"sqlite:///{db_path}")

    create_tables(engine)

    assert db_path.exists()
