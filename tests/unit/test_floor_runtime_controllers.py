from trpg_service.floor.stage_routing import StageRoutingController


class RecordingStageRouteStore:
    def __init__(self):
        self.group_stages = {}
        self.private_contexts = {}
        self.cleared = []

    def activate_group_stage(self, group_id: str, stage: str) -> None:
        self.group_stages[group_id] = stage

    def bind_private_stage(self, user_id: str, group_id: str, stage: str) -> None:
        self.private_contexts[user_id] = (group_id, stage)

    def active_group_stage(self, group_id: str) -> str | None:
        return self.group_stages.get(group_id)

    def private_stage_context(self, user_id: str) -> tuple[str, str] | None:
        return self.private_contexts.get(user_id)

    def clear_group_stage(
        self,
        group_id: str,
        stage: str | None = None,
        cancelled_by: dict | None = None,
    ) -> None:
        self.group_stages.pop(group_id, None)
        self.cleared.append((group_id, stage, cancelled_by))


def test_stage_routing_controller_caches_store_routes_and_clears_group():
    store = RecordingStageRouteStore()
    store.activate_group_stage("100", "prepare-world")
    active_group_stages = {}
    private_stage_contexts_by_user = {}
    controller = StageRoutingController(
        store,
        active_group_stages,
        private_stage_contexts_by_user,
    )

    assert controller.active_group_stage("100") == "prepare-world"
    assert active_group_stages == {"100": "prepare-world"}

    controller.bind_private_stage("200", "100", "prepare-world")
    assert private_stage_contexts_by_user == {"200": ("100", "prepare-world")}

    controller.clear_group_stage(
        "100",
        stage="prepare-world",
        cancelled_by={"reason": "test"},
    )

    assert active_group_stages == {}
    assert private_stage_contexts_by_user == {}
    assert store.cleared == [("100", "prepare-world", {"reason": "test"})]
