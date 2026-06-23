import json
from pathlib import Path
from zipfile import ZipFile

from fastapi.testclient import TestClient
import pytest

from trpg_service.adapters.napcat.onebot_events import normalize_event
from trpg_service.ai.providers.base import ModelResponse
from trpg_service.config import Settings
from trpg_service.main import create_app
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import add_artifact


def make_client(tmp_path: Path) -> TestClient:
    app = create_app(settings=Settings(trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}"))
    return TestClient(app)


def add_artifact_record(app, kind: str, bundle_status: str = "not-bundle") -> str:
    artifact = ArtifactRecord(
        kind=kind,
        project_id=None,
        path=f"memory://{kind}",
        sha256="3" * 64,
        size_bytes=1,
        schema_name=None,
        validation_status="valid" if kind.endswith("-json") else "skipped",
        validation_report=None,
        bundle_status=bundle_status,
        bundle_manifest=None,
        source={"type": "imported-local", "sourcePath": f"memory://{kind}"},
    )
    with session_scope(app.state.engine) as session:
        return add_artifact(session, artifact).id


def add_bundle_artifact_record(app, bundle_path: Path, kind: str) -> str:
    artifact = ArtifactRecord(
        kind=kind,
        project_id=None,
        path=str(bundle_path),
        sha256="6" * 64,
        size_bytes=bundle_path.stat().st_size,
        schema_name=None,
        validation_status="skipped",
        validation_report=None,
        bundle_status="valid",
        bundle_manifest=None,
        source={"type": "imported-local", "sourcePath": str(bundle_path)},
    )
    with session_scope(app.state.engine) as session:
        artifact_id = add_artifact(session, artifact).id
    if kind == "prepared-bundle":
        script_stage_run_start(app, artifact_id)
    return artifact_id


def script_stage_run_start(app, prepared_bundle_id: str) -> None:
    app.state.stage_session_service.provider = SequencedProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "select_prepared",
                            "tool": "select_prepared_bundle",
                            "artifactId": prepared_bundle_id,
                        },
                        {
                            "id": "start_run",
                            "tool": "start_run_from_prepared_bundle",
                        },
                    ]
                },
                ensure_ascii=False,
            ),
            "The world opens.",
        ]
    )


def receive_action_and_ack(websocket):
    action = websocket.receive_json()
    websocket.send_json({"status": "ok", "echo": action["echo"]})
    websocket.receive_json()
    return action


class SequencedProvider:
    def __init__(self, response_texts: list[str]):
        self.response_texts = response_texts
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        index = min(len(self.requests) - 1, len(self.response_texts) - 1)
        return ModelResponse(text=self.response_texts[index])


@pytest.mark.asyncio
async def test_napcat_unbound_group_messages_do_not_fall_back_to_default_run(tmp_path):
    app = create_app(
        settings=Settings(
            trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
        )
    )

    spoken = await app.state.floor_runtime.handle_event(
        normalize_event(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 510,
                "raw_message": "I listen.",
            }
        )
    )
    settled = await app.state.floor_runtime.handle_event(
        normalize_event(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 511,
                "raw_message": "/go",
            }
        )
    )

    assert spoken == []
    assert settled == []
    assert app.state.model_metrics.snapshot()["requests"] == 0
    assert "510" not in app.state.floor_runtime.messages
    assert "511" not in app.state.floor_runtime.messages
    assert "run_1" not in app.state.floor_runtime.batcher.open_batches


def write_prepared_bundle(path: Path, safety: dict | None = None) -> Path:
    manifest = {
        "bundleType": "prepared",
        "schemaVersion": "0.1",
        "scenarioId": "observatory",
        "producedBy": "prepare",
        "handoffTo": "run",
        "primary": {"role": "session", "file": "observatory.session.json"},
        "carriedScenario": {"file": "observatory.scn.json"},
        "liveSave": {"file": "observatory.run.json"},
    }
    scenario = {
        "meta": {"scenarioId": "observatory", "contentMode": "authored-scenario"},
        "playerSetup": {"briefSpoilerFree": "The old observatory waits."},
    }
    session_doc = {
        "meta": {"scenarioId": "observatory", "schemaVersion": "0.1"},
        "playerCharacters": [{"id": "pc_1", "name": "Lin", "stats": {}}],
        "selectedDifficulty": "hard",
        "safety": safety or {"stopSignal": "pause"},
    }
    run_state = {
        "meta": {"campaignId": "camp_observatory", "schemaVersion": "0.1"},
        "activeScenario": {
            "scenarioId": "observatory",
            "scenarioRef": "observatory.scn.json",
            "sessionRef": "observatory.session.json",
        },
        "worldState": {"basePins": [], "overlay": {}},
        "party": session_doc["playerCharacters"],
        "sessionLog": [],
    }
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("observatory.scn.json", json.dumps(scenario))
        archive.writestr("observatory.session.json", json.dumps(session_doc))
        archive.writestr("observatory.run.json", json.dumps(run_state))
    return path


def write_rule_prepared_bundle(path: Path, engine_text: str | None = None) -> Path:
    rule_dir = "deps/obsidian-d6@0.1.0.ruleengine"
    manifest = {
        "bundleType": "prepared",
        "schemaVersion": "0.1",
        "scenarioId": "observatory",
        "producedBy": "prepare",
        "handoffTo": "run",
        "primary": {"role": "session", "file": "observatory.session.json"},
        "carriedScenario": {"file": "observatory.scn.json"},
        "liveSave": {"file": "observatory.run.json"},
        "vendoredDependencies": [
            {
                "role": "rule-engine",
                "package": "obsidian-d6",
                "version": "0.1.0",
                "file": f"{rule_dir}/obsidian-d6.ruleengine.json",
                "members": [
                    f"{rule_dir}/engine.py",
                    f"{rule_dir}/rules.md",
                    f"{rule_dir}/content/moves.json",
                ],
            }
        ],
    }
    scenario = {
        "meta": {
            "scenarioId": "observatory",
            "contentMode": "authored-scenario",
            "rulePackages": [{"package": "obsidian-d6", "version": "0.1.0"}],
        },
        "playerSetup": {"briefSpoilerFree": "The old observatory waits."},
    }
    session_doc = {
        "meta": {"scenarioId": "observatory", "schemaVersion": "0.1"},
        "playerCharacters": [{"id": "pc_1", "name": "Lin", "stats": {"nerve": 2}}],
        "selectedDifficulty": "hard",
        "safety": {"stopSignal": "pause"},
    }
    run_state = {
        "meta": {"campaignId": "camp_observatory", "schemaVersion": "0.1"},
        "activeScenario": {"scenarioId": "observatory"},
        "worldState": {"basePins": [], "overlay": {}},
        "position": {"scene": "opening"},
        "party": session_doc["playerCharacters"],
        "sessionLog": [],
    }
    rule_manifest = {
        "meta": {"id": "obsidian-d6", "version": "0.1.0", "title": "Obsidian d6"},
        "entry": "engine.py",
        "rulesDoc": "rules.md",
        "content": ["content/moves.json"],
    }
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("observatory.scn.json", json.dumps(scenario))
        archive.writestr("observatory.session.json", json.dumps(session_doc))
        archive.writestr("observatory.run.json", json.dumps(run_state))
        archive.writestr(
            f"{rule_dir}/obsidian-d6.ruleengine.json",
            json.dumps(rule_manifest),
        )
        archive.writestr(f"{rule_dir}/rules.md", "Roll 2d6; 10+ is a clean success.")
        archive.writestr(
            f"{rule_dir}/engine.py",
            engine_text
            or (
                "def resolve(request, state):\n"
                "    return {\n"
                "        'ok': True,\n"
                "        'outcome': 'clean-success',\n"
                "        'total': request.get('rollTotal'),\n"
                "        'scene': state.get('position', {}).get('scene'),\n"
                "    }\n"
            ),
        )
        archive.writestr(f"{rule_dir}/content/moves.json", "[]")
    return path


def write_rule_prepared_bundle_with_edits(path: Path) -> Path:
    return write_rule_prepared_bundle(
        path,
        engine_text=(
            "def resolve(request, state):\n"
            "    return {\n"
            "        'ok': True,\n"
            "        'outcome': 'clean-success',\n"
            "        'edits': [\n"
            "            {\n"
            "                'op': 'add',\n"
            "                'path': 'worldState.overlay.clocks',\n"
            "                'value': {'id': 'lock-pressure', 'ticks': 1},\n"
            "            }\n"
            "        ],\n"
            "        'trace': {\n"
            "            'ruleRef': 'obsidian-d6.check',\n"
            "            'trace': {'total': request.get('rollTotal')},\n"
            "        },\n"
            "    }\n"
        ),
    )


def create_table_and_run(client: TestClient) -> tuple[str, str]:
    table_id = client.post("/tables", json={"name": "Bound Table"}).json()["id"]
    run_id = client.post(
        "/runs",
        json={"tableId": table_id, "preparedBundleArtifactId": "art_bound"},
    ).json()["id"]
    return table_id, run_id


def test_create_and_list_napcat_group_binding_api(tmp_path):
    client = make_client(tmp_path)
    table_id, run_id = create_table_and_run(client)

    created = client.post(
        "/adapters/napcat/bindings",
        json={"groupId": "100", "tableId": table_id, "runId": run_id},
    )

    assert created.status_code == 200
    assert created.json()["adapter"] == "napcat"
    assert created.json()["groupId"] == "100"
    assert created.json()["tableId"] == table_id
    assert created.json()["runId"] == run_id

    listed = client.get("/adapters/napcat/bindings")

    assert listed.status_code == 200
    assert listed.json()["items"] == [created.json()]


def test_napcat_runtime_uses_group_binding_for_table_and_run(tmp_path):
    app = create_app(settings=Settings(trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}"))
    client = TestClient(app)
    table_id, run_id = create_table_and_run(client)
    client.post(
        "/adapters/napcat/bindings",
        json={"groupId": "100", "tableId": table_id, "runId": run_id},
    )

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 500,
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
                "message_id": 501,
                "raw_message": "I listen.",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 502,
                "raw_message": "/go",
            }
        )
        public = websocket.receive_json()

    assert app.state.floor_runtime.seats.binding_for_user(table_id, "200").seat_key == "s1"
    assert app.state.floor_runtime.messages["501"].run_id == run_id
    persisted_public = client.get(f"/outbox/{public['echo']}").json()
    assert persisted_public["delivery"]["table_id"] == table_id


def test_napcat_leave_releases_joined_seat_and_private_context(tmp_path):
    app = create_app(settings=Settings(trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}"))
    client = TestClient(app)
    table_id, run_id = create_table_and_run(client)
    client.post(
        "/adapters/napcat/bindings",
        json={"groupId": "100", "tableId": table_id, "runId": run_id},
    )

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 503,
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
                "message_id": 504,
                "raw_message": "/leave",
            }
        )
        left = websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "private",
                "user_id": 200,
                "message_id": 505,
                "raw_message": "This should not be tied to s1.",
            }
        )
        private_ack = websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 201,
                "message_id": 506,
                "raw_message": "/join",
            }
        )
        rejoined = websocket.receive_json()

    assert left["action"] == "send_group_msg"
    assert "已离开座位 s1" in left["params"]["message"]
    assert private_ack == {"ok": True, "kind": "message"}
    assert rejoined["params"]["message"].endswith("s1")
    assert app.state.floor_runtime.seats.binding_for_user(table_id, "200") is None
    assert app.state.floor_runtime.seats.binding_for_user(table_id, "201").seat_key == "s1"
    assert "505" not in app.state.floor_runtime.messages


def test_napcat_private_message_uses_joined_group_run_context(tmp_path):
    app = create_app(settings=Settings(trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}"))
    client = TestClient(app)
    table_id, run_id = create_table_and_run(client)
    client.post(
        "/adapters/napcat/bindings",
        json={"groupId": "100", "tableId": table_id, "runId": run_id},
    )

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 520,
                "raw_message": "/join",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "private",
                "user_id": 200,
                "message_id": 521,
                "raw_message": "I hide the key in my sleeve.",
            }
        )
        private_recorded = websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 522,
                "raw_message": "/go",
            }
        )
        public = websocket.receive_json()

    assert private_recorded == {"ok": True, "kind": "message"}
    assert app.state.floor_runtime.messages["521"].table_id == table_id
    assert app.state.floor_runtime.messages["521"].run_id == run_id
    assert app.state.floor_runtime.messages["521"].seat_key == "s1"
    assert app.state.floor_runtime.messages["521"].channel == "private"
    persisted_public = client.get(f"/outbox/{public['echo']}").json()
    assert persisted_public["delivery"]["table_id"] == table_id


def test_napcat_swap_transfers_joined_seat_to_mentioned_user(tmp_path):
    app = create_app(settings=Settings(trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}"))
    client = TestClient(app)
    table_id, run_id = create_table_and_run(client)
    client.post(
        "/adapters/napcat/bindings",
        json={"groupId": "100", "tableId": table_id, "runId": run_id},
    )

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 523,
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
                "message_id": 524,
                "message": [
                    {"type": "text", "data": {"text": "/swap "}},
                    {"type": "at", "data": {"qq": "201"}},
                ],
            }
        )
        swapped = websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "private",
                "user_id": 201,
                "message_id": 525,
                "raw_message": "I take over this seat privately.",
            }
        )
        private_recorded = websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "private",
                "user_id": 200,
                "message_id": 526,
                "raw_message": "The former holder should not stay bound.",
            }
        )
        former_private_ack = websocket.receive_json()

    assert swapped["action"] == "send_group_msg"
    assert "s1" in swapped["params"]["message"]
    assert "201" in swapped["params"]["message"]
    assert private_recorded == {"ok": True, "kind": "message"}
    assert former_private_ack == {"ok": True, "kind": "message"}
    assert app.state.floor_runtime.seats.binding_for_user(table_id, "200") is None
    assert app.state.floor_runtime.seats.binding_for_user(table_id, "201").seat_key == "s1"
    assert app.state.floor_runtime.messages["525"].table_id == table_id
    assert app.state.floor_runtime.messages["525"].run_id == run_id
    assert app.state.floor_runtime.messages["525"].seat_key == "s1"
    assert app.state.floor_runtime.messages["525"].channel == "private"
    assert "526" not in app.state.floor_runtime.messages


def test_napcat_swap_rejects_target_user_who_already_holds_a_seat(tmp_path):
    app = create_app(settings=Settings(trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}"))
    client = TestClient(app)
    table_id, run_id = create_table_and_run(client)
    client.post(
        "/adapters/napcat/bindings",
        json={"groupId": "100", "tableId": table_id, "runId": run_id},
    )

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 527,
                "raw_message": "/join",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 201,
                "message_id": 528,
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
                "message_id": 529,
                "message": [
                    {"type": "text", "data": {"text": "/swap "}},
                    {"type": "at", "data": {"qq": "201"}},
                ],
            }
        )
        rejected = websocket.receive_json()

    assert rejected["action"] == "send_group_msg"
    assert "已经持有座位" in rejected["params"]["message"]
    assert app.state.floor_runtime.seats.binding_for_user(table_id, "200").seat_key == "s1"
    assert app.state.floor_runtime.seats.binding_for_user(table_id, "201").seat_key == "s2"


def test_napcat_private_message_uses_persisted_seat_binding_after_restart(tmp_path):
    db_url = f"sqlite:///{tmp_path / 'api.db'}"
    app = create_app(settings=Settings(trpg_db_url=db_url))
    client = TestClient(app)
    table_id, run_id = create_table_and_run(client)
    client.post(
        "/adapters/napcat/bindings",
        json={"groupId": "100", "tableId": table_id, "runId": run_id},
    )
    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 530,
                "raw_message": "/join",
            }
        )
        websocket.receive_json()

    restarted_app = create_app(settings=Settings(trpg_db_url=db_url))
    restarted_client = TestClient(restarted_app)

    with restarted_client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "private",
                "user_id": 200,
                "message_id": 531,
                "raw_message": "I keep this from the others.",
            }
        )
        private_recorded = websocket.receive_json()

    assert private_recorded == {"ok": True, "kind": "message"}
    assert restarted_app.state.floor_runtime.messages["531"].table_id == table_id
    assert restarted_app.state.floor_runtime.messages["531"].run_id == run_id
    assert restarted_app.state.floor_runtime.messages["531"].seat_key == "s1"
    assert restarted_app.state.floor_runtime.messages["531"].channel == "private"


def test_napcat_swapped_seat_binding_survives_restart(tmp_path):
    db_url = f"sqlite:///{tmp_path / 'api.db'}"
    app = create_app(settings=Settings(trpg_db_url=db_url))
    client = TestClient(app)
    table_id, run_id = create_table_and_run(client)
    client.post(
        "/adapters/napcat/bindings",
        json={"groupId": "100", "tableId": table_id, "runId": run_id},
    )
    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 532,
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
                "message_id": 533,
                "message": [
                    {"type": "text", "data": {"text": "/swap "}},
                    {"type": "at", "data": {"qq": "201"}},
                ],
            }
        )
        websocket.receive_json()

    restarted_app = create_app(settings=Settings(trpg_db_url=db_url))
    restarted_client = TestClient(restarted_app)

    with restarted_client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "private",
                "user_id": 201,
                "message_id": 534,
                "raw_message": "I continue after reconnect.",
            }
        )
        new_holder_private = websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "private",
                "user_id": 200,
                "message_id": 535,
                "raw_message": "The old holder should not continue after reconnect.",
            }
        )
        old_holder_private = websocket.receive_json()

    assert new_holder_private == {"ok": True, "kind": "message"}
    assert old_holder_private == {"ok": True, "kind": "message"}
    assert restarted_app.state.floor_runtime.messages["534"].table_id == table_id
    assert restarted_app.state.floor_runtime.messages["534"].run_id == run_id
    assert restarted_app.state.floor_runtime.messages["534"].seat_key == "s1"
    assert restarted_app.state.floor_runtime.messages["534"].channel == "private"
    assert "535" not in restarted_app.state.floor_runtime.messages


def test_napcat_status_reports_bound_runtime_context(tmp_path):
    app = create_app(settings=Settings(trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}"))
    client = TestClient(app)
    table_id, run_id = create_table_and_run(client)
    client.post(
        "/adapters/napcat/bindings",
        json={"groupId": "100", "tableId": table_id, "runId": run_id},
    )

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 600,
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
                "message_id": 601,
                "raw_message": "I listen.",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 602,
                "raw_message": "/status",
            }
        )
        status = websocket.receive_json()

    assert status["action"] == "send_group_msg"
    assert status["params"]["group_id"] == 100
    message = status["params"]["message"]
    assert f"table={table_id}" in message
    assert f"run={run_id}" in message
    assert "seats=1" in message
    assert "openBatchMessages=1" in message
    assert "provider=FakeModelProvider" in message
    assert "outbox=SqliteOutbox" in message


def test_napcat_enter_world_command_creates_table_run_and_binds_group(tmp_path):
    app = create_app(
        settings=Settings(
            trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
        )
    )
    prepared_bundle = write_prepared_bundle(tmp_path / "observatory.prepared-bundle.zip")
    prepared_bundle_id = add_bundle_artifact_record(app, prepared_bundle, "prepared-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 700,
                "raw_message": f"/enter world {prepared_bundle_id}",
            }
        )
        started = websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 701,
                "raw_message": "/status",
            }
        )
        status = websocket.receive_json()

    assert started["action"] == "send_group_msg"
    assert started["params"]["group_id"] == 100
    assert "preparedBundle=" not in started["params"]["message"]
    assert "/trpg" not in started["params"]["message"]
    binding = client.get("/adapters/napcat/bindings").json()["items"][0]
    assert binding["groupId"] == "100"

    table = client.get(f"/tables/{binding['tableId']}").json()
    run = client.get(f"/runs/{binding['runId']}").json()
    run_artifact = client.get(f"/artifacts/{run['currentRunArtifactId']}").json()
    assert table["preparedBundleArtifactId"] == prepared_bundle_id
    assert run["currentRunArtifactId"] != prepared_bundle_id
    assert run_artifact["kind"] == "run-json"
    assert run_artifact["validationStatus"] == "valid"
    assert Path(run_artifact["path"]).name == "observatory.run.json"
    assert json.loads(Path(run_artifact["path"]).read_text(encoding="utf-8"))["sessionLog"] == []
    context = app.state.floor_runtime.context_resolver(
        normalize_event(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 702,
                "raw_message": "/status",
            }
        )
    )
    assert context.input_artifact_ids == [prepared_bundle_id, run["currentRunArtifactId"]]
    assert f"table={binding['tableId']}" in status["params"]["message"]
    assert f"run={binding['runId']}" in status["params"]["message"]


def test_napcat_go_persists_next_run_artifact(tmp_path):
    app = create_app(
        settings=Settings(
            trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            fake_run_response="〔公开〕A cold bell rings.\n〔私·s1〕Your hidden mark burns.",
        )
    )
    prepared_bundle = write_prepared_bundle(tmp_path / "observatory.prepared-bundle.zip")
    prepared_bundle_id = add_bundle_artifact_record(app, prepared_bundle, "prepared-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 710,
                "raw_message": f"/enter world {prepared_bundle_id}",
            }
        )
        websocket.receive_json()
        binding = client.get("/adapters/napcat/bindings").json()["items"][0]
        initial_run = client.get(f"/runs/{binding['runId']}").json()

        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 711,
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
                "message_id": 712,
                "raw_message": "I inspect the lens.",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 713,
                "raw_message": "/go",
            }
        )
        public = websocket.receive_json()
        private = websocket.receive_json()

    updated_run = client.get(f"/runs/{binding['runId']}").json()
    next_artifact = client.get(f"/artifacts/{updated_run['currentRunArtifactId']}").json()
    next_run_state = json.loads(Path(next_artifact["path"]).read_text(encoding="utf-8"))

    assert public["params"]["message"] == "A cold bell rings."
    assert private["action"] == "send_private_msg"
    assert private["params"]["user_id"] == 200
    assert private["params"]["message"] == "Your hidden mark burns."
    assert updated_run["currentRunArtifactId"] != initial_run["currentRunArtifactId"]
    assert next_artifact["kind"] == "run-json"
    assert next_artifact["validationStatus"] == "valid"
    assert next_run_state["sessionLog"] == [
        {
            "seq": 1,
            "recap": "A cold bell rings.",
            "turn": 1,
            "messages": [{"seat": "s1", "channel": "public", "text": "I inspect the lens."}],
            "outputs": [{"kind": "public", "seatKeys": [], "text": "A cold bell rings."}],
        }
    ]
    assert next_run_state["party"][0]["privateLog"] == [
        {"seq": 1, "note": "Your hidden mark burns."}
    ]


def test_napcat_go_routes_multi_seat_private_outputs_to_exact_users(tmp_path):
    app = create_app(
        settings=Settings(
            trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            fake_run_response=(
                "〔公开〕The hall clock strikes.\n"
                "〔私·s1〕Only Lin sees the first key.\n"
                "〔私·s2〕Only Mara hears the second chime.\n"
                "〔私·s1,s2〕Both of you feel the hidden stair shift."
            ),
        )
    )
    prepared_bundle = write_prepared_bundle(tmp_path / "observatory.prepared-bundle.zip")
    prepared_bundle_id = add_bundle_artifact_record(app, prepared_bundle, "prepared-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 715,
                "raw_message": f"/enter world {prepared_bundle_id}",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 716,
                "raw_message": "/join",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 201,
                "message_id": 717,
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
                "message_id": 718,
                "raw_message": "I listen for the clock.",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 201,
                "message_id": 719,
                "raw_message": "I watch the staircase.",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 720,
                "raw_message": "/go",
            }
        )
        actions = [websocket.receive_json() for _ in range(5)]

    assert actions[0]["action"] == "send_group_msg"
    assert actions[0]["params"] == {
        "group_id": 100,
        "message": "The hall clock strikes.",
    }
    private_actions = actions[1:]
    assert [action["action"] for action in private_actions] == [
        "send_private_msg",
        "send_private_msg",
        "send_private_msg",
        "send_private_msg",
    ]
    assert [(action["params"]["user_id"], action["params"]["message"]) for action in private_actions] == [
        (200, "Only Lin sees the first key."),
        (201, "Only Mara hears the second chime."),
        (200, "Both of you feel the hidden stair shift."),
        (201, "Both of you feel the hidden stair shift."),
    ]


def test_napcat_run_turn_can_resolve_vendored_rule_package(tmp_path):
    app = create_app(
        settings=Settings(
            trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
        )
    )
    app.state.floor_runtime.provider = SequencedProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "req_rule",
                            "tool": "resolve_rule",
                            "package": "obsidian-d6",
                            "request": {
                                "kind": "check",
                                "actor": "pc_1",
                                "stat": "nerve",
                                "rollTotal": 12,
                            },
                            "state": {"position": {"scene": "opening"}},
                        }
                    ]
                }
            ),
            "〔公开〕The lock opens after a clean success.",
        ]
    )
    prepared_bundle = write_rule_prepared_bundle(tmp_path / "observatory.prepared-bundle.zip")
    prepared_bundle_id = add_bundle_artifact_record(app, prepared_bundle, "prepared-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 721,
                "raw_message": f"/enter world {prepared_bundle_id}",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 722,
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
                "message_id": 723,
                "raw_message": "I test the lock with nerve.",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 724,
                "raw_message": "/go",
            }
        )
        public = websocket.receive_json()

    provider = app.state.floor_runtime.provider
    assert len(provider.requests) == 2
    second_prompt = provider.requests[1].messages[2]["content"]
    assert "ruleToolResults" in second_prompt
    assert "clean-success" in second_prompt
    assert "opening" in second_prompt
    assert public["action"] == "send_group_msg"
    assert public["params"]["message"] == "The lock opens after a clean success."


def test_napcat_rule_engine_edits_and_trace_persist_to_run_state(tmp_path):
    app = create_app(
        settings=Settings(
            trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
        )
    )
    app.state.floor_runtime.provider = SequencedProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "req_rule",
                            "tool": "resolve_rule",
                            "package": "obsidian-d6",
                            "request": {
                                "kind": "check",
                                "actor": "pc_1",
                                "stat": "nerve",
                                "rollTotal": 12,
                            },
                            "state": {"position": {"scene": "opening"}},
                        }
                    ]
                }
            ),
            "The lock opens after a clean success.",
        ]
    )
    prepared_bundle = write_rule_prepared_bundle_with_edits(
        tmp_path / "observatory.prepared-bundle.zip"
    )
    prepared_bundle_id = add_bundle_artifact_record(app, prepared_bundle, "prepared-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 725,
                "raw_message": f"/enter world {prepared_bundle_id}",
            }
        )
        websocket.receive_json()
        binding = client.get("/adapters/napcat/bindings").json()["items"][0]
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 726,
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
                "message_id": 727,
                "raw_message": "I test the lock with nerve.",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 728,
                "raw_message": "/go",
            }
        )
        public = websocket.receive_json()

    updated_run = client.get(f"/runs/{binding['runId']}").json()
    next_artifact = client.get(f"/artifacts/{updated_run['currentRunArtifactId']}").json()
    next_run_state = json.loads(Path(next_artifact["path"]).read_text(encoding="utf-8"))

    assert public["params"]["message"] == "The lock opens after a clean success."
    assert next_run_state["worldState"]["overlay"]["clocks"] == [
        {"id": "lock-pressure", "ticks": 1}
    ]
    assert next_run_state["ruleTraceLog"] == [
        {
            "seq": 1,
            "requestId": "req_rule",
            "rulePackId": "obsidian-d6",
            "ruleRef": "obsidian-d6.check",
            "trace": {"total": 12},
        }
    ]


def test_napcat_run_turn_chains_search_then_rule_resolution(tmp_path):
    app = create_app(
        settings=Settings(
            trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
        )
    )
    app.state.floor_runtime.provider = SequencedProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "req_search",
                            "tool": "search_web",
                            "query": "rusted observatory lock omen",
                        }
                    ]
                }
            ),
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "req_rule",
                            "tool": "resolve_rule",
                            "package": "obsidian-d6",
                            "request": {
                                "kind": "check",
                                "actor": "pc_1",
                                "stat": "nerve",
                                "rollTotal": 12,
                            },
                            "state": {"position": {"scene": "opening"}},
                        }
                    ]
                }
            ),
            "The searched omen and clean check open the lock.",
        ]
    )
    search_calls = []

    def search_web(request: dict) -> dict:
        search_calls.append(request)
        return {
            "requestId": request["id"],
            "tool": "search_web",
            "status": "ok",
            "results": [
                {
                    "title": "Rusted Locks",
                    "url": "https://example.test/locks",
                    "snippet": "Rusted observatory locks are read as delayed warnings.",
                }
            ],
        }

    app.state.floor_runtime.web_searcher = search_web
    prepared_bundle = write_rule_prepared_bundle_with_edits(
        tmp_path / "observatory.prepared-bundle.zip"
    )
    prepared_bundle_id = add_bundle_artifact_record(app, prepared_bundle, "prepared-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 729,
                "raw_message": f"/enter world {prepared_bundle_id}",
            }
        )
        websocket.receive_json()
        binding = client.get("/adapters/napcat/bindings").json()["items"][0]
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 730,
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
                "message_id": 731,
                "raw_message": "I test the lock after recalling the omen.",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 732,
                "raw_message": "/go",
            }
        )
        public = websocket.receive_json()

    provider = app.state.floor_runtime.provider
    updated_run = client.get(f"/runs/{binding['runId']}").json()
    next_artifact = client.get(f"/artifacts/{updated_run['currentRunArtifactId']}").json()
    next_run_state = json.loads(Path(next_artifact["path"]).read_text(encoding="utf-8"))
    third_prompt = provider.requests[2].messages[2]["content"]

    assert len(provider.requests) == 3
    assert search_calls == [
        {
            "id": "req_search",
            "tool": "search_web",
            "query": "rusted observatory lock omen",
        }
    ]
    assert "Rusted observatory locks are read as delayed warnings" in third_prompt
    assert "clean-success" in third_prompt
    assert public["params"]["message"] == "The searched omen and clean check open the lock."
    assert next_run_state["worldState"]["overlay"]["clocks"] == [
        {"id": "lock-pressure", "ticks": 1}
    ]
    assert next_run_state["ruleTraceLog"][0]["requestId"] == "req_rule"


def test_napcat_go_applies_run_state_patch_without_sending_patch_text(tmp_path):
    app = create_app(
        settings=Settings(
            trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            fake_run_response=(
                "〔公开〕The bell advances.\n"
                "```trpg-run-state-patch\n"
                '{"edits":[{"op":"add","path":"worldState.overlay.clocks",'
                '"value":{"id":"bell","ticks":1}},'
                '{"op":"set","path":"position.location","value":"bell tower"}],'
                '"ruleTrace":[{"seq":1,"ruleRef":"clock.advance","trace":{"ticks":1}}]}\n'
                "```"
            ),
        )
    )
    prepared_bundle = write_prepared_bundle(tmp_path / "observatory.prepared-bundle.zip")
    prepared_bundle_id = add_bundle_artifact_record(app, prepared_bundle, "prepared-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 720,
                "raw_message": f"/enter world {prepared_bundle_id}",
            }
        )
        websocket.receive_json()
        binding = client.get("/adapters/napcat/bindings").json()["items"][0]
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 721,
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
                "message_id": 722,
                "raw_message": "I wait for the bell.",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 723,
                "raw_message": "/go",
            }
        )
        public = websocket.receive_json()

    updated_run = client.get(f"/runs/{binding['runId']}").json()
    next_artifact = client.get(f"/artifacts/{updated_run['currentRunArtifactId']}").json()
    next_run_state = json.loads(Path(next_artifact["path"]).read_text(encoding="utf-8"))

    assert public["params"]["message"] == "The bell advances."
    assert "trpg-run-state-patch" not in public["params"]["message"]
    assert next_run_state["worldState"]["overlay"]["clocks"] == [{"id": "bell", "ticks": 1}]
    assert next_run_state["position"]["location"] == "bell tower"
    assert next_run_state["ruleTraceLog"] == [
        {"seq": 1, "ruleRef": "clock.advance", "trace": {"ticks": 1}}
    ]


def test_napcat_go_replaces_output_that_hits_session_safety_line(tmp_path):
    app = create_app(
        settings=Settings(
            trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            fake_run_response="〔公开〕The lens shows an eye injury in detail.",
        )
    )
    prepared_bundle = write_prepared_bundle(
        tmp_path / "observatory.prepared-bundle.zip",
        safety={"stopSignal": "pause", "lines": ["eye injury"], "veils": []},
    )
    prepared_bundle_id = add_bundle_artifact_record(app, prepared_bundle, "prepared-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 725,
                "raw_message": f"/enter world {prepared_bundle_id}",
            }
        )
        websocket.receive_json()
        binding = client.get("/adapters/napcat/bindings").json()["items"][0]
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 726,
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
                "message_id": 727,
                "raw_message": "I inspect the lens.",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 728,
                "raw_message": "/go",
            }
        )
        public = websocket.receive_json()
        safety = app.state.floor_runtime.run_controls[binding["runId"]].safety
        assert safety.active is True
        assert safety.signal == "session-safety-line"
        assert safety.channel == "system"
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 1729,
                "raw_message": "/go",
            }
        )
        blocked = websocket.receive_json()

    updated_run = client.get(f"/runs/{binding['runId']}").json()
    next_artifact = client.get(f"/artifacts/{updated_run['currentRunArtifactId']}").json()
    next_run_state = json.loads(Path(next_artifact["path"]).read_text(encoding="utf-8"))

    assert "eye injury" not in public["params"]["message"].lower()
    assert "安全" in public["params"]["message"]
    assert blocked["action"] == "send_group_msg"
    assert "eye injury" not in blocked["params"]["message"].lower()
    assert "eye injury" not in next_run_state["sessionLog"][0]["recap"].lower()
    assert next_run_state["sessionLog"][0]["outputs"] == [
        {
            "kind": "public",
            "seatKeys": [],
            "text": public["params"]["message"],
        }
    ]


def test_napcat_go_ignores_run_state_patch_outside_runtime_paths(tmp_path):
    app = create_app(
        settings=Settings(
            trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            fake_run_response=(
                "〔公开〕Only runtime overlay changes persist.\n"
                "```trpg-run-state-patch\n"
                '{"edits":[{"op":"set","path":"activeScenario.scenarioId","value":"hacked"},'
                '{"op":"set","path":"meta.schemaVersion","value":"999"},'
                '{"op":"add","path":"worldState.overlay.events",'
                '"value":{"id":"evt_1","summary":"A bell rang."}}]}\n'
                "```"
            ),
        )
    )
    prepared_bundle = write_prepared_bundle(tmp_path / "observatory.prepared-bundle.zip")
    prepared_bundle_id = add_bundle_artifact_record(app, prepared_bundle, "prepared-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 730,
                "raw_message": f"/enter world {prepared_bundle_id}",
            }
        )
        websocket.receive_json()
        binding = client.get("/adapters/napcat/bindings").json()["items"][0]
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 731,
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
                "message_id": 732,
                "raw_message": "I listen for echoes.",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 733,
                "raw_message": "/go",
            }
        )
        public = websocket.receive_json()

    updated_run = client.get(f"/runs/{binding['runId']}").json()
    next_artifact = client.get(f"/artifacts/{updated_run['currentRunArtifactId']}").json()
    next_run_state = json.loads(Path(next_artifact["path"]).read_text(encoding="utf-8"))

    assert public["params"]["message"] == "Only runtime overlay changes persist."
    assert next_run_state["activeScenario"]["scenarioId"] == "observatory"
    assert next_run_state["meta"]["schemaVersion"] == "0.1"
    assert next_run_state["worldState"]["overlay"]["events"] == [
        {"id": "evt_1", "summary": "A bell rang."}
    ]


def test_napcat_go_records_controls_without_sending_control_labels(tmp_path):
    app = create_app(
        settings=Settings(
            trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            fake_run_response=(
                "〔公开〕Waiting for Lin.\n"
                "〔待·s1〕\n"
                "〔毕〕\n"
                "〔阶段毕〕"
            ),
        )
    )
    prepared_bundle = write_prepared_bundle(tmp_path / "observatory.prepared-bundle.zip")
    prepared_bundle_id = add_bundle_artifact_record(app, prepared_bundle, "prepared-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 740,
                "raw_message": f"/enter world {prepared_bundle_id}",
            }
        )
        websocket.receive_json()
        binding = client.get("/adapters/napcat/bindings").json()["items"][0]
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 741,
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
                "message_id": 742,
                "raw_message": "I wait.",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 743,
                "raw_message": "/go",
            }
        )
        public = websocket.receive_json()

    assert public["params"]["message"] == "Waiting for Lin."
    assert "待" not in public["params"]["message"]
    control_state = app.state.floor_runtime.run_controls[binding["runId"]]
    assert control_state.waiting_for == ["s1"]
    assert control_state.turn_finished is True
    assert control_state.phase_finished is True


def test_napcat_private_safety_signal_interrupts_group_run(tmp_path):
    app = create_app(
        settings=Settings(
            trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
        )
    )
    prepared_bundle = write_prepared_bundle(tmp_path / "observatory.prepared-bundle.zip")
    prepared_bundle_id = add_bundle_artifact_record(app, prepared_bundle, "prepared-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 750,
                "raw_message": f"/enter world {prepared_bundle_id}",
            }
        )
        websocket.receive_json()
        binding = client.get("/adapters/napcat/bindings").json()["items"][0]
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 751,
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
                "message_id": 752,
                "raw_message": "I open the red door.",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "private",
                "user_id": 200,
                "message_id": 753,
                "raw_message": "X-card",
            }
        )
        paused = websocket.receive_json()

    assert paused["action"] == "send_group_msg"
    assert paused["params"]["group_id"] == 100
    assert "暂停" in paused["params"]["message"]
    assert binding["runId"] not in app.state.floor_runtime.batcher.open_batches
    assert "753" not in app.state.floor_runtime.messages
    safety = app.state.floor_runtime.run_controls[binding["runId"]].safety
    assert safety.active is True
    assert safety.signal == "X-card"
    assert safety.seat_key == "s1"
    assert safety.channel == "private"


def test_napcat_custom_session_stop_signal_interrupts_group_run(tmp_path):
    app = create_app(
        settings=Settings(
            trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            fake_run_response="〔公开〕This should not be called.",
        )
    )
    prepared_bundle = write_prepared_bundle(
        tmp_path / "observatory.prepared-bundle.zip",
        safety={"stopSignal": "brake", "lines": [], "veils": []},
    )
    prepared_bundle_id = add_bundle_artifact_record(app, prepared_bundle, "prepared-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 860,
                "raw_message": f"/enter world {prepared_bundle_id}",
            }
        )
        receive_action_and_ack(websocket)
        binding = client.get("/adapters/napcat/bindings").json()["items"][0]
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 861,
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
                "message_id": 862,
                "raw_message": "I open the red door.",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 863,
                "raw_message": "brake",
            }
        )
        paused = websocket.receive_json()

    assert paused["action"] == "send_group_msg"
    assert paused["params"]["group_id"] == 100
    assert "暂停" in paused["params"]["message"]
    assert binding["runId"] not in app.state.floor_runtime.batcher.open_batches
    assert "863" not in app.state.floor_runtime.messages
    assert app.state.floor_runtime.outbox.pending_actions() == []
    safety = app.state.floor_runtime.run_controls[binding["runId"]].safety
    assert safety.active is True
    assert safety.signal == "brake"
    assert safety.seat_key == "s1"
    assert safety.channel == "public"


def test_napcat_go_is_blocked_while_safety_pause_is_active_until_resume(tmp_path):
    app = create_app(
        settings=Settings(
            trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            fake_run_response="〔公开〕The room answers after safety is confirmed.",
        )
    )
    prepared_bundle = write_prepared_bundle(tmp_path / "observatory.prepared-bundle.zip")
    prepared_bundle_id = add_bundle_artifact_record(app, prepared_bundle, "prepared-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 870,
                "raw_message": f"/enter world {prepared_bundle_id}",
            }
        )
        websocket.receive_json()
        binding = client.get("/adapters/napcat/bindings").json()["items"][0]
        initial_run = client.get(f"/runs/{binding['runId']}").json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 871,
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
                "message_id": 872,
                "raw_message": "I open the red door.",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 873,
                "raw_message": "X-card",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 874,
                "raw_message": "/go",
            }
        )
        blocked = websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 875,
                "raw_message": "继续",
            }
        )
        resumed = websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 876,
                "raw_message": "I check the window instead.",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 877,
                "raw_message": "/go",
            }
        )
        settled = websocket.receive_json()

    updated_run = client.get(f"/runs/{binding['runId']}").json()

    assert "安全暂停" in blocked["params"]["message"]
    assert "The room answers" not in blocked["params"]["message"]
    assert "恢复" in resumed["params"]["message"]
    assert settled["params"]["message"] == "The room answers after safety is confirmed."
    assert updated_run["turnIndex"] == initial_run["turnIndex"] + 1
    assert app.state.floor_runtime.run_controls[binding["runId"]].safety.active is False


def test_napcat_regular_messages_during_safety_pause_are_not_added_to_batch(tmp_path):
    app = create_app(
        settings=Settings(
            trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            fake_run_response="〔公开〕This should wait for recovery.",
        )
    )
    prepared_bundle = write_prepared_bundle(tmp_path / "observatory.prepared-bundle.zip")
    prepared_bundle_id = add_bundle_artifact_record(app, prepared_bundle, "prepared-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 880,
                "raw_message": f"/enter world {prepared_bundle_id}",
            }
        )
        websocket.receive_json()
        binding = client.get("/adapters/napcat/bindings").json()["items"][0]
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 881,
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
                "message_id": 882,
                "raw_message": "I open the red door.",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 883,
                "raw_message": "X-card",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 884,
                "raw_message": "Let's rewrite that without the red door.",
            }
        )
        blocked = websocket.receive_json()

    assert "安全暂停" in blocked["params"]["message"]
    assert "884" not in app.state.floor_runtime.messages
    assert binding["runId"] not in app.state.floor_runtime.batcher.open_batches


def test_napcat_rewrite_during_safety_pause_records_instruction_without_model_call(tmp_path):
    app = create_app(
        settings=Settings(
            trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            fake_run_response="〔公开〕This should not run during rewrite.",
        )
    )
    prepared_bundle = write_prepared_bundle(tmp_path / "observatory.prepared-bundle.zip")
    prepared_bundle_id = add_bundle_artifact_record(app, prepared_bundle, "prepared-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 900,
                "raw_message": f"/enter world {prepared_bundle_id}",
            }
        )
        receive_action_and_ack(websocket)
        binding = client.get("/adapters/napcat/bindings").json()["items"][0]
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 901,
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
                "message_id": 902,
                "raw_message": "I open the red door.",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 903,
                "raw_message": "X-card",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 904,
                "raw_message": "改写：不要出现红门，换成窗边的冷风。",
            }
        )
        rewritten = websocket.receive_json()

    safety = app.state.floor_runtime.run_controls[binding["runId"]].safety
    assert "改写" in rewritten["params"]["message"]
    assert safety.active is False
    assert safety.resolution == "rewrite"
    assert safety.rewrite == "不要出现红门，换成窗边的冷风。"
    assert "904" not in app.state.floor_runtime.messages
    assert binding["runId"] not in app.state.floor_runtime.batcher.open_batches
    assert app.state.floor_runtime.outbox.pending_actions() == []


def test_napcat_unsupported_rewind_and_review_during_safety_pause_do_not_enter_batch(
    tmp_path,
):
    app = create_app(
        settings=Settings(
            trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            fake_run_response="〔公开〕This should not run during safety handling.",
        )
    )
    prepared_bundle = write_prepared_bundle(tmp_path / "observatory.prepared-bundle.zip")
    prepared_bundle_id = add_bundle_artifact_record(app, prepared_bundle, "prepared-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 905,
                "raw_message": f"/enter world {prepared_bundle_id}",
            }
        )
        receive_action_and_ack(websocket)
        binding = client.get("/adapters/napcat/bindings").json()["items"][0]
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 906,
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
                "message_id": 907,
                "raw_message": "I open the red door.",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 908,
                "raw_message": "X-card",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 909,
                "raw_message": "复盘：红门可以有，但不要描写眼睛。",
            }
        )
        reviewed = websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 910,
                "raw_message": "倒回到开门前。",
            }
        )
        unsupported_rewind = websocket.receive_json()

    safety = app.state.floor_runtime.run_controls[binding["runId"]].safety
    assert "复盘" in reviewed["params"]["message"]
    assert "不支持倒回" in unsupported_rewind["params"]["message"]
    assert safety.active is True
    assert safety.resolution == "review"
    assert safety.review_notes == ["红门可以有，但不要描写眼睛。"]
    assert "909" not in app.state.floor_runtime.messages
    assert "910" not in app.state.floor_runtime.messages
    assert binding["runId"] not in app.state.floor_runtime.batcher.open_batches
    assert app.state.floor_runtime.outbox.pending_actions() == []


def test_napcat_skip_during_safety_pause_clears_pause_without_model_call(tmp_path):
    app = create_app(
        settings=Settings(
            trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            fake_run_response="〔公开〕This should not run during skip.",
        )
    )
    prepared_bundle = write_prepared_bundle(tmp_path / "observatory.prepared-bundle.zip")
    prepared_bundle_id = add_bundle_artifact_record(app, prepared_bundle, "prepared-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 890,
                "raw_message": f"/enter world {prepared_bundle_id}",
            }
        )
        receive_action_and_ack(websocket)
        binding = client.get("/adapters/napcat/bindings").json()["items"][0]
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 891,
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
                "message_id": 892,
                "raw_message": "I open the red door.",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 893,
                "raw_message": "X-card",
            }
        )
        websocket.receive_json()
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 894,
                "raw_message": "跳过",
            }
        )
        skipped = websocket.receive_json()

    safety = app.state.floor_runtime.run_controls[binding["runId"]].safety
    assert "跳过" in skipped["params"]["message"]
    assert safety.active is False
    assert safety.resolution == "skip"
    assert "894" not in app.state.floor_runtime.messages
    assert binding["runId"] not in app.state.floor_runtime.batcher.open_batches
    assert app.state.floor_runtime.outbox.pending_actions() == []


def test_napcat_enter_world_command_rejects_non_prepared_bundle(tmp_path):
    app = create_app(settings=Settings(trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}"))
    scenario_bundle_id = add_artifact_record(app, "scenario-bundle", bundle_status="valid")
    app.state.stage_session_service.provider = SequencedProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "select_prepared",
                            "tool": "select_prepared_bundle",
                            "artifactId": scenario_bundle_id,
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            "That artifact is not a prepared-bundle, so I cannot enter it as a world.",
        ]
    )
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 710,
                "raw_message": f"/enter world {scenario_bundle_id}",
            }
        )
        response = websocket.receive_json()

    assert response["action"] == "send_group_msg"
    assert response["params"]["group_id"] == 100
    assert "prepared-bundle" in response["params"]["message"]
    assert client.get("/adapters/napcat/bindings").json()["items"] == []
