from trpg_service.floor.safety_pause import (
    RunControlState,
    SafetyState,
    run_controls_from_dict,
    run_controls_to_dict,
)
from trpg_service.storage.artifact_repository import add_artifact
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.table_run_repository import (
    create_run,
    create_table,
    get_run_controls,
    set_run_controls,
)


def _prepared_bundle_artifact() -> ArtifactRecord:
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


def _create_run_id(engine) -> str:
    with session_scope(engine) as session:
        artifact = add_artifact(session, _prepared_bundle_artifact())
        table = create_table(
            session,
            name="Evening Table",
            prepared_bundle_artifact_id=artifact.id,
        )
        run = create_run(
            session,
            table_id=table.id,
            current_run_artifact_id=artifact.id,
        )
        return run.id


def test_run_controls_roundtrip():
    state = RunControlState(
        waiting_for=["s1"],
        turn_finished=True,
        phase_finished=False,
        safety=SafetyState(
            active=True,
            signal="x-card",
            seat_key="s2",
            channel="group",
            user_id="10001",
            resolution=None,
            rewrite="淡出这一幕",
            review_notes=["skip gore"],
        ),
    )
    assert run_controls_from_dict(run_controls_to_dict(state)) == state


def test_run_controls_store_roundtrip(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'controls.db'}")
    create_tables(engine)
    run_id = _create_run_id(engine)
    payload = run_controls_to_dict(
        RunControlState(safety=SafetyState(active=True, signal="pause"))
    )

    with session_scope(engine) as session:
        set_run_controls(session, run_id, payload)
    with session_scope(engine) as session:
        assert get_run_controls(session, run_id) == payload
