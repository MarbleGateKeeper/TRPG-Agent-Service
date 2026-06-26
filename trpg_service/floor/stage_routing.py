from __future__ import annotations

from dataclasses import dataclass


@dataclass
class StageRoutingController:
    route_store: object | None
    active_group_stages: dict[str, str]
    private_stage_contexts_by_user: dict[str, tuple[str, str]]

    def active_group_stage(self, group_id: str) -> str | None:
        stage = self.active_group_stages.get(group_id)
        if stage is not None:
            return stage
        if self.route_store is None:
            return None
        stage = self.route_store.active_group_stage(group_id)
        if stage is not None:
            self.active_group_stages[group_id] = stage
        return stage

    def private_stage_context(self, user_id: str) -> tuple[str, str] | None:
        context = self.private_stage_contexts_by_user.get(user_id)
        if context is not None:
            return context
        if self.route_store is None:
            return None
        context = self.route_store.private_stage_context(user_id)
        if context is not None:
            self.private_stage_contexts_by_user[user_id] = context
        return context

    def activate_group_stage(
        self,
        group_id: str,
        stage: str,
        *,
        switched_by: dict | None = None,
    ) -> None:
        active_stage = self.active_group_stage(group_id)
        if active_stage is not None and active_stage != stage:
            self.clear_group_stage(
                group_id,
                stage=active_stage,
                cancelled_by=switched_by,
            )
        self.active_group_stages[group_id] = stage
        if self.route_store is not None:
            self.route_store.activate_group_stage(group_id, stage)

    def bind_private_stage(self, user_id: str, group_id: str, stage: str) -> None:
        self.private_stage_contexts_by_user[user_id] = (group_id, stage)
        if self.route_store is not None:
            self.route_store.bind_private_stage(user_id, group_id, stage)

    def clear_group_stage(
        self,
        group_id: str,
        *,
        stage: str | None = None,
        cancelled_by: dict | None = None,
    ) -> None:
        self.active_group_stages.pop(group_id, None)
        retained_contexts = {
            user_id: context
            for user_id, context in self.private_stage_contexts_by_user.items()
            if context[0] != group_id
        }
        self.private_stage_contexts_by_user.clear()
        self.private_stage_contexts_by_user.update(retained_contexts)
        if self.route_store is not None:
            self.route_store.clear_group_stage(group_id, stage, cancelled_by)
