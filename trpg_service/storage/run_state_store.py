import os
from pathlib import Path

from sqlalchemy.engine import Engine

from trpg_service.floor.audience import AudienceEnvelope
from trpg_service.floor.delivery_plan import Delivery
from trpg_service.runners.run_state_validation import RunStateInvariantContext
from trpg_service.storage.db import session_scope
from trpg_service.storage.run_artifacts import PersistTurnResult, register_next_run_after_turn


class DatabaseRunStateStore:
    def __init__(self, engine: Engine, artifact_root: str | Path):
        self.engine = engine
        self.artifact_root = Path(artifact_root)
        self.strict_state = os.environ.get("RUN_STRICT_STATE", "").strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }

    def persist_turn(
        self,
        run_id: str,
        messages: list[dict],
        envelopes: list[AudienceEnvelope],
        run_state_patch: dict | None = None,
        run_state_invariant_context: RunStateInvariantContext | None = None,
        runtime_context_diagnostics: dict | None = None,
        numeric_fallback_trace: list[dict] | None = None,
        deliveries_with_actions: list[tuple[Delivery, dict | None]] | None = None,
    ) -> PersistTurnResult | None:
        with session_scope(self.engine) as session:
            return register_next_run_after_turn(
                session=session,
                artifact_root=self.artifact_root,
                run_id=run_id,
                messages=messages,
                envelopes=envelopes,
                run_state_patch=run_state_patch,
                run_state_invariant_context=run_state_invariant_context,
                runtime_context_diagnostics=runtime_context_diagnostics,
                numeric_fallback_trace=numeric_fallback_trace,
                strict_state=self.strict_state,
                deliveries_with_actions=deliveries_with_actions,
            )
