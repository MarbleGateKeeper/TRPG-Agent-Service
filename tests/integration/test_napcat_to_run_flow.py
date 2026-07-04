import json
from pathlib import Path

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect

from trpg_service.api.napcat import ENTRY_ACK
from trpg_service.config import Settings
from trpg_service.main import create_app
from trpg_service.ai.providers.base import ModelResponse
from trpg_service.floor.pacing import ModelPacingArbiter
from trpg_service.stage_sessions.types import StageInbound, StageSessionResult
from trpg_service.floor.audience import AudienceEnvelope
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.artifact_repository import artifact_abs_path
from trpg_service.storage.models import RunRecord, StageSessionRecord
from trpg_service.storage.repositories import (
    append_stage_session_event,
    get_artifact,
    get_or_create_stage_session,
    list_stage_session_events,
    update_stage_session_workspace,
)
from trpg_service.storage.run_state_store import DatabaseRunStateStore
from trpg_service.smoke.napcat_flow import run_offline_napcat_flow
from tests.unit.test_run_artifacts import base_run_state, create_run_from_state, read_run_package


def make_settings(tmp_path, **overrides) -> Settings:
    values = {
        "trpg_db_url": f"sqlite:///{tmp_path / 'service.db'}",
        "trpg_artifact_root": tmp_path / "artifacts",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def configure_memory_runtime(app, tmp_path):
    with session_scope(app.state.engine) as session:
        run = session.scalars(select(RunRecord).order_by(RunRecord.created_at)).first()
        if run is None:
            run, _artifact = create_run_from_state(session, tmp_path, base_run_state())
        table_id = run.table_id
        run_id = run.id
    app.state.floor_runtime.table_id = table_id
    app.state.floor_runtime.run_id = run_id
    app.state.floor_runtime.context_resolver = None
    app.state.floor_runtime.run_state_store = None
    return app


def make_memory_runtime_app(tmp_path, **overrides):
    app = create_app(settings=make_settings(tmp_path, **overrides))
    return configure_memory_runtime(app, tmp_path)


def _store_run(tmp_path, run_state):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'strict.db'}")
    create_tables(engine)
    with session_scope(engine) as session:
        run, _ = create_run_from_state(session, tmp_path, run_state)
        run_id = run.id
    return engine, run_id


def _read_artifact_package(engine, artifact_id: str) -> dict:
    with session_scope(engine) as session:
        artifact = get_artifact(session, artifact_id)
        assert artifact is not None
        artifact_path = artifact_abs_path(
            artifact,
            Path(engine.url.database).parent / "artifacts",
        )
    return read_run_package(artifact_path)


def run_prompt_user_content(request) -> str:
    if len(request.messages) > 2:
        return request.messages[2]["content"]
    payload = json.loads(request.messages[1]["content"])
    return json.dumps(
        payload["runtimeContext"].get("runStateView", {}).get("messages", []),
        ensure_ascii=False,
        sort_keys=True,
    )


class RecordingProvider:
    def __init__(
        self,
        response_text: str = "〔公开〕The room answers.\n〔私·s1〕You feel watched.",
    ):
        self.requests = []
        self.response_text = response_text

    async def complete(self, request):
        self.requests.append(request)
        return ModelResponse(text=self.response_text)


class FailingProvider:
    async def complete(self, request):
        raise RuntimeError("provider unavailable")


class RecordingStageSessionService:
    def __init__(self, result: StageSessionResult | None = None):
        self.inbounds: list[StageInbound] = []
        self.result = result or StageSessionResult(public_replies=["stage noted"])

    async def handle_inbound(self, inbound: StageInbound) -> StageSessionResult:
        self.inbounds.append(inbound)
        return self.result


def receive_stage_entry_outputs(websocket, *, group_id: int | None = None) -> dict:
    ack = websocket.receive_json()
    assert ack["action"] == "send_group_msg"
    assert ack["params"]["message"] == ENTRY_ACK
    if group_id is not None:
        assert ack["params"]["group_id"] == group_id

    lead_in = websocket.receive_json()
    assert lead_in["action"] == "send_group_msg"
    assert "开始" in lead_in["params"]["message"]

    return websocket.receive_json()


def receive_build_workbench_entry_outputs(
    websocket,
    *,
    group_id: int | None = None,
) -> tuple[dict, dict]:
    group_ack = websocket.receive_json()
    assert group_ack["action"] == "send_group_msg"
    if group_id is not None:
        assert group_ack["params"]["group_id"] == group_id
    assert "bw_" not in group_ack["params"]["message"]
    assert "/build-workbench/" not in group_ack["params"]["message"]

    private_link = websocket.receive_json()
    assert private_link["action"] == "send_private_msg"
    assert "/build-workbench/" in private_link["params"]["message"]
    assert "?token=bw_" in private_link["params"]["message"]
    return group_ack, private_link


def receive_run_turn_outputs(websocket) -> tuple[dict, dict]:
    lead_in = websocket.receive_json()
    assert lead_in["action"] == "send_group_msg"
    assert "开始" in lead_in["params"]["message"]

    public = websocket.receive_json()
    private = websocket.receive_json()
    return public, private


def test_health_endpoint_still_works(tmp_path):
    client = TestClient(create_app(settings=make_settings(tmp_path)))

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_diagnostics_endpoint_reports_runtime_configuration_without_secrets(tmp_path):
    settings = make_settings(
        tmp_path,
        model_provider="openai-compatible",
        openai_base_url="https://api.example.test/v1/",
        openai_api_key="secret-key",
        openai_model="model-a",
        openai_timeout_sec=45,
        web_search_endpoint_url="https://search.example.test/query",
        web_search_api_key="search-secret",
        napcat_access_token="napcat-secret",
    )
    client = TestClient(create_app(settings=settings))

    response = client.get("/diagnostics")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["service"] == "Obsidian Gate"
    assert payload["model"]["provider"] == "openai-compatible"
    assert payload["model"]["baseUrl"] == "https://api.example.test/v1/"
    assert payload["model"]["model"] == "model-a"
    assert payload["model"]["timeoutSec"] == 45.0
    assert payload["model"]["apiKeyConfigured"] is True
    assert payload["model"]["responseCacheEnabled"] is True
    assert payload["model"]["runtime"] == {
        "requests": 0,
        "completed": 0,
        "failed": 0,
        "byPurpose": {},
        "cache": {
            "hits": 0,
            "misses": 0,
            "disabledOrUnavailable": 0,
        },
        "lastRequest": None,
    }
    assert payload["model"]["runOverride"]["enabled"] is False
    assert payload["webSearch"] == {
        "provider": "bridge",
        "enabled": True,
        "apiKeyConfigured": True,
        "openaiApiKeyConfigured": True,
        "usesDedicatedOpenAIConfig": False,
    }
    assert payload["napcat"]["accessTokenConfigured"] is True
    assert payload["napcat"]["connected"] is False
    assert payload["napcat"]["broker"] == {"pending": 0}
    assert payload["napcat"]["scheduler"] == {"busyConversations": 0}
    assert payload["napcat"]["queue"] == {}
    assert payload["napcat"]["jobs"] == {}
    assert payload["napcat"]["outbox"] == {}
    assert payload["storage"] == {
        "status": "ok",
        "dbConfigured": True,
        "dbBackend": "sqlite",
        "artifactRootConfigured": True,
        "artifactRootName": "artifacts",
        "artifactRootExists": False,
        "message": "Storage paths are configured.",
    }
    assert "secret-key" not in response.text
    assert "search-secret" not in response.text
    assert "napcat-secret" not in response.text
    assert str(tmp_path) not in response.text


def test_diagnostics_endpoint_includes_redacted_operations_section(tmp_path):
    client = TestClient(create_app(settings=make_settings(tmp_path)))

    response = client.get("/diagnostics")

    assert response.status_code == 200
    payload = response.json()
    assert set(payload["operations"]) >= {"build", "prepare", "run", "sessions"}
    assert str(tmp_path) not in response.text


def test_diagnostics_endpoint_reports_model_runtime_after_service_model_call(tmp_path):
    settings = make_settings(
        tmp_path,
        model_provider="fake",
        fake_build_response="Diagnostic build-world response.",
    )
    app = create_app(settings=settings)
    client = TestClient(app)

    request = {
        "post_type": "message",
        "message_type": "group",
        "group_id": 10001,
        "user_id": 90001,
        "message_id": 1,
        "raw_message": "/create world 创作一个雨夜列车上的悬疑短团",
    }
    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(request)
        receive_build_workbench_entry_outputs(websocket, group_id=10001)

    response = client.get("/diagnostics")

    assert response.status_code == 200
    runtime = response.json()["model"]["runtime"]
    assert runtime["requests"] == 0
    assert runtime["completed"] == 0
    assert runtime["failed"] == 0
    assert runtime["byPurpose"] == {}
    assert runtime["cache"]["misses"] == 0
    assert runtime["cache"]["hits"] == 0
    assert runtime["lastRequest"] is None
    assert "雨夜列车" not in response.text


def test_napcat_build_world_entry_persists_full_original_command(tmp_path):
    app = create_app(settings=make_settings(tmp_path))
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 10001,
                "user_id": 90001,
                "message_id": 2,
                "raw_message": "/build world dragon courts",
            }
        )
        receive_build_workbench_entry_outputs(websocket, group_id=10001)

    with session_scope(app.state.engine) as session:
        record = session.scalar(
            select(StageSessionRecord).where(
                StageSessionRecord.stage == "build-world",
                StageSessionRecord.group_id == "10001",
                StageSessionRecord.user_id == "90001",
                StageSessionRecord.status == "active",
            )
        )
        assert record is not None
        assert (
            record.workspace["buildWorkbench"]["session"]["createdFromCommand"]
            == "/build world dragon courts"
        )


def test_diagnostics_endpoint_reports_run_model_override_without_secrets(tmp_path):
    settings = make_settings(
        tmp_path,
        model_provider="openai-compatible",
        openai_base_url="https://api.example.test/v1",
        openai_api_key="default-secret",
        openai_model="default-model",
        run_openai_base_url="https://run.example.test/v1",
        run_openai_api_key="run-secret",
        run_openai_model="deepseek-roleplay",
    )
    client = TestClient(create_app(settings=settings))

    response = client.get("/diagnostics")

    assert response.status_code == 200
    payload = response.json()
    assert payload["model"]["runOverride"] == {
        "enabled": True,
        "baseUrl": "https://run.example.test/v1",
        "model": "deepseek-roleplay",
        "apiKeyConfigured": True,
    }
    assert "phaseOverrides" not in payload["model"]
    assert "default-secret" not in response.text
    assert "run-secret" not in response.text


def test_diagnostics_endpoint_reports_openai_responses_web_search(tmp_path):
    settings = make_settings(
        tmp_path,
        model_provider="openai-compatible",
        openai_api_key="default-secret",
        openai_model="default-model",
        web_search_provider="openai-responses",
    )
    client = TestClient(create_app(settings=settings))

    response = client.get("/diagnostics")

    assert response.status_code == 200
    assert response.json()["webSearch"] == {
        "provider": "openai-responses",
        "enabled": True,
        "apiKeyConfigured": False,
        "openaiApiKeyConfigured": True,
        "usesDedicatedOpenAIConfig": False,
    }
    assert "default-secret" not in response.text


def test_diagnostics_endpoint_reports_dedicated_openai_responses_search(tmp_path):
    settings = make_settings(
        tmp_path,
        model_provider="openai-compatible",
        openai_api_key="default-secret",
        openai_model="default-model",
        web_search_provider="openai-responses",
        web_search_openai_api_key="search-secret",
        web_search_openai_model="gpt-search",
    )
    client = TestClient(create_app(settings=settings))

    response = client.get("/diagnostics")

    assert response.status_code == 200
    assert response.json()["webSearch"] == {
        "provider": "openai-responses",
        "enabled": True,
        "apiKeyConfigured": False,
        "openaiApiKeyConfigured": True,
        "usesDedicatedOpenAIConfig": True,
    }
    assert "default-secret" not in response.text
    assert "search-secret" not in response.text


def test_diagnostics_endpoint_reports_stage_sessions_without_raw_content(tmp_path):
    app = create_app(settings=make_settings(tmp_path))
    client = TestClient(app)
    with session_scope(app.state.engine) as session:
        stage_session = get_or_create_stage_session(
            session,
            stage="build-world",
            scope="group",
            group_id="100",
            user_id=None,
        )
        update_stage_session_workspace(
            session,
            stage_session,
            {
                "summaries": [{"summary": "NeverLeak summary text"}],
                "materialIndex": [{"title": "NeverLeak material title"}],
                "draftVersions": [
                    {
                        "draftType": "scenario",
                        "content": {"body": "NeverLeak draft body"},
                    }
                ],
                "buildWorkspace": {
                    "sealedScenarioBundle": {"artifactId": "art_NeverLeak_bundle"}
                },
            },
        )
        append_stage_session_event(
            session,
            stage_session.id,
            "inbound",
            {"text": "NeverLeak inbound text", "raw": {"message": "NeverLeak raw"}},
        )
        append_stage_session_event(
            session,
            stage_session.id,
            "model-response",
            {"text": "NeverLeak model text"},
        )
        append_stage_session_event(
            session,
            stage_session.id,
            "tool-result",
            {"tool": "save_draft_version", "payload": {"ok": True}},
        )
        stage_session_id = stage_session.id

    response = client.get("/diagnostics")

    assert response.status_code == 200
    payload = response.json()
    assert payload["stageSessions"] == {
        "total": 1,
        "truncated": False,
        "active": 1,
        "byStage": {"build-world": 1},
        "buildWorkbench": {
            "active": 1,
            "sealed": 0,
            "expired": 0,
            "archived": 0,
        },
        "events": {
            "total": 3,
            "byKind": {
                "inbound": 1,
                "model-response": 1,
                "tool-result": 1,
            },
        },
        "routes": {
            "groupActive": 0,
            "privateActive": 0,
            "byStage": {},
        },
        "workspace": {
            "withSummaries": 1,
            "withDraftVersions": 1,
            "withMaterials": 1,
            "withNotes": 0,
            "withSealedArtifacts": 1,
            "withRuntimeContext": 0,
            "summaryPressure": {
                "withRecommendedSummary": 0,
                "withRequiredSummary": 0,
                "maxUnsummarizedInboundEvents": 1,
            },
        },
        "sessions": [
            {
                "id": stage_session_id,
                "stage": "build-world",
                "scope": "group",
                "status": "active",
                "eventCount": 3,
                "workspace": {
                    "hasSummaries": True,
                    "draftVersionCount": 1,
                    "materialCount": 1,
                    "noteCount": 0,
                    "hasSealedArtifacts": True,
                    "hasRuntimeContext": False,
                    "stageWorkspaces": ["buildWorkspace"],
                    "summaryPressure": {
                        "totalInboundEvents": 1,
                        "unsummarizedInboundEvents": 1,
                        "summaryRecommended": False,
                        "summaryRequired": False,
                    },
                },
            }
        ],
    }
    assert "NeverLeak summary text" not in response.text
    assert "NeverLeak material title" not in response.text
    assert "NeverLeak draft body" not in response.text
    assert "NeverLeak inbound text" not in response.text
    assert "NeverLeak raw" not in response.text
    assert "NeverLeak model text" not in response.text
    assert "NeverLeak" not in response.text


def test_diagnostics_endpoint_reports_stage_route_counts_without_qq_ids(tmp_path):
    app = create_app(settings=make_settings(tmp_path, model_provider="fake"))
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 991001,
                "user_id": 992001,
                "message_id": 991,
                "raw_message": "/prepare world keep route diagnostics private",
            }
        )
        receive_stage_entry_outputs(websocket, group_id=991001)

    response = client.get("/diagnostics")

    assert response.status_code == 200
    assert response.json()["stageSessions"]["routes"] == {
        "groupActive": 1,
        "privateActive": 1,
        "byStage": {"prepare-world": 2},
    }
    assert "991001" not in response.text
    assert "992001" not in response.text
    assert "keep route diagnostics private" not in response.text


def test_diagnostics_reports_napcat_runtime_without_raw_message_text(tmp_path):
    app = create_app(
        settings=make_settings(
            tmp_path,
            model_provider="fake",
            fake_build_response="diagnostic response",
        )
    )
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 7001,
                "raw_message": "/create world NeverLeak diagnostic world",
            }
        )
        receive_build_workbench_entry_outputs(websocket, group_id=100)

    payload = client.get("/diagnostics").json()

    assert "queue" in payload["napcat"]
    assert "jobs" in payload["napcat"]
    assert "broker" in payload["napcat"]
    assert "outbox" in payload["napcat"]
    assert "scheduler" in payload["napcat"]
    assert "NeverLeak" not in str(payload)


def test_app_wires_model_pacing_only_when_explicitly_enabled(tmp_path):
    enabled_root = tmp_path / "enabled"
    enabled_root.mkdir()
    default_app = create_app(settings=make_settings(tmp_path))
    enabled_app = create_app(
        settings=make_settings(
            enabled_root,
            qq_pacing_model_enabled=True,
            qq_pacing_model_min_confidence=0.77,
        )
    )

    assert default_app.state.conversation_worker.arbiter.model_arbiter is None
    model_arbiter = enabled_app.state.conversation_worker.arbiter.model_arbiter
    assert isinstance(model_arbiter, ModelPacingArbiter)
    assert model_arbiter.min_confidence == 0.77


def test_strict_state_holds_narration_on_reject(tmp_path, monkeypatch):
    monkeypatch.setenv("RUN_STRICT_STATE", "1")
    engine, run_id = _store_run(tmp_path, base_run_state())
    store = DatabaseRunStateStore(engine, tmp_path / "artifacts")

    result = store.persist_turn(
        run_id,
        [],
        [AudienceEnvelope(kind="public", text="The door stays closed.")],
        {"edits": [{"op": "set", "path": "meta.schemaVersion", "value": "999"}]},
    )

    assert result is not None
    assert result.held is True


def test_default_mode_does_not_hold_narration_on_reject(tmp_path, monkeypatch):
    monkeypatch.delenv("RUN_STRICT_STATE", raising=False)
    engine, run_id = _store_run(tmp_path, base_run_state())
    store = DatabaseRunStateStore(engine, tmp_path / "artifacts")

    result = store.persist_turn(
        run_id,
        [],
        [AudienceEnvelope(kind="public", text="The door stays closed.")],
        {"edits": [{"op": "set", "path": "meta.schemaVersion", "value": "999"}]},
    )

    assert result is not None
    assert result.held is False
    assert result.artifact_id is not None


def test_napcat_websocket_accepts_lifecycle_event(tmp_path):
    client = TestClient(create_app(settings=make_settings(tmp_path)))

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json({"post_type": "meta_event", "meta_event_type": "lifecycle"})


def test_napcat_websocket_does_not_emit_internal_ack_for_lifecycle_event(tmp_path):
    client = TestClient(
        create_app(
            settings=make_settings(
                tmp_path,
                model_provider="fake",
                fake_build_response="The gate opens.",
            )
        )
    )

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json({"post_type": "meta_event", "meta_event_type": "lifecycle"})
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 262,
                "raw_message": "/create world build a small smoke-test world",
            }
        )
        group_ack, private_link = receive_build_workbench_entry_outputs(
            websocket,
            group_id=100,
        )

    assert group_ack["params"]["group_id"] == 100
    assert private_link["params"]["user_id"] == 200


def test_napcat_websocket_rejects_missing_configured_access_token(tmp_path):
    client = TestClient(
        create_app(settings=make_settings(tmp_path, napcat_access_token="secret"))
    )

    try:
        with client.websocket_connect("/ws/napcat?access_token=test-token"):
            raise AssertionError("websocket connection unexpectedly accepted")
    except WebSocketDisconnect as exc:
        assert exc.code == 1008


def test_napcat_websocket_accepts_query_access_token(tmp_path):
    client = TestClient(
        create_app(settings=make_settings(tmp_path, napcat_access_token="secret"))
    )

    with client.websocket_connect("/ws/napcat?access_token=secret") as websocket:
        websocket.send_json({"post_type": "meta_event", "meta_event_type": "lifecycle"})


def test_napcat_websocket_accepts_bearer_access_token(tmp_path):
    client = TestClient(
        create_app(settings=make_settings(tmp_path, napcat_access_token="secret"))
    )

    with client.websocket_connect(
        "/ws/napcat",
        headers={"Authorization": "Bearer secret"},
    ) as websocket:
        websocket.send_json({"post_type": "meta_event", "meta_event_type": "lifecycle"})


def test_napcat_removed_trpg_build_start_command_is_ignored(tmp_path):
    client = TestClient(create_app(settings=make_settings(tmp_path)))

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 260,
                "raw_message": "/trpg build",
            }
        )

    diagnostics = client.get("/diagnostics").json()

    assert diagnostics["model"]["runtime"]["requests"] == 0


@pytest.mark.parametrize(
    "command",
    [
        "/trpg build draft something",
        "/trpg build revise art_1",
        "/trpg character I am a dragon",
        "/trpg safety line eyes",
        "/createworld missing space",
        "/prepareworld missing space",
        "/enterworld missing space",
    ],
)
def test_napcat_removed_or_malformed_entry_commands_are_ignored_without_model_call(
    tmp_path,
    command,
):
    client = TestClient(
        create_app(
            settings=make_settings(
                tmp_path,
                model_provider="fake",
                fake_build_response="Valid entry reached.",
            )
        )
    )

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 270,
                "raw_message": command,
            }
        )
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 271,
                "raw_message": "/create world valid follow-up entry",
            }
        )
        group_ack, private_link = receive_build_workbench_entry_outputs(
            websocket,
            group_id=100,
        )

    diagnostics = client.get("/diagnostics").json()

    assert group_ack["params"]["group_id"] == 100
    assert private_link["params"]["user_id"] == 200
    assert diagnostics["model"]["runtime"]["requests"] == 0


def test_napcat_group_cancel_text_is_queued_without_clearing_stage_route(tmp_path):
    app = create_app(settings=make_settings(tmp_path))
    service = RecordingStageSessionService(
        StageSessionResult(private_replies=[("200", "Tell me privately.")])
    )
    app.state.stage_session_service = service
    app.state.floor_runtime.stage_session_service = service
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 280,
                "raw_message": "/prepare world collect private lines",
            }
        )
        private_prompt = receive_stage_entry_outputs(websocket, group_id=100)
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 281,
                "raw_message": "cancel",
            }
        )
        inbound_count_after_cancel = len(service.inbounds)
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "private",
                "user_id": 200,
                "message_id": 282,
                "raw_message": "My follow-up should not reach prepare.",
            }
        )
        follow_up = websocket.receive_json()

    diagnostics = client.get("/diagnostics").json()
    route_store = app.state.floor_runtime.stage_route_store

    assert private_prompt["action"] == "send_private_msg"
    assert private_prompt["params"] == {
        "user_id": 200,
        "message": "Tell me privately.",
    }
    assert follow_up["action"] == "send_private_msg"
    assert follow_up["params"] == {
        "user_id": 200,
        "message": "Tell me privately.",
    }
    assert route_store.active_group_stage("100") == "prepare-world"
    assert route_store.private_stage_context("200") == ("100", "prepare-world")
    pending = app.state.inbound_queue.pending_for_conversation("napcat:group:100")
    assert [record.message_id for record in pending] == ["281"]
    assert [record.text for record in pending] == ["cancel"]
    assert len(service.inbounds) == inbound_count_after_cancel + 1
    assert service.inbounds[-1].scope == "private"
    assert diagnostics["model"]["runtime"]["requests"] == 0


def test_napcat_websocket_ignores_self_messages(tmp_path):
    client = TestClient(create_app(settings=make_settings(tmp_path)))

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "self_id": 200,
                "group_id": 100,
                "user_id": 200,
                "message_id": 2601,
                "raw_message": "/create world this should not start a build",
            }
        )

    diagnostics = client.get("/diagnostics").json()

    assert diagnostics["model"]["runtime"]["requests"] == 0


def obsolete_napcat_create_world_without_tail_routes_to_stage_ai(tmp_path):
    app = create_app(
            settings=make_settings(
                tmp_path,
                model_provider="fake",
                fake_build_response="你想创造怎样的世界？",
            )
        )
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 261,
                "raw_message": "/create world",
            }
        )
        ack = websocket.receive_json()
        lead_in = websocket.receive_json()
        response = websocket.receive_json()

    assert ack["params"]["message"] == "门已打开，我已接住这段内容。"
    assert "开始" in lead_in["params"]["message"]
    assert response["action"] == "send_group_msg"
    assert response["params"]["message"] == "你想创造怎样的世界？"
    with session_scope(app.state.engine) as session:
        stage_session = get_or_create_stage_session(
            session,
            stage="build-world",
            scope="group",
            group_id="100",
            user_id=None,
        )
        events = [
            {"kind": event.kind, "payload": dict(event.payload)}
            for event in list_stage_session_events(session, stage_session.id)
        ]
    assert events[0]["payload"]["text"] == ""


def obsolete_napcat_create_world_tail_routes_only_tail_to_stage_ai(tmp_path):
    app = create_app(
        settings=make_settings(
            tmp_path,
            model_provider="fake",
            fake_build_response="我会按这个方向开始。",
        )
    )
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 262,
                "raw_message": "/create world neon city mystery",
            }
        )
        websocket.receive_json()
        websocket.receive_json()
        websocket.receive_json()

    with session_scope(app.state.engine) as session:
        stage_session = get_or_create_stage_session(
            session,
            stage="build-world",
            scope="group",
            group_id="100",
            user_id=None,
        )
        events = [
            {"kind": event.kind, "payload": dict(event.payload)}
            for event in list_stage_session_events(session, stage_session.id)
        ]
    assert events[0]["payload"]["text"] == "neon city mystery"


def obsolete_napcat_create_world_empty_command_sends_ack_before_stage_output(tmp_path):
    app = create_app(
        settings=make_settings(
            tmp_path,
            model_provider="fake",
            fake_build_response="我会先问你想让这个世界长成什么样。",
        )
    )
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 5001,
                "raw_message": "/create world",
            }
        )
        ack = websocket.receive_json()
        assert ack == {
            "action": "send_group_msg",
            "params": {"group_id": 100, "message": "门已打开，我已接住这段内容。"},
        }
        lead_in = websocket.receive_json()
        final = websocket.receive_json()

    assert lead_in["action"] == "send_group_msg"
    assert "开始" in lead_in["params"]["message"]
    assert final["params"]["message"] == "我会先问你想让这个世界长成什么样。"
    assert app.state.model_metrics.snapshot()["requests"] == 1


def test_napcat_removed_or_malformed_command_is_ignored_without_ack(tmp_path):
    app = create_app(settings=make_settings(tmp_path, model_provider="fake"))
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 5002,
                "raw_message": "/trpg build draft something",
            }
        )

    diagnostics = client.get("/diagnostics").json()
    assert diagnostics["model"]["runtime"]["requests"] == 0


def test_napcat_echo_response_routes_to_broker_and_outbox(tmp_path):
    app = create_app(settings=make_settings(tmp_path))
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json({"status": "ok", "retcode": 0, "data": {}, "echo": "unknown"})

    assert app.state.napcat_broker.pending_count == 0


def test_napcat_websocket_join_returns_group_action(tmp_path):
    app = make_memory_runtime_app(tmp_path)
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 300,
                "raw_message": "/join",
            }
        )
        response = websocket.receive_json()

    assert response["action"] == "send_group_msg"
    assert response["params"]["group_id"] == 100
    assert "s1" in response["params"]["message"]


def test_napcat_websocket_go_returns_public_and_private_actions(tmp_path):
    app = make_memory_runtime_app(tmp_path)
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 300,
                "raw_message": "/join",
            }
        )
        joined = websocket.receive_json()
        websocket.send_json({"status": "ok", "echo": joined["echo"]})
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 301,
                "raw_message": "I listen.",
            }
        )
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 302,
                "raw_message": "/go",
            }
        )
        public, private = receive_run_turn_outputs(websocket)

    assert public["action"] == "send_group_msg"
    assert public["params"]["group_id"] == 100
    assert private["action"] == "send_private_msg"
    assert private["params"]["user_id"] == 200


def test_napcat_smoke_prepared_session_persists_bounded_prompt_diagnostics(tmp_path):
    root = tmp_path / "smoke"

    report = run_offline_napcat_flow(root)

    engine = create_sqlite_engine(f"sqlite:///{root / 'smoke.db'}")
    package = _read_artifact_package(engine, report["run"]["currentRunArtifactId"])
    diagnostics = package["runtime_context_diagnostics"]
    totals = diagnostics["prompt_token_totals"]
    primary = next(total for total in totals if total["call"] == "primary")
    assert primary["estimated"] <= diagnostics["budget"]["max_prompt_tokens"]
    assert diagnostics["repair_pass_count"] == 0
    assert report["run"]["groupActions"] == 2
    assert report["run"]["privateActions"] == 4
    assert report["run"]["privateRoutes"] == [
        {"userId": 200, "message": "Only Lin feels the key warm."},
        {"userId": 201, "message": "Only Mara hears the second bell."},
        {"userId": 200, "message": "Both keys turn in the hidden lock."},
        {"userId": 201, "message": "Both keys turn in the hidden lock."},
    ]
    assert report["checks"]["runPromptBudgeted"] is True
    assert report["ok"] is True


def test_napcat_websocket_receipt_marks_outbox_sent(tmp_path):
    app = make_memory_runtime_app(tmp_path)
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 350,
                "raw_message": "/join",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 351,
                "raw_message": "I listen.",
            }
        )
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 352,
                "raw_message": "/go",
            }
        )
        websocket.receive_json()
        public = websocket.receive_json()
        websocket.receive_json()
        websocket.send_json({"status": "ok", "echo": public["echo"]})
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 353,
                "raw_message": "/status",
            }
        )
        status = websocket.receive_json()

    assert status["action"] == "send_group_msg"
    assert app.state.floor_runtime.outbox.items[public["echo"]].status == "sent"


def test_napcat_websocket_receipt_accepts_onebot_retcode_success(tmp_path):
    app = make_memory_runtime_app(tmp_path)
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 353,
                "raw_message": "/join",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 354,
                "raw_message": "I listen.",
            }
        )
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 355,
                "raw_message": "/go",
            }
        )
        websocket.receive_json()
        public = websocket.receive_json()
        websocket.receive_json()
        websocket.send_json({"retcode": 0, "echo": public["echo"]})

    persisted_public = client.get(f"/outbox/{public['echo']}").json()
    assert persisted_public["status"] == "sent"
    assert persisted_public["response"] == {"retcode": 0, "echo": public["echo"]}


def test_napcat_websocket_persists_outbox_actions_and_receipts(tmp_path):
    settings = make_settings(tmp_path)
    app = configure_memory_runtime(create_app(settings=settings), tmp_path)
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 360,
                "raw_message": "/join",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 361,
                "raw_message": "I listen.",
            }
        )
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 362,
                "raw_message": "/go",
            }
        )
        public, private = receive_run_turn_outputs(websocket)

        outbox_items = client.get("/outbox").json()["items"]

        websocket.send_json({"status": "ok", "echo": public["echo"]})

    assert {item["id"] for item in outbox_items} == {public["echo"], private["echo"]}
    assert {item["status"] for item in outbox_items} == {"pending"}
    actions_by_id = {item["id"]: item["action"] for item in outbox_items}
    assert actions_by_id[public["echo"]]["action"] == "send_group_msg"
    assert actions_by_id[public["echo"]]["echo"] == public["echo"]
    assert actions_by_id[private["echo"]]["action"] == "send_private_msg"
    assert actions_by_id[private["echo"]]["echo"] == private["echo"]

    persisted_public = client.get(f"/outbox/{public['echo']}").json()
    assert persisted_public["status"] == "sent"
    assert persisted_public["response"] == {"status": "ok", "echo": public["echo"]}


def test_napcat_websocket_replays_only_pending_outbox_after_restart(tmp_path):
    db_url = f"sqlite:///{tmp_path / 'service.db'}"
    settings = make_settings(tmp_path, trpg_db_url=db_url)
    app = configure_memory_runtime(create_app(settings=settings), tmp_path)
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 370,
                "raw_message": "/join",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 371,
                "raw_message": "I listen.",
            }
        )
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 372,
                "raw_message": "/go",
            }
        )
        public, private = receive_run_turn_outputs(websocket)
        websocket.send_json({"status": "ok", "echo": public["echo"]})

    restarted_app = configure_memory_runtime(
        create_app(settings=make_settings(tmp_path, trpg_db_url=db_url)),
        tmp_path,
    )
    restarted_client = TestClient(restarted_app)

    with restarted_client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json({"post_type": "meta_event", "meta_event_type": "lifecycle"})
        replayed = websocket.receive_json()

    assert replayed == private
    assert replayed["echo"] == private["echo"]
    assert replayed["action"] == "send_private_msg"
    outbox_items = restarted_client.get("/outbox").json()["items"]
    statuses = {item["id"]: item["status"] for item in outbox_items}
    assert statuses[public["echo"]] == "sent"
    assert statuses[private["echo"]] == "pending"


def test_napcat_websocket_deduplicates_replayed_inbound_message_ids(tmp_path):
    app = make_memory_runtime_app(tmp_path)
    app.state.floor_runtime.provider = RecordingProvider()
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 380,
                "raw_message": "/join",
            }
        )
        websocket.receive_json()
        inbound = {
            "post_type": "message",
            "message_type": "group",
            "group_id": 100,
            "user_id": 200,
            "message_id": 381,
            "raw_message": "I listen.",
        }
        websocket.send_json(inbound)
        websocket.send_json(inbound)
        settle = {
            "post_type": "message",
            "message_type": "group",
            "group_id": 100,
            "user_id": 200,
            "message_id": 382,
            "raw_message": "/go",
        }
        websocket.send_json(settle)
        public, private = receive_run_turn_outputs(websocket)
        websocket.send_json(settle)

    outbox_items = client.get("/outbox").json()["items"]
    prompt = run_prompt_user_content(app.state.floor_runtime.provider.requests[0])
    assert prompt.count("I listen.") == 1
    assert {item["id"] for item in outbox_items} == {public["echo"], private["echo"]}


def test_napcat_websocket_segment_only_message_reaches_run_prompt(tmp_path):
    app = make_memory_runtime_app(tmp_path)
    app.state.floor_runtime.provider = RecordingProvider(response_text="Noted.")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 383,
                "raw_message": "/join",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 384,
                "message": [
                    {"type": "text", "data": {"text": "I inspect "}},
                    {"type": "at", "data": {"qq": "300"}},
                    {"type": "text", "data": {"text": " and share this clue"}},
                    {"type": "image", "data": {"file": "clue.png"}},
                ],
            }
        )
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 385,
                "raw_message": "/go",
            }
        )
        websocket.receive_json()
        public = websocket.receive_json()

    prompt = run_prompt_user_content(app.state.floor_runtime.provider.requests[0])
    assert public["params"]["message"] == "Noted."
    assert "I inspect [at:300] and share this clue [image:clue.png]" in prompt


def test_napcat_websocket_blank_segment_message_is_not_batched(tmp_path):
    app = make_memory_runtime_app(tmp_path)
    app.state.floor_runtime.provider = RecordingProvider(response_text="Noted.")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 386,
                "raw_message": "/join",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 387,
                "message": [{"type": "text", "data": {"text": "   "}}],
            }
        )
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 388,
                "raw_message": "/go",
            }
        )
        websocket.receive_json()
        public = websocket.receive_json()

    prompt = run_prompt_user_content(app.state.floor_runtime.provider.requests[0])
    assert public["params"]["message"] == "Noted."
    assert "387" not in app.state.floor_runtime.messages
    assert "'text': ''" not in prompt


def test_napcat_websocket_deduplicates_replayed_inbound_message_ids_after_restart(tmp_path):
    db_url = f"sqlite:///{tmp_path / 'service.db'}"
    app = configure_memory_runtime(
        create_app(settings=make_settings(tmp_path, trpg_db_url=db_url)),
        tmp_path,
    )
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 390,
                "raw_message": "/join",
            }
        )
        joined = websocket.receive_json()
        websocket.send_json({"status": "ok", "echo": joined["echo"]})
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 391,
                "raw_message": "I listen.",
            }
        )

    restarted_app = configure_memory_runtime(
        create_app(settings=make_settings(tmp_path, trpg_db_url=db_url)),
        tmp_path,
    )
    restarted_app.state.floor_runtime.provider = RecordingProvider()
    restarted_client = TestClient(restarted_app)

    with restarted_client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 391,
                "raw_message": "I listen.",
            }
        )
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 392,
                "raw_message": "/go",
            }
        )
        websocket.receive_json()
        public = websocket.receive_json()

    prompt = run_prompt_user_content(restarted_app.state.floor_runtime.provider.requests[0])
    outbox_items = restarted_client.get("/outbox").json()["items"]
    action_names = {
        item["action"]["action"]
        for item in outbox_items
        if item["action"] is not None
    }
    assert prompt.count("I listen.") == 1
    assert public["action"] == "send_group_msg"
    assert "send_private_msg" in action_names


def test_napcat_websocket_uses_configured_fake_provider_response(tmp_path):
    settings = make_settings(
        tmp_path,
        fake_run_response="〔公开〕Configured public.\n〔私·s1〕Configured private.",
    )
    app = configure_memory_runtime(create_app(settings=settings), tmp_path)
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 400,
                "raw_message": "/join",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 401,
                "raw_message": "I listen.",
            }
        )
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 402,
                "raw_message": "/go",
            }
        )
        public, private = receive_run_turn_outputs(websocket)

    assert public["params"]["message"] == "Configured public."
    assert private["params"]["message"] == "Configured private."


def test_napcat_websocket_provider_failure_returns_group_error_without_losing_batch(tmp_path):
    app = make_memory_runtime_app(tmp_path)
    app.state.floor_runtime.provider = FailingProvider()
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 410,
                "raw_message": "/join",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 411,
                "raw_message": "I listen.",
            }
        )
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 412,
                "raw_message": "/go",
            }
        )
        websocket.receive_json()
        error = websocket.receive_json()

    assert error["action"] == "send_group_msg"
    assert error["params"]["group_id"] == 100
    assert "模型调用失败" in error["params"]["message"]
    assert "/go" in error["params"]["message"]
    assert "provider unavailable" not in error["params"]["message"]
    assert "RuntimeError" not in error["params"]["message"]
    run_id = app.state.floor_runtime.run_id
    assert app.state.floor_runtime.batcher.open_batches[run_id].message_ids == ["411"]
    assert client.get("/outbox").json()["items"] == []
