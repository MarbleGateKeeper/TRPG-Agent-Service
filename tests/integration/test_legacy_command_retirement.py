from datetime import UTC, datetime

from fastapi.testclient import TestClient
from sqlalchemy import func, inspect, select

from trpg_service.config import Settings
from trpg_service.main import create_app
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import (
    ArtifactRecord,
    StageRouteBindingRecord,
    StageSessionRecord,
)

NOW = datetime(2035, 7, 2, tzinfo=UTC)
RETIRED_COMMANDS = (
    "/create world legacy",
    "/build world legacy",
    "/start world legacy",
    "/prepare world legacy",
    "/enter world legacy",
)


class FailIfQueued:
    def enqueue_event(self, **_kwargs):
        raise AssertionError("retired command reached the inbound queue")


def _message(message_id: int, *, scope: str, text: str) -> dict:
    event = {
        "post_type": "message",
        "message_type": scope,
        "user_id": 200,
        "message_id": message_id,
        "raw_message": text,
    }
    if scope == "group":
        event["group_id"] = 100
    return event


def test_retired_commands_are_dropped_before_runtime_and_queue(tmp_path):
    app = create_app(
        Settings(
            _env_file=None,
            model_provider="fake",
            model_response_cache_enabled=False,
            trpg_db_url=f"sqlite:///{tmp_path / 'retired-commands.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            trpg_skill_source=tmp_path / "skill",
            napcat_access_token="test-token",
            public_base_url="http://localhost:8000/",
        )
    )
    app.state.platform_clock = lambda: NOW
    app.state.group_whitelist_store.add("100")
    app.state.account_service.provision("200", now=NOW)
    app.state.inbound_queue = FailIfQueued()
    handled_texts = []
    original_handle_event = app.state.floor_runtime.handle_event

    async def record_runtime_call(event):
        handled_texts.append(event.text)
        return await original_handle_event(event)

    app.state.floor_runtime.handle_event = record_runtime_call
    client = TestClient(app)
    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        message_id = 1
        for scope in ("group", "private"):
            for command in RETIRED_COMMANDS:
                websocket.send_json(_message(message_id, scope=scope, text=command))
                message_id += 1
        websocket.send_json(_message(message_id, scope="private", text="/登录"))
        delimiter = websocket.receive_json()

    assert delimiter["action"] == "send_private_msg"
    assert delimiter["params"]["user_id"] == 200
    assert handled_texts == ["/登录"]
    with session_scope(app.state.engine) as session:
        for model in (
            StageSessionRecord,
            StageRouteBindingRecord,
            ArtifactRecord,
        ):
            assert session.scalar(select(func.count()).select_from(model)) == 0
    assert "artifact_deliveries" not in inspect(app.state.engine).get_table_names()
