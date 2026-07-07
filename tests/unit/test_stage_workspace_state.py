from trpg_service.stage_sessions.workspace_state import (
    append_draft,
    build_workbench,
    build_workspace,
    draft_versions,
    latest_draft,
    material_index,
    prepare_workspace,
    run_workspace,
    runtime_context,
    set_runtime_context,
    upsert_by_id,
)


def test_container_accessors_normalize_shapes():
    workspace = {"buildWorkspace": [], "draftVersions": "bad"}

    assert build_workspace(workspace) == {}
    assert prepare_workspace(workspace) == {}
    assert run_workspace(workspace) == {}
    assert build_workbench(workspace) == {}
    assert draft_versions(workspace) == []
    assert material_index(workspace) == []

    assert isinstance(workspace["buildWorkspace"], dict)
    assert isinstance(workspace["prepareWorkspace"], dict)
    assert isinstance(workspace["runWorkspace"], dict)
    assert isinstance(workspace["buildWorkbench"], dict)
    assert isinstance(workspace["draftVersions"], list)
    assert isinstance(workspace["materialIndex"], list)


def test_latest_draft_uses_highest_version_for_product_type():
    workspace = {}
    append_draft(workspace, {"id": "draft_1", "draftType": "scenario", "version": 1})
    append_draft(workspace, {"id": "draft_2", "draftType": "scenario", "version": 2})
    append_draft(workspace, {"id": "draft_3", "draftType": "rule-package", "version": 3})

    assert latest_draft(workspace, "scenario")["id"] == "draft_2"
    assert latest_draft(workspace, "rule-package")["id"] == "draft_3"
    assert latest_draft(workspace, "background-package") is None


def test_append_draft_prunes_content_beyond_retention():
    workspace = {}
    for version in range(1, 6):
        append_draft(
            workspace,
            {"id": "draft_1", "draftType": "scenario", "version": version, "content": {"v": version}},
        )
    drafts = workspace["draftVersions"]
    assert [d["version"] for d in drafts] == [1, 2, 3, 4, 5]
    assert ["content" in d for d in drafts] == [False, False, True, True, True]


def test_append_draft_prunes_per_draft_type():
    workspace = {}
    for version in range(1, 5):
        append_draft(
            workspace,
            {"id": "draft_scn", "draftType": "scenario", "version": version, "content": {"v": version}},
        )
    append_draft(
        workspace,
        {"id": "draft_rule", "draftType": "rule-package", "version": 1, "content": {"r": 1}},
    )
    scenario = [d for d in workspace["draftVersions"] if d["draftType"] == "scenario"]
    rule = [d for d in workspace["draftVersions"] if d["draftType"] == "rule-package"]
    assert ["content" in d for d in scenario] == [False, True, True, True]
    assert "content" in rule[0]


def test_runtime_context_round_trip():
    workspace = {}
    set_runtime_context(workspace, {"stage": "prepare-world", "groupId": "100", "userId": "200"})

    assert runtime_context(workspace) == {
        "stage": "prepare-world",
        "groupId": "100",
        "userId": "200",
    }


def test_upsert_by_id_replaces_existing_entry():
    items = [{"id": "a", "value": 1}]

    upsert_by_id(items, {"id": "a", "value": 2})
    upsert_by_id(items, {"id": "b", "value": 3})

    assert items == [{"id": "a", "value": 2}, {"id": "b", "value": 3}]
