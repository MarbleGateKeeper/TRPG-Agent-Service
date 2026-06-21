from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from trpg_service.storage.db import session_scope
from trpg_service.storage.repositories import create_table, get_table

router = APIRouter(prefix="/tables", tags=["tables"])


class CreateTableRequest(BaseModel):
    name: str
    prepared_bundle_artifact_id: str | None = Field(default=None, alias="preparedBundleArtifactId")


def table_payload(table) -> dict:
    return {
        "id": table.id,
        "name": table.name,
        "status": table.status,
        "preparedBundleArtifactId": table.prepared_bundle_artifact_id,
    }


@router.post("")
def post_table(payload: CreateTableRequest, request: Request) -> dict:
    with session_scope(request.app.state.engine) as session:
        table = create_table(
            session,
            name=payload.name,
            prepared_bundle_artifact_id=payload.prepared_bundle_artifact_id,
        )
        return table_payload(table)


@router.get("/{table_id}")
def read_table(table_id: str, request: Request) -> dict:
    with session_scope(request.app.state.engine) as session:
        table = get_table(session, table_id)
        if table is None:
            raise HTTPException(status_code=404, detail="table not found")
        return table_payload(table)
