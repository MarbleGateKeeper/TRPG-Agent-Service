from copy import deepcopy

from tests.integration.test_build_workbench_api import (
    owner_cookie_client,
    scenario_workspace,
    wait_for_turn,
)
from trpg_service.build_workbench import documents as documents_module
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import StageSessionRecord
from trpg_service.storage.repositories import list_stage_session_events


def _workspace_with_candidate_set() -> dict:
    workspace = scenario_workspace()
    workspace["draftVersions"][0]["content"]["difficultyCandidates"] = {
        "title": "难度档",
        "prompt": "保留哪些难度档？",
        "selection": {
            "mode": "multiple",
            "minSelections": 1,
            "maxSelections": 2,
            "allowCustom": True,
        },
        "options": [
            {
                "id": "gentle",
                "label": "温和",
                "summary": "失败推动局势",
                "impact": "较少致命后果",
            },
            {
                "id": "standard",
                "label": "标准",
                "summary": "资源与时钟平衡",
                "impact": "保留恢复窗口",
            },
        ],
    }
    return workspace


def test_preview_is_shell_only(tmp_path):
    client = owner_cookie_client(tmp_path, workspace=_workspace_with_candidate_set())

    response = client.get("/build-workbench/api/preview")

    assert response.status_code == 200
    payload = response.json()
    assert "structureTree" not in payload
    assert "contentBlocks" not in payload
    assert "ledgers" not in payload
    assert "attentionItems" not in payload
    assert set(payload) >= {
        "stageSessionId",
        "stage",
        "session",
        "activeProductTypes",
        "attentionCount",
        "reviewCounts",
        "downloads",
        "materials",
        "readiness",
    }
    assert payload["attentionCount"] >= 1
    assert payload["reviewCounts"]["unshown"] > 0


def test_document_catalog_node_search_and_etag(tmp_path):
    client = owner_cookie_client(tmp_path, workspace=scenario_workspace())

    catalog = client.get("/build-workbench/api/documents")

    assert catalog.status_code == 200
    product = catalog.json()["products"][0]
    node_id = product["outline"][0]["id"]
    node = client.get(f"/build-workbench/api/documents/scenario/nodes/{node_id}")
    assert node.status_code == 200
    assert node.headers["etag"] == f'"{node.json()["etag"]}"'
    cached = client.get(
        f"/build-workbench/api/documents/scenario/nodes/{node_id}",
        headers={"If-None-Match": node.headers["etag"]},
    )
    assert cached.status_code == 304
    search = client.get("/build-workbench/api/documents/scenario/search?q=observatory")
    assert search.status_code == 200
    assert search.json()["results"]


def test_catalog_binds_review_units_by_node_id_when_definition_order_differs(
    tmp_path,
    monkeypatch,
):
    adapter_factory = documents_module.adapter_for_product

    def reordered_adapter(product_type):
        adapter = adapter_factory(product_type)
        if product_type == "scenario":
            review_definitions = adapter.review_definitions
            adapter.review_definitions = lambda *args, **kwargs: list(
                reversed(review_definitions(*args, **kwargs))
            )
        return adapter

    monkeypatch.setattr(documents_module, "adapter_for_product", reordered_adapter)
    client = owner_cookie_client(tmp_path, workspace=scenario_workspace())

    product = client.get("/build-workbench/api/documents").json()["products"][0]
    review_units = client.get("/build-workbench/api/review-units").json()[
        "reviewUnits"
    ]
    review_by_id = {unit["id"]: unit for unit in review_units}
    bound_nodes = [node for node in product["outline"] if node.get("reviewUnitId")]

    assert len(bound_nodes) > 1
    assert all(
        node["id"] == review_by_id[node["reviewUnitId"]]["nodeId"]
        for node in bound_nodes
    )


def test_attention_answer_creates_one_root_task_with_normalized_metadata(tmp_path):
    client = owner_cookie_client(tmp_path, workspace=_workspace_with_candidate_set())
    item = client.get("/build-workbench/api/attention").json()["items"][0]

    response = client.post(
        f"/build-workbench/api/attention/{item['id']}/answer",
        json={
            "selectedOptionIds": ["gentle", "gentle"],
            "customText": "  自定档  ",
            "expectedSourceHash": item["sourceHash"],
        },
    )

    assert response.status_code == 202
    with session_scope(client.app.state.engine) as session:
        events = list_stage_session_events(session, "stg_workbench_api")
        accepted_payload = deepcopy(
            next(
                event.payload
                for event in events
                if event.kind == "workbench-task-accepted"
            )
        )
    assert accepted_payload["answeredAttention"] == {
        "attentionId": item["id"],
        "selectedOptionIds": ["gentle"],
        "customText": "自定档",
        "sourceHash": item["sourceHash"],
        "type": "candidate-set",
        "sourceKind": "draft-content",
        "sourceKey": "difficultyCandidates",
        "title": "难度档",
    }
    wait_for_turn(client, response.json()["rootTurnId"])


def test_attention_answer_returns_conflict_when_candidates_changed(tmp_path):
    client = owner_cookie_client(tmp_path, workspace=_workspace_with_candidate_set())
    item = client.get("/build-workbench/api/attention").json()["items"][0]

    response = client.post(
        f"/build-workbench/api/attention/{item['id']}/answer",
        json={
            "selectedOptionIds": ["gentle"],
            "expectedSourceHash": "0" * 64,
        },
    )

    assert response.status_code == 409
    assert response.json()["detail"]["reason"] == "attention_changed"


def test_review_decision_is_atomic_and_returns_exact_node_invalidation(tmp_path):
    client = owner_cookie_client(tmp_path, workspace=scenario_workspace())
    unit = client.get("/build-workbench/api/review-units").json()["reviewUnits"][0]

    response = client.post(
        f"/build-workbench/api/review-units/{unit['id']}/decision",
        json={
            "decision": "accepted",
            "expectedContentHash": unit["currentContentHash"],
            "idempotencyKey": "review-decision-1",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["reviewUnit"]["effectiveStatus"] == "confirmed"
    assert payload["invalidatedNodeIds"]
    with session_scope(client.app.state.engine) as session:
        record = session.get(StageSessionRecord, "stg_workbench_api")
        events = record.workspace["buildWorkbench"]["reviewEvents"]
    assert [event["kind"] for event in events] == ["shown", "accepted"]


def test_review_decision_returns_source_changed_without_writing(tmp_path):
    client = owner_cookie_client(tmp_path, workspace=scenario_workspace())
    unit = client.get("/build-workbench/api/review-units").json()["reviewUnits"][0]

    response = client.post(
        f"/build-workbench/api/review-units/{unit['id']}/decision",
        json={
            "decision": "accepted",
            "expectedContentHash": "0" * 64,
            "idempotencyKey": "review-decision-stale",
        },
    )

    assert response.status_code == 409
    assert response.json()["detail"]["reason"] == "source_changed"
    with session_scope(client.app.state.engine) as session:
        record = session.get(StageSessionRecord, "stg_workbench_api")
        assert record.workspace["buildWorkbench"].get("reviewEvents", []) == []


def test_old_review_shown_and_selected_option_protocols_are_gone(tmp_path):
    client = owner_cookie_client(tmp_path, workspace=scenario_workspace())

    assert (
        client.post("/build-workbench/api/review-blocks/old/shown", json={}).status_code
        == 404
    )
    response = client.post(
        "/build-workbench/api/messages",
        json={
            "text": "pick",
            "selectedOption": {
                "sourceTurnId": "x",
                "optionId": "a",
                "label": "A",
            },
        },
    )
    assert response.status_code == 422


def test_document_read_does_not_mutate_workspace(tmp_path):
    workspace = scenario_workspace()
    before = deepcopy(workspace)
    client = owner_cookie_client(tmp_path, workspace=workspace)

    assert client.get("/build-workbench/api/documents").status_code == 200

    with session_scope(client.app.state.engine) as session:
        record = session.get(StageSessionRecord, "stg_workbench_api")
        assert record.workspace == before
