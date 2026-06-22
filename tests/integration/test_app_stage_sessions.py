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
            "门已经开了。先说说你们想以什么身份踏进这个龙族世界。",
        ]
    )
    app.state.stage_session_service.provider = provider

    client = TestClient(app)
    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            group_message(
                1,
                f"/prepare world 我们进入刚才那个龙族世界，编号是 {scenario_id}",
            )
        )
        response = websocket.receive_json()

    with session_scope(app.state.engine) as session:
        legacy_binding = get_napcat_job_binding_by_group(session, "100")

    assert legacy_binding is None
    assert response["action"] == "send_group_msg"
    assert response["params"]["message"] == (
        "门已经开了。先说说你们想以什么身份踏进这个龙族世界。"
    )
    assert app.state.stage_session_service.workspace["prepareWorkspace"]["sourceScenario"][
        "artifactId"
    ] == scenario_id
    assert provider.requests[0].purpose == "prepare-world"
