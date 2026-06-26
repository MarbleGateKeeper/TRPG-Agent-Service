from sqlalchemy import select
from sqlalchemy.orm import Session

from trpg_service.storage.models import NapCatBindingRecord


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
