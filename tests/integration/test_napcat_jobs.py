import json
from datetime import datetime, timezone
from pathlib import Path
from zipfile import ZipFile

from fastapi.testclient import TestClient
from sqlalchemy import inspect, text

from trpg_service.artifact_packages import (
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageSpec,
    ArtifactPackageWriter,
    PackageStage,
    VisibilityPolicy,
    VisibilityRule,
)
from trpg_service.ai.providers.base import ModelResponse
from trpg_service.config import Settings
from trpg_service.main import create_app
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import add_artifact


class SequentialProvider:
    def __init__(self, responses_by_purpose: dict[str, list[str]]):
        self.responses_by_purpose = responses_by_purpose
        self.requests = []
        self.counts: dict[str, int] = {}

    async def complete(self, request):
        self.requests.append(request)
        responses = self.responses_by_purpose[request.purpose]
        count = self.counts.get(request.purpose, 0)
        self.counts[request.purpose] = count + 1
        index = min(count, len(responses) - 1)
        return ModelResponse(text=responses[index], raw={"index": index})


def make_fake_skill_source(root: Path) -> Path:
    for stage in ("build-world", "prepare-world", "run-world"):
        skill_dir = root / "skills" / stage
        skill_dir.mkdir(parents=True, exist_ok=True)
        (skill_dir / "SKILL.md").write_text(f"{stage} profile", encoding="utf-8")
        (skill_dir / "references").mkdir()
    (root / "engine").mkdir(parents=True)
    (root / "engine" / "validate.py").write_text("import sys\nsys.exit(0)\n", encoding="utf-8")
    (root / "engine" / "bundle.py").write_text("import sys\nsys.exit(0)\n", encoding="utf-8")
    return root


def make_app(tmp_path: Path):
    return create_app(
        settings=Settings(
            trpg_db_url=f"sqlite:///{tmp_path / 'napcat.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            trpg_skill_source=make_fake_skill_source(tmp_path / "skill-source"),
            model_provider="fake",
        )
    )


def group_message(message_id: int, raw_message: str, user_id: int = 200) -> dict:
    return {
        "post_type": "message",
        "message_type": "group",
        "group_id": 100,
        "user_id": user_id,
        "message_id": message_id,
        "raw_message": raw_message,
    }


def receive_group_action(websocket) -> dict:
    for _ in range(10):
        action = websocket.receive_json()
        if action.get("action") == "send_group_msg":
            return action
    raise AssertionError("No send_group_msg action received")


def receive_stage_entry_action(websocket) -> dict:
    ack = websocket.receive_json()
    assert ack["action"] == "send_group_msg"
    lead_in = websocket.receive_json()
    assert lead_in["action"] == "send_group_msg"
    return websocket.receive_json()


def receive_stage_entry_actions(websocket, count: int) -> list[dict]:
    ack = websocket.receive_json()
    assert ack["action"] == "send_group_msg"
    lead_in = websocket.receive_json()
    assert lead_in["action"] == "send_group_msg"
    return [websocket.receive_json() for _ in range(count)]


def message_payload(request, heading: str) -> dict:
    prefix = f"{heading}\n"
    for message in request.messages:
        content = message["content"]
        if isinstance(content, str) and content.startswith(prefix):
            return json.loads(content.removeprefix(prefix))
    raise AssertionError(f"request did not contain {heading}")


def package_member(member_id: str, role: str, path: str) -> ArtifactMember:
    return ArtifactMember(
        id=member_id,
        path=path,
        role=role,
        media_type="application/json",
        schema=None,
        sha256="",
        size_bytes=0,
        visibility="group",
        summary=member_id,
        read_priority="read-first",
    )


def write_prepared_bundle(path: Path, *, with_seat: bool = True) -> Path:
    scenario = {
        "meta": {"scenarioId": "observatory", "contentMode": "authored-scenario"},
        "playerSetup": {"briefSpoilerFree": "The old observatory waits."},
    }
    character = {"id": "pc_1", "name": "Lin", "stats": {}}
    if with_seat:
        character["seatId"] = "s1"
    session_doc = {
        "meta": {"scenarioId": "observatory", "schemaVersion": "0.1"},
        "playerCharacters": [character],
        "seats": [{"seatId": "s1", "pcId": "pc_1"}] if with_seat else [],
        "selectedDifficulty": "normal",
        "selectedOptionalRules": [],
        "safety": {"stopSignal": "pause"},
    }
    run_state = {
        "meta": {"campaignId": "camp_observatory", "schemaVersion": "0.1"},
        "activeScenario": {
            "scenarioId": "observatory",
            "scenarioRef": "observatory.scn.json",
            "sessionRef": "observatory.session.json",
        },
        "worldState": {"basePins": [], "overlay": {}},
        "party": [character],
        "sessionLog": [],
        "pending": [],
        "focusMemory": [],
    }
    manifest = ArtifactManifest(
        artifact_format_version="1.0",
        package_kind="artifact-package",
        domain_type="prepared-session",
        schema_version="0.1",
        id="prepared.observatory",
        title="Observatory Prepared Session",
        stage=PackageStage(produced_by="prepare", handoff_to="run"),
        primary_member_id="session.public",
        created_at=datetime(2026, 6, 28, tzinfo=timezone.utc),
        source={"type": "prepare-world-stage", "groupId": "100", "sessionId": "observatory"},
        capabilities={},
        dependencies=[],
    )
    spec = ArtifactPackageSpec(
        manifest=manifest,
        members=[
            package_member("session.public", "session-public", "content/session-public.json"),
            package_member("scenario.carried", "scenario", "content/scenario.json"),
            package_member("run.initial-public", "run-public", "runtime/initial-public.json"),
            package_member("run.initial-gm", "run-gm", "runtime/initial-gm.json"),
            package_member(
                "validation.prepared-session",
                "validation-report",
                "audit/validation-prepared-session.json",
            ),
        ],
        ai_index={
            "readProfiles": {
                "run": {
                    "readFirst": [
                        "session.public",
                        "scenario.carried",
                        "run.initial-public",
                        "run.initial-gm",
                        "validation.prepared-session",
                    ],
                    "readOnDemand": [],
                }
            }
        },
        visibility=VisibilityPolicy(
            default="deny",
            rules=[
                VisibilityRule(member="session.public", audience="group"),
                VisibilityRule(member="scenario.carried", audience="group"),
                VisibilityRule(member="run.initial-public", audience="group"),
                VisibilityRule(member="run.initial-gm", audience="group"),
                VisibilityRule(member="run.initial-gm", audience="gm"),
                VisibilityRule(member="validation.prepared-session", audience="group"),
            ],
        ),
        provenance={"producingStage": "prepare"},
        member_contents={
            "session.public": session_doc,
            "scenario.carried": scenario,
            "run.initial-public": run_state,
            "run.initial-gm": run_state,
            "validation.prepared-session": {"ok": True},
        },
    )
    written = ArtifactPackageWriter(path.parent).write(spec, file_name=path.name)
    return written.path


def add_prepared_artifact(app, bundle_path: Path) -> str:
    with ZipFile(bundle_path, "r") as archive:
        manifest = json.loads(archive.read("artifact.json").decode("utf-8"))
    artifact = ArtifactRecord(
        kind="artifact-package",
        project_id=None,
        path=str(bundle_path),
        sha256="8" * 64,
        size_bytes=bundle_path.stat().st_size,
        schema_name=None,
        validation_status="valid",
        validation_report=None,
        bundle_status="not-bundle",
        bundle_manifest=None,
        package_format_version=manifest["artifactFormatVersion"],
        package_kind=manifest["packageKind"],
        domain_type=manifest["domainType"],
        stage_produced_by=manifest["stage"]["producedBy"],
        stage_handoff_to=manifest["stage"]["handoffTo"],
        primary_member_id=manifest["primaryMemberId"],
        manifest=manifest,
        source={
            "type": "prepare-world-stage",
            "groupId": "100",
            "prepareSeatBindings": {"200": "s1"},
        },
    )
    with session_scope(app.state.engine) as session:
        return add_artifact(session, artifact).id


def assert_no_internal_job_binding(app) -> None:
    assert "napcat_job_bindings" not in inspect(app.state.engine).get_table_names()


def test_napcat_create_world_routes_to_stage_session_without_job_scaffold(tmp_path):
    app = make_app(tmp_path)
    provider = SequentialProvider({"build-world": ["Build stage has the whole request."]})
    app.state.stage_session_service.provider = provider
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            group_message(
                800,
                "/create world I want a world of dragon clans, with conflict from blood memory.",
            )
        )
        response = websocket.receive_json()
        private_link = websocket.receive_json()

    assert response["action"] == "send_group_msg"
    assert response["params"]["group_id"] == 100
    assert response["params"]["message"] == (
        "创世织机已打开。我已把作者专属链接发到你的私聊，请从私聊进入创作台继续。"
    )
    assert "bw_" not in response["params"]["message"]
    assert private_link["action"] == "send_private_msg"
    assert "/build-workbench/" in private_link["params"]["message"]
    assert "?token=bw_" in private_link["params"]["message"]
    assert provider.requests == []
    assert_no_internal_job_binding(app)


def test_napcat_prepare_world_routes_tail_to_stage_ai_without_artifact_extraction(tmp_path):
    app = make_app(tmp_path)
    provider = SequentialProvider(
        {"prepare-world": ["Prepare stage will choose tools after reading this."]}
    )
    app.state.stage_session_service.provider = provider
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            group_message(
                810,
                "/prepare world use art_deadbeef, but first ask whether dragon self-build is allowed",
            )
        )
        response = receive_stage_entry_action(websocket)

    inbound = message_payload(provider.requests[0], "STAGE_INBOUND")
    assert response["params"]["message"] == (
        "Prepare stage will choose tools after reading this."
    )
    assert provider.requests[0].purpose == "prepare-world"
    assert inbound["text"] == (
        "use art_deadbeef, but first ask whether dragon self-build is allowed"
    )
    assert_no_internal_job_binding(app)


def test_napcat_stage_session_actions_are_persisted_to_outbox(tmp_path):
    app = make_app(tmp_path)
    provider = SequentialProvider(
        {
            "prepare-world": [
                json.dumps(
                    {
                        "deliveries": [
                            {
                                "audience": "public",
                                "text": "The lobby opens.",
                            },
                            {
                                "audience": "private",
                                "userId": "100201",
                                "text": "Your private safety note is recorded.",
                            },
                        ]
                    }
                )
            ]
        }
    )
    app.state.stage_session_service.provider = provider
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(group_message(812, "/prepare world open a lobby"))
        public, private = receive_stage_entry_actions(websocket, 2)
        outbox_items = client.get("/outbox").json()["items"]
        websocket.send_json({"retcode": 0, "echo": public["echo"]})

    assert public["action"] == "send_group_msg"
    assert public["echo"]
    assert private["action"] == "send_private_msg"
    assert private["echo"]
    assert {item["id"] for item in outbox_items} == {
        public["echo"],
        private["echo"],
    }
    actions_by_id = {item["id"]: item["action"] for item in outbox_items}
    assert actions_by_id[public["echo"]]["action"] == "send_group_msg"
    assert actions_by_id[public["echo"]]["echo"] == public["echo"]
    assert actions_by_id[private["echo"]]["action"] == "send_private_msg"
    assert actions_by_id[private["echo"]]["echo"] == private["echo"]
    persisted_public = client.get(f"/outbox/{public['echo']}").json()
    assert persisted_public["status"] == "sent"
    assert persisted_public["response"] == {"retcode": 0, "echo": public["echo"]}


def test_napcat_replays_pending_stage_session_action_after_restart(tmp_path):
    db_url = f"sqlite:///{tmp_path / 'napcat-stage-outbox.db'}"
    app = create_app(
        settings=Settings(
            trpg_db_url=db_url,
            trpg_artifact_root=tmp_path / "artifacts",
            trpg_skill_source=make_fake_skill_source(tmp_path / "skill-source"),
            model_provider="fake",
        )
    )
    provider = SequentialProvider(
        {
            "prepare-world": [
                json.dumps(
                    {
                        "deliveries": [
                            {
                                "audience": "public",
                                "text": "The lobby opens.",
                            },
                            {
                                "audience": "private",
                                "userId": "100201",
                                "text": "Your private note is pending.",
                            },
                        ]
                    }
                )
            ]
        }
    )
    app.state.stage_session_service.provider = provider
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(group_message(813, "/prepare world open a lobby"))
        public, private = receive_stage_entry_actions(websocket, 2)
        websocket.send_json({"retcode": 0, "echo": public["echo"]})

    restarted_app = create_app(
        settings=Settings(
            trpg_db_url=db_url,
            trpg_artifact_root=tmp_path / "artifacts",
            trpg_skill_source=make_fake_skill_source(tmp_path / "skill-source-restarted"),
            model_provider="fake",
        )
    )
    restarted_client = TestClient(restarted_app)

    with restarted_client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json({"post_type": "meta_event", "meta_event_type": "lifecycle"})
        replayed = websocket.receive_json()

    assert replayed == private
    assert replayed["echo"] == private["echo"]
    assert replayed["action"] == "send_private_msg"
    statuses = {
        item["id"]: item["status"]
        for item in restarted_client.get("/outbox").json()["items"]
    }
    assert statuses[public["echo"]] == "sent"
    assert statuses[private["echo"]] == "pending"


def test_napcat_non_entry_slash_commands_are_ignored(tmp_path):
    app = make_app(tmp_path)
    provider = SequentialProvider({"build-world": ["should not be called"]})
    app.state.stage_session_service.provider = provider
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(group_message(820, "/trpg build draft old fixed command"))
        websocket.send_json(group_message(821, "/not-a-stage-command keeper"))

    assert provider.requests == []
    assert_no_internal_job_binding(app)


def test_napcat_missing_message_id_uses_unique_uuid_fallback(tmp_path):
    app = make_app(tmp_path)
    provider = SequentialProvider(
        {"prepare-world": ["first missing id processed", "second missing id processed"]}
    )
    app.state.stage_session_service.provider = provider
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        first = group_message(830, "/prepare world first")
        second = group_message(831, "/prepare world second")
        first.pop("message_id")
        second.pop("message_id")
        websocket.send_json(first)
        first_action = receive_stage_entry_action(websocket)
        websocket.send_json(second)
        second_action = receive_stage_entry_action(websocket)

    assert first_action["params"]["message"] == "first missing id processed"
    assert second_action["params"]["message"] == "second missing id processed"
    records = app.state.inbound_queue.pending_for_conversation("napcat:group:100")
    assert len(records) == 0
    with session_scope(app.state.engine) as session:
        message_ids = [
            row[0]
            for row in session.execute(
                text("SELECT message_id FROM inbound_queue ORDER BY rowid")
            )
        ]
    assert len(message_ids) == 2
    assert len(set(message_ids)) == 2
    assert all(message_id.startswith("no_id_") for message_id in message_ids)
    assert all(len(message_id) == len("no_id_") + 32 for message_id in message_ids)


def test_napcat_stage_session_can_start_run_and_process_group_turn(tmp_path):
    app = make_app(tmp_path)
    prepared_path = write_prepared_bundle(tmp_path / "observatory.artifact-package.zip")
    prepared_id = add_prepared_artifact(app, prepared_path)
    provider = SequentialProvider(
        {
            "run-world": [
                json.dumps(
                    {
                        "toolRequests": [
                            {
                                "id": "select_1",
                                "tool": "select_prepared_bundle",
                                "artifactId": prepared_id,
                            },
                            {
                                "id": "start_1",
                                "tool": "start_run_from_prepared_bundle",
                            },
                        ]
                    }
                ),
                "The observatory doors open.",
            ],
            "run": [
                json.dumps(
                    {
                        "deliveries": [
                            {"audience": "public", "text": "The lens answers from the rain."},
                            {
                                "audience": "private",
                                "seatKeys": ["s1"],
                                "text": "Only Lin hears the glass hum.",
                            },
                        ]
                    }
                )
            ],
        }
    )
    app.state.stage_session_service.provider = provider
    app.state.floor_runtime.provider = provider
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            group_message(
                830,
                f"/enter world Use {prepared_id} and open on the observatory door.",
            )
        )
        opened = receive_stage_entry_action(websocket)
        websocket.send_json(group_message(831, "I inspect the cracked lens."))
        websocket.send_json(group_message(832, "/go"))
        lead_in = websocket.receive_json()
        assert lead_in["action"] == "send_group_msg"
        public = websocket.receive_json()
        private = websocket.receive_json()

    binding = client.get("/adapters/napcat/bindings").json()["items"][0]
    run_request = [request for request in provider.requests if request.purpose == "run"][0]
    runtime_context = json.loads(run_request.messages[1]["content"])["runtimeContext"]

    assert opened["params"]["message"] == "The observatory doors open."
    assert public["action"] == "send_group_msg"
    assert public["params"]["message"] == "The lens answers from the rain."
    assert private["action"] == "send_private_msg"
    assert private["params"] == {
        "user_id": 200,
        "message": "Only Lin hears the glass hum.",
    }
    assert binding["groupId"] == "100"
    assert runtime_context["runStateView"]["messages"] == [
        {"seat": "s1", "channel": "public", "text": "I inspect the cracked lens."}
    ]
