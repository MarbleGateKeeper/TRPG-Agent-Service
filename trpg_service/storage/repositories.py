from dataclasses import asdict

from sqlalchemy import select
from sqlalchemy.orm import Session

from trpg_service.floor.delivery_plan import Delivery
from trpg_service.storage.models import (
    ArtifactRecord,
    NapCatBindingRecord,
    OutboxRecord,
    RunRecord,
    TableRecord,
)


def add_artifact(session: Session, artifact: ArtifactRecord) -> ArtifactRecord:
    session.add(artifact)
    session.flush()
    session.refresh(artifact)
    return artifact


def get_artifact(session: Session, artifact_id: str) -> ArtifactRecord | None:
    return session.get(ArtifactRecord, artifact_id)


def create_table(
    session: Session,
    name: str,
    project_id: str | None = None,
    scenario_artifact_id: str | None = None,
    session_artifact_id: str | None = None,
    prepared_bundle_artifact_id: str | None = None,
) -> TableRecord:
    table = TableRecord(
        project_id=project_id,
        name=name,
        scenario_artifact_id=scenario_artifact_id,
        session_artifact_id=session_artifact_id,
        prepared_bundle_artifact_id=prepared_bundle_artifact_id,
        status="lobby",
    )
    session.add(table)
    session.flush()
    session.refresh(table)
    return table


def get_table(session: Session, table_id: str) -> TableRecord | None:
    return session.get(TableRecord, table_id)


def create_run(
    session: Session,
    table_id: str,
    current_run_artifact_id: str,
) -> RunRecord:
    run = RunRecord(
        table_id=table_id,
        current_run_artifact_id=current_run_artifact_id,
        status="ready",
        turn_index=0,
        last_turn_job_id=None,
    )
    session.add(run)
    session.flush()
    session.refresh(run)
    return run


def get_run(session: Session, run_id: str) -> RunRecord | None:
    return session.get(RunRecord, run_id)


def create_outbox_item(
    session: Session,
    delivery: Delivery,
    action: dict | None,
) -> OutboxRecord:
    item = OutboxRecord(
        delivery=asdict(delivery),
        action=action,
        status="pending",
        response=None,
        error=None,
    )
    session.add(item)
    session.flush()
    session.refresh(item)
    return item


def get_outbox_item(session: Session, item_id: str) -> OutboxRecord | None:
    return session.get(OutboxRecord, item_id)


def list_outbox_items(session: Session) -> list[OutboxRecord]:
    return list(session.scalars(select(OutboxRecord).order_by(OutboxRecord.created_at)))


def mark_outbox_receipt(session: Session, item_id: str, response: dict) -> OutboxRecord | None:
    item = get_outbox_item(session, item_id)
    if item is None:
        return None
    item.response = response
    if response.get("status") == "ok":
        item.status = "sent"
        item.error = None
    else:
        item.status = "failed"
        item.error = str(response.get("wording") or response.get("message") or "delivery failed")
    session.flush()
    session.refresh(item)
    return item


def upsert_napcat_binding(
    session: Session,
    group_id: str,
    table_id: str,
    run_id: str,
) -> NapCatBindingRecord:
    binding = get_napcat_binding_by_group(session, group_id)
    if binding is None:
        binding = NapCatBindingRecord(
            group_id=group_id,
            table_id=table_id,
            run_id=run_id,
        )
        session.add(binding)
    else:
        binding.table_id = table_id
        binding.run_id = run_id
    session.flush()
    session.refresh(binding)
    return binding


def get_napcat_binding_by_group(
    session: Session,
    group_id: str,
) -> NapCatBindingRecord | None:
    return session.scalar(
        select(NapCatBindingRecord).where(NapCatBindingRecord.group_id == group_id)
    )


def list_napcat_bindings(session: Session) -> list[NapCatBindingRecord]:
    return list(
        session.scalars(select(NapCatBindingRecord).order_by(NapCatBindingRecord.created_at))
    )
