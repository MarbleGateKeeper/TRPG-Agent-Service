from sqlalchemy.engine import Engine

from trpg_service.adapters.napcat.onebot_events import NormalizedNapCatEvent
from trpg_service.floor.runtime import RuntimeContext
from trpg_service.storage.db import session_scope
from trpg_service.storage.repositories import get_napcat_binding_by_group, get_run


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
            input_artifact_ids = [run.current_run_artifact_id] if run is not None else []
            return RuntimeContext(
                table_id=binding.table_id,
                run_id=binding.run_id,
                input_artifact_ids=input_artifact_ids,
            )
