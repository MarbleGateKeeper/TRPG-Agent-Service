import json
from pathlib import Path

from fastapi.testclient import TestClient

from trpg_service.ai.providers.base import ModelResponse
from trpg_service.config import Settings
from trpg_service.main import create_app
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import add_artifact, get_napcat_job_binding_by_group


class SequentialProvider:
    def __init__(self, responses: list[str]):
        self.responses = responses
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        index = min(len(self.requests) - 1, len(self.responses) - 1)
        return ModelResponse(text=self.responses[index], raw={"index": index})


def make_app(tmp_path: Path):
    return create_app(
        settings=Settings(
            trpg_db_url=f"sqlite:///{tmp_path / 'app-stage.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            model_provider="fake",
        )
    )


def add_scenario_artifact(app) -> str:
    artifact = ArtifactRecord(
        kind="scenario-bundle",
        project_id=None,
        path="memory://scenario-bundle",
        sha256="9" * 64,
        size_bytes=1,
        schema_name=None,
        validation_status="skipped",
        validation_report=None,
        bundle_status="valid",
        bundle_manifest={
            "bundleType": "scenario",
            "schemaVersion": "0.1",
            "scenarioId": "dragon-gate",
            "producedBy": "build",
            "handoffTo": "prepare",
            "primary": {"role": "scenario", "file": "dragon-gate.scn.json"},
        },
        source={"type": "test"},
    )
    with session_scope(app.state.engine) as session:
        return add_artifact(session, artifact).id


def add_prepared_artifact(app) -> str:
    artifact = ArtifactRecord(
        kind="prepared-bundle",
        project_id=None,
        path="memory://prepared-bundle",
        sha256="7" * 64,
        size_bytes=1,
        schema_name=None,
        validation_status="skipped",
        validation_report=None,
        bundle_status="valid",
        bundle_manifest={
            "bundleType": "prepared",
            "schemaVersion": "0.1",
            "sessionId": "dragon-table",
            "producedBy": "prepare",
            "handoffTo": "run",
            "primary": {"role": "session", "file": "dragon-table.session.json"},
        },
        source={"type": "test"},
    )
    with session_scope(app.state.engine) as session:
        return add_artifact(session, artifact).id


def group_message(message_id: int, text: str) -> dict:
    return {
        "post_type": "message",
        "message_type": "group",
        "group_id": 100,
        "user_id": 200,
        "message_id": message_id,
        "raw_message": text,
    }


def test_app_prepare_world_uses_stage_session_service_not_legacy_job(tmp_path):
    app = make_app(tmp_path)
    scenario_id = add_scenario_artifact(app)
    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "select_1",
                            "tool": "select_scenario_bundle",
                            "artifactId": scenario_id,
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            "The lobby door opens. Tell me who you want to be in this world.",
        ]
    )
    app.state.stage_session_service.provider = provider

    client = TestClient(app)
    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            group_message(
                1,
                f"/prepare world Use the dragon world with id {scenario_id}.",
            )
        )
        response = websocket.receive_json()

    with session_scope(app.state.engine) as session:
        legacy_binding = get_napcat_job_binding_by_group(session, "100")

    assert legacy_binding is None
    assert response["action"] == "send_group_msg"
    assert response["params"]["message"] == (
        "The lobby door opens. Tell me who you want to be in this world."
    )
    assert app.state.stage_session_service.workspace["prepareWorkspace"]["sourceScenario"][
        "artifactId"
    ] == scenario_id
    assert provider.requests[0].purpose == "prepare-world"


def test_app_stage_session_service_wires_workspace_and_run_tools(tmp_path):
    app = make_app(tmp_path)
    prepared_id = add_prepared_artifact(app)
    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "summary_1",
                            "tool": "update_workspace_summary",
                            "summary": "The run should start at the storm gate.",
                        },
                        {
                            "id": "prepared_1",
                            "tool": "select_prepared_bundle",
                            "artifactId": prepared_id,
                        },
                    ]
                },
                ensure_ascii=False,
            ),
            "The storm gate opens.",
        ]
    )
    app.state.stage_session_service.provider = provider

    client = TestClient(app)
    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            group_message(
                1,
                f"/enter world Use {prepared_id} and start at the storm gate.",
            )
        )
        response = websocket.receive_json()

    assert response["action"] == "send_group_msg"
    assert response["params"]["message"] == "The storm gate opens."
    assert app.state.stage_session_service.workspace["summaries"][0]["summary"] == (
        "The run should start at the storm gate."
    )
    assert app.state.stage_session_service.workspace["runWorkspace"][
        "sourcePreparedBundle"
    ]["artifactId"] == prepared_id
    assert provider.requests[0].purpose == "run-world"
    assert "start_run_from_prepared_bundle" in app.state.stage_session_service.tool_handlers


def test_app_stage_session_service_wires_material_tools(tmp_path):
    app = make_app(tmp_path)

    tool_names = set(app.state.stage_session_service.tool_handlers)

    assert "inspect_artifact" in tool_names
    assert "register_material_ref" in tool_names
    assert "read_material" in tool_names


def test_app_stage_session_service_wires_build_tools(tmp_path):
    app = make_app(tmp_path)

    tool_names = set(app.state.stage_session_service.tool_handlers)

    assert "save_scenario_draft" in tool_names
    assert "validate_scenario_draft" in tool_names
    assert "seal_scenario_bundle" in tool_names


def test_app_stage_session_service_wires_prepare_draft_tools(tmp_path):
    app = make_app(tmp_path)

    tool_names = set(app.state.stage_session_service.tool_handlers)

    assert "save_session_draft" in tool_names
    assert "validate_session_draft" in tool_names


def test_app_stage_session_service_wires_prepare_bundle_tools(tmp_path):
    app = make_app(tmp_path)

    tool_names = set(app.state.stage_session_service.tool_handlers)

    assert "seal_prepared_bundle" in tool_names


def test_app_stage_session_service_wires_prepare_player_tools(tmp_path):
    app = make_app(tmp_path)

    tool_names = set(app.state.stage_session_service.tool_handlers)

    assert "assign_prepare_seat" in tool_names
    assert "save_player_character_draft" in tool_names


def test_app_stage_session_service_wires_prepare_session_tools(tmp_path):
    app = make_app(tmp_path)

    tool_names = set(app.state.stage_session_service.tool_handlers)

    assert "assemble_session_draft" in tool_names
