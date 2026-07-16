import ast
from pathlib import Path

from trpg_service.storage import repositories

EXPECTED_EXPORTS = {
    "AccountStore",
    "AchievementDefinitionStore",
    "AchievementAwardStore",
    "CanonNodeStore",
    "CardAssistMessageStore",
    "CardNodeStore",
    "CardSnapshotStore",
    "CharacterCardStore",
    "ContentEntryStore",
    "ContentPackageStore",
    "EvolutionProposalStore",
    "GroupWhitelistStore",
    "PublishGrantStore",
    "PlayTableSeatStore",
    "PlayTableSettlementStore",
    "PlayTableSettlementDecisionStore",
    "PlayTableStore",
    "ScenarioStore",
    "SeriesStore",
    "WebSessionStore",
    "add_artifact",
    "add_build_workbench_token",
    "advance_run_current_artifact",
    "append_stage_session_event",
    "create_outbox_item",
    "create_run",
    "create_table",
    "get_artifact",
    "get_build_workbench_token_by_hash",
    "get_napcat_binding_by_group",
    "get_or_create_stage_session",
    "get_outbox_item",
    "get_run",
    "get_run_controls",
    "get_seat_binding_by_user",
    "get_seat_binding_for_run_user",
    "get_stage_session",
    "get_table",
    "list_active_build_workbench_tokens",
    "list_build_workbench_stage_sessions",
    "list_napcat_bindings",
    "list_outbox_items",
    "list_stage_session_events",
    "list_unrevoked_build_workbench_tokens",
    "mark_outbox_receipt",
    "revoke_build_workbench_tokens_for_session",
    "update_stage_session_workspace",
    "upsert_group_stage_route",
    "upsert_napcat_binding",
    "upsert_private_stage_route",
    "upsert_seat_binding",
}


def test_repositories_module_uses_explicit_exports():
    source = Path(repositories.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)

    assert not any(
        isinstance(node, ast.ImportFrom) and any(alias.name == "*" for alias in node.names)
        for node in ast.walk(tree)
    )
    assert set(repositories.__all__) == EXPECTED_EXPORTS
