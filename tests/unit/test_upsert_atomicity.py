from contextlib import contextmanager

from sqlalchemy import event, func, select

from trpg_service.storage.models import (
    ArtifactRecord,
    NapCatBindingRecord,
    SeatBindingRecord,
    StageRouteBindingRecord,
)
from trpg_service.storage.repositories import add_artifact, create_run, create_table
from trpg_service.storage.napcat_binding_repository import upsert_napcat_binding
from trpg_service.storage.seat_binding_repository import upsert_seat_binding
from trpg_service.storage.stage_route_repository import (
    upsert_group_stage_route,
    upsert_private_stage_route,
)


@contextmanager
def record_sql(session):
    statements: list[str] = []

    def before_cursor_execute(
        _conn,
        _cursor,
        statement,
        _parameters,
        _context,
        _executemany,
    ):
        statements.append(statement.lower())

    engine = session.get_bind()
    event.listen(engine, "before_cursor_execute", before_cursor_execute)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", before_cursor_execute)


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
        source={"type": "test"},
    )


def create_parent_run(session):
    artifact = add_artifact(session, prepared_bundle_artifact())
    table = create_table(
        session,
        name="Atomic Table",
        prepared_bundle_artifact_id=artifact.id,
    )
    run = create_run(
        session,
        table_id=table.id,
        current_run_artifact_id=artifact.id,
    )
    return table, run


def assert_on_conflict_used(statements: list[str]) -> None:
    assert any(" on conflict " in statement for statement in statements)


def test_upsert_seat_binding_uses_on_conflict_and_updates_active_row(db_session):
    table, run = create_parent_run(db_session)

    with record_sql(db_session) as statements:
        first = upsert_seat_binding(
            db_session,
            platform="napcat",
            group_id="100",
            table_id=table.id,
            run_id=run.id,
            user_id="200",
            seat_key="s1",
        )
        second = upsert_seat_binding(
            db_session,
            platform="napcat",
            group_id="101",
            table_id=table.id,
            run_id=run.id,
            user_id="200",
            seat_key="s2",
        )

    rows = db_session.scalars(select(SeatBindingRecord)).all()
    assert len(rows) == 1
    assert rows[0].id == first.id == second.id
    assert rows[0].group_id == "101"
    assert rows[0].seat_key == "s2"
    assert_on_conflict_used(statements)


def test_upsert_group_stage_route_uses_on_conflict_and_updates_active_row(db_session):
    with record_sql(db_session) as statements:
        first = upsert_group_stage_route(
            db_session,
            group_id="100",
            stage="build-world",
        )
        second = upsert_group_stage_route(
            db_session,
            group_id="100",
            stage="prepare-world",
        )

    rows = db_session.scalars(select(StageRouteBindingRecord)).all()
    assert len(rows) == 1
    assert rows[0].id == first.id == second.id
    assert rows[0].stage == "prepare-world"
    assert rows[0].group_id == "100"
    assert rows[0].user_id is None
    assert_on_conflict_used(statements)


def test_upsert_private_stage_route_uses_on_conflict_and_updates_active_row(db_session):
    with record_sql(db_session) as statements:
        first = upsert_private_stage_route(
            db_session,
            user_id="200",
            group_id="100",
            stage="build-world",
        )
        second = upsert_private_stage_route(
            db_session,
            user_id="200",
            group_id="101",
            stage="prepare-world",
        )

    rows = db_session.scalars(select(StageRouteBindingRecord)).all()
    assert len(rows) == 1
    assert rows[0].id == first.id == second.id
    assert rows[0].stage == "prepare-world"
    assert rows[0].group_id == "101"
    assert rows[0].user_id == "200"
    assert_on_conflict_used(statements)


def test_upsert_napcat_binding_uses_on_conflict_and_updates_active_row(db_session):
    first_table, first_run = create_parent_run(db_session)
    second_table, second_run = create_parent_run(db_session)

    with record_sql(db_session) as statements:
        first = upsert_napcat_binding(
            db_session,
            group_id="100",
            table_id=first_table.id,
            run_id=first_run.id,
        )
        second = upsert_napcat_binding(
            db_session,
            group_id="100",
            table_id=second_table.id,
            run_id=second_run.id,
        )

    row_count = db_session.scalar(select(func.count()).select_from(NapCatBindingRecord))
    row = db_session.scalar(select(NapCatBindingRecord))
    assert row_count == 1
    assert row is not None
    assert row.id == first.id == second.id
    assert row.table_id == second_table.id
    assert row.run_id == second_run.id
    assert_on_conflict_used(statements)
