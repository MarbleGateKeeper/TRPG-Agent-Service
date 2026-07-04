import json

from fastapi.testclient import TestClient
from sqlalchemy import select

from trpg_service.ai.providers.base import ModelResponse
from trpg_service.config import Settings
from trpg_service.main import create_app
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import RunRecord
from trpg_service.storage.repositories import get_outbox_item
from trpg_service.stage_sessions.types import StageInbound, StageSessionResult
from tests.unit.test_run_artifacts import base_run_state, create_run_from_state


def make_settings(tmp_path, **overrides) -> Settings:
    values = {
        "trpg_db_url": f"sqlite:///{tmp_path / 'service.db'}",
        "trpg_artifact_root": tmp_path / "artifacts",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def make_memory_runtime_app(tmp_path, **overrides):
    app = create_app(settings=make_settings(tmp_path, **overrides))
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


def group_message(message_id: int, text: str, *, group_id: int = 100, user_id: int = 200) -> dict:
    return {
        "post_type": "message",
        "message_type": "group",
        "group_id": group_id,
        "user_id": user_id,
        "message_id": message_id,
        "raw_message": text,
    }


def private_message(message_id: int, text: str, *, user_id: int = 200) -> dict:
    return {
        "post_type": "message",
        "message_type": "private",
        "user_id": user_id,
        "message_id": message_id,
        "raw_message": text,
    }


class RecordingProvider:
    def __init__(self, response_text: str = "〔公开〕A beat."):
        self.requests = []
        self.response_text = response_text

    async def complete(self, request):
        self.requests.append(request)
        return ModelResponse(text=self.response_text)


class RecordingStageSessionService:
    def __init__(self, result: StageSessionResult):
        self.inbounds: list[StageInbound] = []
        self.result = result

    async def handle_inbound(self, inbound: StageInbound) -> StageSessionResult:
        self.inbounds.append(inbound)
        return self.result


def receive_stage_entry(websocket) -> dict:
    ack = websocket.receive_json()
    assert ack["action"] == "send_group_msg"
    assert "门已打开" in ack["params"]["message"]

    lead_in = websocket.receive_json()
    assert lead_in["action"] == "send_group_msg"
    assert "开始" in lead_in["params"]["message"]

    return websocket.receive_json()


def receive_run_public_output(websocket) -> dict:
    lead_in = websocket.receive_json()
    assert lead_in["action"] == "send_group_msg"
    assert "开始" in lead_in["params"]["message"]
    return websocket.receive_json()


def test_private_prepare_reply_goes_private_through_production_pipeline(tmp_path):
    app = create_app(settings=make_settings(tmp_path))
    service = RecordingStageSessionService(
        StageSessionResult(public_replies=["角色背景已记录"])
    )
    app.state.stage_session_service = service
    app.state.floor_runtime.stage_session_service = service
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(group_message(100, "/prepare world open a lobby"))
        group_reply = receive_stage_entry(websocket)
        websocket.send_json(private_message(101, "我的角色有个秘密身世"))
        private_reply = websocket.receive_json()

    assert group_reply["action"] == "send_group_msg"
    assert private_reply["action"] == "send_private_msg"
    assert private_reply["params"] == {
        "user_id": 200,
        "message": "角色背景已记录",
    }
    assert service.inbounds[-1].scope == "private"
    outbox_items = client.get("/outbox").json()["items"]
    assert not any(
        item["action"]
        and item["action"]["action"] == "send_group_msg"
        and "秘密身世" in json.dumps(item["action"], ensure_ascii=False)
        for item in outbox_items
    )


def test_unbound_private_message_gets_guidance_reply(tmp_path):
    app = create_app(settings=make_settings(tmp_path))
    service = RecordingStageSessionService(
        StageSessionResult(public_replies=["准备入口已打开"])
    )
    app.state.stage_session_service = service
    app.state.floor_runtime.stage_session_service = service
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(private_message(150, "我可以直接私聊吗？", user_id=201))
        websocket.send_json(group_message(151, "/prepare world open a lobby", user_id=999))
        guidance = websocket.receive_json()
        first_group_ack = websocket.receive_json()
        websocket.send_json(private_message(152, "还在吗？", user_id=201))
        websocket.send_json(group_message(153, "/prepare world keep the lobby open", user_id=999))
        second_group_ack = websocket.receive_json()

    assert guidance["action"] == "send_private_msg"
    assert guidance["params"]["user_id"] == 201
    assert "/prepare world" in guidance["params"]["message"]
    assert "/enter world" in guidance["params"]["message"]
    assert first_group_ack["action"] == "send_group_msg"
    assert "门已打开" in first_group_ack["params"]["message"]
    assert second_group_ack["action"] == "send_group_msg"


def test_x_card_via_websocket_pauses_and_blocks_settlement(tmp_path):
    app = make_memory_runtime_app(tmp_path)
    provider = RecordingProvider("〔公开〕Should not settle.")
    app.state.floor_runtime.provider = provider
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(group_message(200, "/join"))
        websocket.receive_json()
        websocket.send_json(group_message(201, "/x-card"))
        paused = websocket.receive_json()
        websocket.send_json(group_message(202, "/go"))
        blocked = websocket.receive_json()

    assert paused["action"] == "send_group_msg"
    assert "暂停" in paused["params"]["message"]
    assert blocked["action"] == "send_group_msg"
    assert "安全" in blocked["params"]["message"]
    assert provider.requests == []


def test_natural_language_stop_signal_in_batch_pauses_without_settlement(tmp_path):
    app = make_memory_runtime_app(tmp_path)
    provider = RecordingProvider("〔公开〕Should not settle.")
    app.state.floor_runtime.provider = provider
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(group_message(300, "/join"))
        websocket.receive_json()
        websocket.send_json(group_message(301, "我推开门"))
        websocket.send_json(group_message(302, "叫停"))
        paused = websocket.receive_json()

    assert paused["action"] == "send_group_msg"
    assert "暂停" in paused["params"]["message"]
    assert provider.requests == []


def test_control_shaped_model_output_is_neutralized_through_pipeline(tmp_path):
    control_json = json.dumps(
        {
            "toolRequests": [
                {"id": "req_1", "tool": "unknown_tool", "arguments": {}}
            ]
        },
        ensure_ascii=False,
    )
    app = make_memory_runtime_app(tmp_path)
    provider = RecordingProvider(control_json)
    app.state.floor_runtime.provider = provider
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(group_message(400, "/join"))
        websocket.receive_json()
        websocket.send_json(group_message(401, "I inspect the gate."))
        websocket.send_json(group_message(402, "/go"))
        public = receive_run_public_output(websocket)

    assert public["action"] == "send_group_msg"
    assert "GM 正在整理" in public["params"]["message"]
    assert "toolRequests" not in public["params"]["message"]
    assert len(provider.requests) == 2


def test_unacknowledged_delivery_replays_on_websocket_reconnect(tmp_path):
    app = make_memory_runtime_app(tmp_path)
    provider = RecordingProvider("〔公开〕A replayable beat.")
    app.state.floor_runtime.provider = provider
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(group_message(500, "/join"))
        websocket.receive_json()
        websocket.send_json(group_message(501, "I listen."))
        websocket.send_json(group_message(502, "/go"))
        public = receive_run_public_output(websocket)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json({"post_type": "meta_event", "meta_event_type": "lifecycle"})
        replayed = websocket.receive_json()

    assert replayed == public
    with session_scope(app.state.engine) as session:
        outbox_item = get_outbox_item(session, public["echo"])
        assert outbox_item.status == "pending"
        assert outbox_item.attempts == 1
