from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from trpg_service.storage.models import NapCatBindingRecord, utcnow


def upsert_napcat_binding(
    session: Session,
    group_id: str,
    table_id: str,
    run_id: str,
) -> NapCatBindingRecord:
    now = utcnow()
    statement = (
        sqlite_insert(NapCatBindingRecord)
        .values(
            group_id=group_id,
            table_id=table_id,
            run_id=run_id,
            updated_at=now,
        )
        .on_conflict_do_update(
            index_elements=["group_id"],
            set_={
                "table_id": table_id,
                "run_id": run_id,
                "updated_at": now,
            },
        )
    )
    session.execute(statement)
    session.flush()
    binding = get_napcat_binding_by_group(session, group_id)
    if binding is None:
        raise RuntimeError("napcat binding upsert did not return a row")
    session.refresh(binding)
    return binding


def get_napcat_binding_by_group(
    session: Session,
    group_id: str,
) -> NapCatBindingRecord | None:
    return session.scalar(
        select(NapCatBindingRecord)
        .where(NapCatBindingRecord.group_id == group_id)
        .execution_options(populate_existing=True)
    )


def list_napcat_bindings(session: Session) -> list[NapCatBindingRecord]:
    return list(
        session.scalars(select(NapCatBindingRecord).order_by(NapCatBindingRecord.created_at))
    )
