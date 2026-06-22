from pathlib import Path

from sqlalchemy.engine import Engine

from trpg_service.artifacts.contracts import (
    PREPARED_TO_RUN,
    artifact_satisfies_bundle_contract,
)
from trpg_service.floor.runtime import GroupRunStartResult
from trpg_service.storage.db import session_scope
from trpg_service.storage.run_artifacts import register_initial_run_from_prepared_bundle
from trpg_service.storage.repositories import (
    create_run,
    create_table,
    get_artifact,
    get_job,
    upsert_napcat_binding,
    upsert_seat_binding,
)


class DatabaseGroupRunStarter:
    def __init__(self, engine: Engine, artifact_root: str | Path):
        self.engine = engine
        self.artifact_root = Path(artifact_root)

    def __call__(self, group_id: str, prepared_bundle_artifact_id: str) -> GroupRunStartResult:
        with session_scope(self.engine) as session:
            artifact = get_artifact(session, prepared_bundle_artifact_id)
            if artifact is None:
                return GroupRunStartResult(
                    ok=False,
                    message=f"找不到 artifact：{prepared_bundle_artifact_id}",
                )
            if not artifact_satisfies_bundle_contract(artifact, PREPARED_TO_RUN):
                return GroupRunStartResult(
                    ok=False,
                    message="只能用有效的 prepared-bundle 启动跑团。",
                )
            table = create_table(
                session,
                name=f"QQ Group {group_id}",
                prepared_bundle_artifact_id=prepared_bundle_artifact_id,
            )
            initial_run_artifact = register_initial_run_from_prepared_bundle(
                session=session,
                artifact_root=self.artifact_root,
                prepared_bundle_path=artifact.path,
                prepared_bundle_artifact_id=prepared_bundle_artifact_id,
            )
            run = create_run(
                session,
                table_id=table.id,
                current_run_artifact_id=initial_run_artifact.id,
            )
            upsert_napcat_binding(
                session,
                group_id=group_id,
                table_id=table.id,
                run_id=run.id,
            )
            source = artifact.source or {}
            source_job_id = source.get("jobId")
            source_job = get_job(session, source_job_id) if source_job_id else None
            if source_job is not None:
                for user_id, seat_key in (
                    (source_job.checkpoint or {}).get("prepareSeatBindings") or {}
                ).items():
                    upsert_seat_binding(
                        session,
                        platform="napcat",
                        group_id=group_id,
                        table_id=table.id,
                        run_id=run.id,
                        user_id=str(user_id),
                        seat_key=str(seat_key),
                    )
            return GroupRunStartResult(
                ok=True,
                table_id=table.id,
                run_id=run.id,
                prepared_bundle_artifact_id=prepared_bundle_artifact_id,
                message=(
                    "门已经推开，当前 QQ 群的跑团已经开场。\n"
                    "入座后就可以在群里行动；需要私密行动时，直接私聊我。"
                ),
            )
