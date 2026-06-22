from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from trpg_service.artifacts.contracts import (
    PREPARED_TO_RUN,
    SCENARIO_TO_PREPARE,
    BundleContract,
    artifact_satisfies_bundle_contract,
)
from trpg_service.storage.db import session_scope
from trpg_service.storage.repositories import (
    add_job_event,
    create_job,
    get_artifact,
    get_job,
    list_job_events,
)

router = APIRouter(prefix="/jobs", tags=["jobs"])


class CreateJobRequest(BaseModel):
    project_id: str | None = Field(default=None, alias="projectId")
    table_id: str | None = Field(default=None, alias="tableId")
    run_id: str | None = Field(default=None, alias="runId")
    input_artifact_ids: list[str] = Field(default_factory=list, alias="inputArtifactIds")
    input: dict = Field(default_factory=dict)


class JobInputRequest(BaseModel):
    text: str
    seat_key: str | None = Field(default=None, alias="seatKey")


def event_payload(event) -> dict:
    return {
        "id": event.id,
        "jobId": event.job_id,
        "kind": event.kind,
        "payload": event.payload,
        "createdAt": event.created_at.isoformat(),
    }


def job_payload(job, events: list | None = None) -> dict:
    payload = {
        "id": job.id,
        "type": job.type,
        "projectId": job.project_id,
        "tableId": job.table_id,
        "runId": job.run_id,
        "status": job.status,
        "inputArtifactIds": job.input_artifact_ids,
        "outputArtifactIds": job.output_artifact_ids,
        "input": job.input,
        "result": job.result,
        "error": job.error,
        "checkpoint": job.checkpoint,
        "createdAt": job.created_at.isoformat(),
        "updatedAt": job.updated_at.isoformat(),
    }
    if events is not None:
        payload["events"] = [event_payload(event) for event in events]
    return payload


def starting_checkpoint(job_type: str) -> dict:
    steps = {
        "build-world": "onboarding",
        "prepare-world": "lobby",
        "run-world": "awaiting-turn",
    }
    return {"phase": job_type, "step": steps[job_type]}


def validate_required_artifact(
    session,
    artifact_ids: list[str],
    contract: BundleContract,
) -> None:
    for artifact_id in artifact_ids:
        artifact = get_artifact(session, artifact_id)
        if artifact is None:
            raise HTTPException(status_code=404, detail=f"artifact not found: {artifact_id}")
        if artifact_satisfies_bundle_contract(artifact, contract):
            return
    raise HTTPException(status_code=400, detail=f"valid {contract.kind} artifact required")


def create_interactive_job(job_type: str, payload: CreateJobRequest, request: Request) -> dict:
    with session_scope(request.app.state.engine) as session:
        if job_type == "prepare-world":
            validate_required_artifact(session, payload.input_artifact_ids, SCENARIO_TO_PREPARE)
        if job_type == "run-world":
            validate_required_artifact(session, payload.input_artifact_ids, PREPARED_TO_RUN)
        job = create_job(
            session,
            job_type=job_type,
            status="waiting-for-user",
            checkpoint=starting_checkpoint(job_type),
            project_id=payload.project_id,
            table_id=payload.table_id,
            run_id=payload.run_id,
            input_artifact_ids=payload.input_artifact_ids,
            input_payload=payload.input,
        )
        return job_payload(job)


@router.post("/build-world")
def post_build_world_job(payload: CreateJobRequest, request: Request) -> dict:
    return create_interactive_job("build-world", payload, request)


@router.post("/prepare-world")
def post_prepare_world_job(payload: CreateJobRequest, request: Request) -> dict:
    return create_interactive_job("prepare-world", payload, request)


@router.post("/run-world")
def post_run_world_job(payload: CreateJobRequest, request: Request) -> dict:
    return create_interactive_job("run-world", payload, request)


@router.get("/{job_id}")
def read_job(job_id: str, request: Request) -> dict:
    with session_scope(request.app.state.engine) as session:
        job = get_job(session, job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="job not found")
        return job_payload(job)


@router.get("/{job_id}/events")
def read_job_events(job_id: str, request: Request) -> dict:
    with session_scope(request.app.state.engine) as session:
        job = get_job(session, job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="job not found")
        return {"events": [event_payload(event) for event in list_job_events(session, job_id)]}


@router.post("/{job_id}/input")
def post_job_input(job_id: str, payload: JobInputRequest, request: Request) -> dict:
    event_payload_data = {"text": payload.text}
    if payload.seat_key is not None:
        event_payload_data["seatKey"] = payload.seat_key
    with session_scope(request.app.state.engine) as session:
        job = get_job(session, job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="job not found")
        add_job_event(session, job_id=job.id, kind="user-input", payload=event_payload_data)
        job.checkpoint = {
            **job.checkpoint,
            "lastInput": event_payload_data,
        }
        session.flush()
        session.refresh(job)
        return job_payload(job, events=list_job_events(session, job_id))
