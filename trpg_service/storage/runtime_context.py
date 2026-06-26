from sqlalchemy.engine import Engine

from trpg_service.adapters.napcat.onebot_events import NormalizedNapCatEvent
from trpg_service.floor.runtime import RuntimeContext
from trpg_service.storage.db import session_scope
from trpg_service.storage.napcat_binding_repository import get_napcat_binding_by_group
from trpg_service.storage.table_run_repository import get_run, get_table


class NapCatBindingRuntimeContextResolver:
    def __init__(self, engine: Engine):
        self.engine = engine

    def __call__(self, event: NormalizedNapCatEvent) -> RuntimeContext | None:
        if event.group_id is None:
            return None
        with session_scope(self.engine) as session:
            binding = get_napcat_binding_by_group(session, event.group_id)
            if binding is None:
                return None
            run = get_run(session, binding.run_id)
            table = get_table(session, binding.table_id)
            input_artifact_ids = []
            if table is not None and table.prepared_bundle_artifact_id:
                input_artifact_ids.append(table.prepared_bundle_artifact_id)
            if run is not None:
                input_artifact_ids.append(run.current_run_artifact_id)
            return RuntimeContext(
                table_id=binding.table_id,
                run_id=binding.run_id,
                input_artifact_ids=input_artifact_ids,
                platform_group_id=binding.group_id,
            )
