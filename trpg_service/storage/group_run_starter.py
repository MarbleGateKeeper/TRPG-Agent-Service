from sqlalchemy.engine import Engine

from trpg_service.floor.runtime import GroupRunStartResult
from trpg_service.storage.db import session_scope
from trpg_service.storage.repositories import (
    create_run,
    create_table,
    get_artifact,
    upsert_napcat_binding,
)


class DatabaseGroupRunStarter:
    def __init__(self, engine: Engine):
        self.engine = engine

    def __call__(self, group_id: str, prepared_bundle_artifact_id: str) -> GroupRunStartResult:
        with session_scope(self.engine) as session:
            artifact = get_artifact(session, prepared_bundle_artifact_id)
            if artifact is None:
                return GroupRunStartResult(
                    ok=False,
                    message=f"找不到 artifact：{prepared_bundle_artifact_id}",
                )
            if artifact.kind != "prepared-bundle" or artifact.bundle_status != "valid":
                return GroupRunStartResult(
                    ok=False,
                    message="只能用有效的 prepared-bundle 启动跑团。",
                )
            table = create_table(
                session,
                name=f"QQ Group {group_id}",
                prepared_bundle_artifact_id=prepared_bundle_artifact_id,
            )
            run = create_run(
                session,
                table_id=table.id,
                current_run_artifact_id=prepared_bundle_artifact_id,
            )
            upsert_napcat_binding(
                session,
                group_id=group_id,
                table_id=table.id,
                run_id=run.id,
            )
            return GroupRunStartResult(
                ok=True,
                table_id=table.id,
                run_id=run.id,
                prepared_bundle_artifact_id=prepared_bundle_artifact_id,
                message=(
                    "已为当前 QQ 群启动跑团。\n"
                    f"table={table.id}\n"
                    f"run={run.id}\n"
                    f"preparedBundle={prepared_bundle_artifact_id}"
                ),
            )
