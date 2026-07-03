from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from trpg_service.api.auth import require_admin_token
from trpg_service.storage.db import session_scope
from trpg_service.storage.repositories import (
    get_run,
    get_table,
    list_napcat_bindings,
    upsert_napcat_binding,
)

router = APIRouter(
    prefix="/adapters/napcat/bindings",
    tags=["napcat"],
    dependencies=[Depends(require_admin_token)],
)


class UpsertNapCatBindingRequest(BaseModel):
    group_id: str = Field(alias="groupId")
    table_id: str = Field(alias="tableId")
    run_id: str = Field(alias="runId")


def napcat_binding_payload(binding) -> dict:
    return {
        "id": binding.id,
        "adapter": binding.adapter,
        "groupId": binding.group_id,
        "tableId": binding.table_id,
        "runId": binding.run_id,
    }


@router.post("")
def post_napcat_binding(payload: UpsertNapCatBindingRequest, request: Request) -> dict:
    with session_scope(request.app.state.engine) as session:
        if get_table(session, payload.table_id) is None:
            raise HTTPException(status_code=404, detail="table not found")
        run = get_run(session, payload.run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="run not found")
        if run.table_id != payload.table_id:
            raise HTTPException(status_code=409, detail="run does not belong to table")
        binding = upsert_napcat_binding(
            session,
            group_id=payload.group_id,
            table_id=payload.table_id,
            run_id=payload.run_id,
        )
        return napcat_binding_payload(binding)


@router.get("")
def read_napcat_bindings(request: Request) -> dict:
    with session_scope(request.app.state.engine) as session:
        return {
            "items": [
                napcat_binding_payload(binding) for binding in list_napcat_bindings(session)
            ]
        }
