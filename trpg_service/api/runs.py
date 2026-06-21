from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from trpg_service.storage.db import session_scope
from trpg_service.storage.repositories import create_run, get_run

router = APIRouter(prefix="/runs", tags=["runs"])


class CreateRunRequest(BaseModel):
    table_id: str = Field(alias="tableId")
    prepared_bundle_artifact_id: str = Field(alias="preparedBundleArtifactId")


def run_payload(run) -> dict:
    return {
        "id": run.id,
        "tableId": run.table_id,
        "currentRunArtifactId": run.current_run_artifact_id,
        "status": run.status,
        "turnIndex": run.turn_index,
    }


@router.post("")
def post_run(payload: CreateRunRequest, request: Request) -> dict:
    with session_scope(request.app.state.engine) as session:
        run = create_run(
            session,
            table_id=payload.table_id,
            current_run_artifact_id=payload.prepared_bundle_artifact_id,
        )
        return run_payload(run)


@router.get("/{run_id}")
def read_run(run_id: str, request: Request) -> dict:
    with session_scope(request.app.state.engine) as session:
        run = get_run(session, run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="run not found")
        return run_payload(run)
