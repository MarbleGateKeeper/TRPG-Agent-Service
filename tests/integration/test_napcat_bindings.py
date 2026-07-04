from tests.support.artifact_package_compat import (
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageSpec,
    VisibilityPolicy,
    VisibilityRule,
)
import json
from datetime import datetime, timezone
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from fastapi.testclient import TestClient
import pytest

from trpg_service.adapters.napcat.onebot_events import normalize_event
from trpg_service.api.napcat import ENTRY_ACK
from trpg_service.artifact_packages import (
    ArtifactPackageReader,
    ArtifactPackageWriter,
    AudienceContext,
    PackageStage,
)
from trpg_service.ai.providers.base import ModelResponse
from trpg_service.floor.pacing import RUN_LEAD_IN
from trpg_service.config import Settings
from trpg_service.main import create_app
from trpg_service.runners.run_context import load_run_state
from trpg_service.storage.artifact_repository import artifact_abs_path
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import add_artifact, get_artifact
from tests.unit.test_run_artifacts import base_run_state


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
        validation_status="valid" if kind.endswith("-json") else "skipped",
        validation_report=None,
        source={"type": "imported-local", "sourcePath": f"memory://{kind}"},
    )
    with session_scope(app.state.engine) as session:
        return add_artifact(session, artifact).id


def add_run_state_artifact_record(app) -> str:
    artifact_root = Path(app.state.engine.url.database).parent / "artifacts"
    artifact_root.mkdir(parents=True, exist_ok=True)
    run_state_path = artifact_root / "bound.run.json"
    run_state_path.write_text(
        json.dumps(base_run_state(), ensure_ascii=False),
        encoding="utf-8",
    )
    artifact = ArtifactRecord(
        kind="run-json",
        project_id=None,
        path=str(run_state_path),
        sha256="3" * 64,
        size_bytes=run_state_path.stat().st_size,
        validation_status="valid",
        validation_report=None,
        source={"type": "test", "sourcePath": str(run_state_path)},
    )
    with session_scope(app.state.engine) as session:
        return add_artifact(session, artifact).id


def add_bundle_artifact_record(app, bundle_path: Path, kind: str) -> str:
    with ZipFile(bundle_path, "r") as archive:
        names = set(archive.namelist())
        if "package.json" in names or "artifact.json" in names:
            artifact_manifest = ArtifactPackageReader(bundle_path).manifest().to_json_dict()
            artifact = ArtifactRecord(
                kind="artifact-package",
                project_id=None,
                path=str(bundle_path),
                sha256="6" * 64,
                size_bytes=bundle_path.stat().st_size,
                validation_status="skipped",
                validation_report=None,
                package_format_version=artifact_manifest["artifactFormatVersion"],
                package_kind=artifact_manifest["packageKind"],
                domain_type=artifact_manifest["domainType"],
                stage_produced_by=artifact_manifest["stage"]["producedBy"],
                stage_handoff_to=artifact_manifest["stage"]["handoffTo"],
                primary_member_id=artifact_manifest["primaryMemberId"],
                manifest=artifact_manifest,
                source={"type": "imported-local", "sourcePath": str(bundle_path)},
            )
            with session_scope(app.state.engine) as session:
                artifact_id = add_artifact(session, artifact).id
            if artifact_manifest["domainType"] == "prepared-session":
                script_stage_run_start(app, artifact_id)
            return artifact_id
    artifact = ArtifactRecord(
        kind=kind,
        project_id=None,
        path=str(bundle_path),
        sha256="6" * 64,
        size_bytes=bundle_path.stat().st_size,
        validation_status="skipped",
        validation_report=None,
        source={"type": "imported-local", "sourcePath": str(bundle_path)},
    )
    with session_scope(app.state.engine) as session:
        artifact_id = add_artifact(session, artifact).id
    if kind == "prepared-bundle":
        script_stage_run_start(app, artifact_id)
    return artifact_id


def artifact_file_path(app, artifact_id: str) -> Path:
    with session_scope(app.state.engine) as session:
        artifact = get_artifact(session, artifact_id)
        assert artifact is not None
        return artifact_abs_path(artifact, app.state.settings.trpg_artifact_root)


def read_run_state_artifact(app, artifact_id: str) -> dict:
    path = artifact_file_path(app, artifact_id)
    try:
        with ZipFile(path, "r") as archive:
            names = set(archive.namelist())
            if "package.json" in names or "artifact.json" in names:
                return load_run_state(path)
    except BadZipFile:
        pass
    return json.loads(path.read_text(encoding="utf-8"))


def read_run_private_log(app, artifact_id: str, seat_id: str) -> list[dict]:
    path = artifact_file_path(app, artifact_id)
    member_id = f"run.private-seat-{seat_id}.log"
    return ArtifactPackageReader(path).read_member(
        member_id,
        AudienceContext(roles=frozenset({"gm"})),
    ).json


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
    return action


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


def receive_run_public_output(websocket) -> dict:
    lead_in = websocket.receive_json()
    assert lead_in["action"] == "send_group_msg"
    assert lead_in["params"]["message"] == RUN_LEAD_IN
    return websocket.receive_json()


def assert_unbound_private_guidance(action: dict, user_id: int) -> None:
    assert action["action"] == "send_private_msg"
    assert action["params"]["user_id"] == user_id
    assert "/prepare world" in action["params"]["message"]
    assert "/enter world" in action["params"]["message"]


def receive_run_public_private_outputs(websocket) -> tuple[dict, dict]:
    public, private = receive_run_outputs(websocket, 2)
    return public, private


def receive_run_outputs(websocket, count: int) -> list[dict]:
    lead_in = websocket.receive_json()
    assert lead_in["action"] == "send_group_msg"
    assert lead_in["params"]["message"] == RUN_LEAD_IN
    return [websocket.receive_json() for _ in range(count)]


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


def package_member(
    member_id: str,
    role: str,
    path: str,
    *,
    media_type: str = "application/json",
    visibility: str = "group",
    read_priority: str = "read-first",
) -> ArtifactMember:
    return ArtifactMember(
        id=member_id,
        path=path,
        role=role,
        media_type=media_type,
        schema=None,
        sha256="",
        size_bytes=0,
        visibility=visibility,
        summary=member_id,
        read_priority=read_priority,
    )


def write_prepared_bundle(path: Path, safety: dict | None = None) -> Path:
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


def write_rule_prepared_package(path: Path, engine_text: str | None = None) -> Path:
    rule_dir = "deps/obsidian-d6@0.1.0.ruleengine"
    rule_manifest_path = f"{rule_dir}/obsidian-d6.ruleengine.json"
    rule_entry_path = f"{rule_dir}/engine.py"
    rule_doc_path = f"{rule_dir}/rules.md"
    request_schema_path = f"{rule_dir}/schemas/request.schema.json"
    result_schema_path = f"{rule_dir}/schemas/result.schema.json"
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
    }
    rule_engine = {
        "runtime": {
            "language": "python",
            "entryMemberId": "rule.obsidian.entry",
            "timeoutMs": 5000,
            "network": "deny",
            "filesystem": "package-readonly",
            "supportMemberIds": ["rule.obsidian.rules"],
        },
        "exports": {
            "resolve": {
                "requestSchemaMemberId": "rule.obsidian.request-schema",
                "resultSchemaMemberId": "rule.obsidian.result-schema",
            }
        },
        "controlledPaths": ["worldState.overlay.clocks"],
    }
    manifest = ArtifactManifest(
        artifact_format_version="1.0",
        package_kind="artifact-package",
        domain_type="prepared-session",
        schema_version="0.1",
        id="prepared.observatory.rules",
        title="Observatory Prepared Session With Rules",
        stage=PackageStage(produced_by="prepare", handoff_to="run"),
        primary_member_id="session.public",
        created_at=datetime(2026, 6, 28, tzinfo=timezone.utc),
        source={"type": "prepare-world-stage", "groupId": "100", "sessionId": "observatory"},
        capabilities={},
        dependencies=[
            {
                "role": "rule-engine",
                "package": "obsidian-d6",
                "version": "0.1.0",
                "file": rule_manifest_path,
                "members": [
                    rule_manifest_path,
                    rule_entry_path,
                    rule_doc_path,
                    request_schema_path,
                    result_schema_path,
                ],
                "ruleEngine": rule_engine,
            }
        ],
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
            package_member(
                "rule.obsidian.manifest",
                "rule-package-manifest",
                rule_manifest_path,
            ),
            package_member(
                "rule.obsidian.entry",
                "rule-entry",
                rule_entry_path,
                media_type="text/x-python",
            ),
            package_member(
                "rule.obsidian.rules",
                "rule-doc",
                rule_doc_path,
                media_type="text/markdown",
            ),
            package_member(
                "rule.obsidian.request-schema",
                "rule-schema",
                request_schema_path,
                media_type="application/schema+json",
            ),
            package_member(
                "rule.obsidian.result-schema",
                "rule-schema",
                result_schema_path,
                media_type="application/schema+json",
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
                VisibilityRule(member="rule.obsidian.*", audience="group"),
                VisibilityRule(member="rule.obsidian.*", audience="service"),
                VisibilityRule(member="rule.obsidian.*", audience="audit"),
            ],
        ),
        provenance={"producingStage": "prepare"},
        member_contents={
            "session.public": session_doc,
            "scenario.carried": scenario,
            "run.initial-public": run_state,
            "run.initial-gm": run_state,
            "validation.prepared-session": {"ok": True},
            "rule.obsidian.manifest": rule_manifest,
            "rule.obsidian.entry": engine_text
            or (
                "def resolve(request, state):\n"
                "    return {\n"
                "        'ok': True,\n"
                "        'outcome': 'clean-success',\n"
                "        'total': request.get('rollTotal'),\n"
                "        'scene': state.get('position', {}).get('scene'),\n"
                "    }\n"
            ),
            "rule.obsidian.rules": "Roll 2d6; 10+ is a clean success.",
            "rule.obsidian.request-schema": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string"},
                    "actor": {"type": "string"},
                    "stat": {"type": "string"},
                    "rollTotal": {"type": "integer"},
                },
            },
            "rule.obsidian.result-schema": {
                "type": "object",
                "properties": {
                    "ok": {"type": "boolean"},
                    "total": {"type": "integer"},
                    "outcome": {"type": "string"},
                    "scene": {"type": "string"},
                    "edits": {"type": "array"},
                    "trace": {
                        "type": "object",
                        "properties": {
                            "ruleRef": {"type": "string"},
                            "trace": {
                                "type": "object",
                                "properties": {"total": {"type": "integer"}},
                            },
                        },
                    },
                },
            },
        },
    )
    written = ArtifactPackageWriter(path.parent).write(spec, file_name=path.name)
    return written.path


def write_rule_prepared_package_with_edits(path: Path) -> Path:
    return write_rule_prepared_package(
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
    artifact_id = add_run_state_artifact_record(client.app)
    table_id = client.post("/tables", json={"name": "Bound Table"}).json()["id"]
    run_id = client.post(
        "/runs",
        json={"tableId": table_id, "preparedBundleArtifactId": artifact_id},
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
    app.state.floor_runtime.run_state_store = None
    client = TestClient(app)
    table_id, run_id = create_table_and_run(client)
    client.post(
        "/adapters/napcat/bindings",
        json={"groupId": "100", "tableId": table_id, "runId": run_id},
    )

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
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
        public = receive_run_public_output(websocket)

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

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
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
        guidance = websocket.receive_json()
        rejoined = websocket.receive_json()

    assert left["action"] == "send_group_msg"
    assert "已离开座位 s1" in left["params"]["message"]
    assert_unbound_private_guidance(guidance, 200)
    assert rejoined["params"]["message"].endswith("s1")
    assert app.state.floor_runtime.seats.binding_for_user(table_id, "200") is None
    assert app.state.floor_runtime.seats.binding_for_user(table_id, "201").seat_key == "s1"
    assert "505" not in app.state.floor_runtime.messages


def test_napcat_private_message_uses_joined_group_run_context(tmp_path):
    app = create_app(settings=Settings(trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}"))
    app.state.floor_runtime.run_state_store = None
    client = TestClient(app)
    table_id, run_id = create_table_and_run(client)
    client.post(
        "/adapters/napcat/bindings",
        json={"groupId": "100", "tableId": table_id, "runId": run_id},
    )

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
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
        public = receive_run_public_output(websocket)

    assert app.state.floor_runtime.messages["521"].table_id == table_id
    assert app.state.floor_runtime.messages["521"].run_id == run_id
    assert app.state.floor_runtime.messages["521"].seat_key == "s1"
    assert app.state.floor_runtime.messages["521"].channel == "private"
    persisted_public = client.get(f"/outbox/{public['echo']}").json()
    assert persisted_public["delivery"]["table_id"] == table_id


def test_napcat_swap_transfers_joined_seat_to_mentioned_user(tmp_path):
    app = create_app(settings=Settings(trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}"))
    app.state.floor_runtime.run_state_store = None
    client = TestClient(app)
    table_id, run_id = create_table_and_run(client)
    client.post(
        "/adapters/napcat/bindings",
        json={"groupId": "100", "tableId": table_id, "runId": run_id},
    )

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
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
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "private",
                "user_id": 200,
                "message_id": 526,
                "raw_message": "The former holder should not stay bound.",
            }
        )
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 201,
                "message_id": 5261,
                "raw_message": "/go",
            }
        )
        former_guidance = websocket.receive_json()
        assert_unbound_private_guidance(former_guidance, 200)
        receive_run_public_output(websocket)

    assert swapped["action"] == "send_group_msg"
    assert "s1" in swapped["params"]["message"]
    assert "201" in swapped["params"]["message"]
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

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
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
    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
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
    restarted_app.state.floor_runtime.run_state_store = None
    restarted_client = TestClient(restarted_app)

    with restarted_client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "private",
                "user_id": 200,
                "message_id": 531,
                "raw_message": "I keep this from the others.",
            }
        )
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 5311,
                "raw_message": "/go",
            }
        )
        receive_run_public_output(websocket)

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
    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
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
    restarted_app.state.floor_runtime.run_state_store = None
    restarted_client = TestClient(restarted_app)

    with restarted_client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "private",
                "user_id": 201,
                "message_id": 534,
                "raw_message": "I continue after reconnect.",
            }
        )
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "private",
                "user_id": 200,
                "message_id": 535,
                "raw_message": "The old holder should not continue after reconnect.",
            }
        )
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 201,
                "message_id": 5351,
                "raw_message": "/go",
            }
        )
        former_guidance = websocket.receive_json()
        assert_unbound_private_guidance(former_guidance, 200)
        receive_run_public_output(websocket)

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

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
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
    prepared_bundle = write_prepared_bundle(tmp_path / "observatory.artifact-package.zip")
    prepared_bundle_id = add_bundle_artifact_record(app, prepared_bundle, "prepared-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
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
        started = receive_stage_entry_outputs(websocket, group_id=100)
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
    assert run_artifact["kind"] == "artifact-package"
    assert run_artifact["domainType"] == "run-state"
    assert run_artifact["validationStatus"] == "valid"
    assert artifact_file_path(app, run["currentRunArtifactId"]).name.endswith(
        ".artifact-package.zip"
    )
    assert read_run_state_artifact(app, run["currentRunArtifactId"])["sessionLog"] == []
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
    prepared_bundle = write_prepared_bundle(tmp_path / "observatory.artifact-package.zip")
    prepared_bundle_id = add_bundle_artifact_record(app, prepared_bundle, "prepared-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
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
        receive_stage_entry_outputs(websocket, group_id=100)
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
        public, private = receive_run_public_private_outputs(websocket)

    updated_run = client.get(f"/runs/{binding['runId']}").json()
    next_artifact = client.get(f"/artifacts/{updated_run['currentRunArtifactId']}").json()
    next_run_state = read_run_state_artifact(app, updated_run["currentRunArtifactId"])

    assert public["params"]["message"] == "A cold bell rings."
    assert private["action"] == "send_private_msg"
    assert private["params"]["user_id"] == 200
    assert private["params"]["message"] == "Your hidden mark burns."
    assert updated_run["currentRunArtifactId"] != initial_run["currentRunArtifactId"]
    assert next_artifact["kind"] == "artifact-package"
    assert next_artifact["domainType"] == "run-state"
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
    assert read_run_private_log(app, updated_run["currentRunArtifactId"], "s1") == [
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
    prepared_bundle = write_prepared_bundle(tmp_path / "observatory.artifact-package.zip")
    prepared_bundle_id = add_bundle_artifact_record(app, prepared_bundle, "prepared-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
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
        receive_stage_entry_outputs(websocket, group_id=100)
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
        actions = receive_run_outputs(websocket, 5)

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


def test_napcat_run_turn_can_resolve_v1_embedded_rule_package(tmp_path):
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
    prepared_bundle = write_rule_prepared_package(tmp_path / "observatory.artifact-package.zip")
    prepared_bundle_id = add_bundle_artifact_record(app, prepared_bundle, "prepared-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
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
        receive_stage_entry_outputs(websocket, group_id=100)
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
        public = receive_run_public_output(websocket)

    provider = app.state.floor_runtime.provider
    assert len(provider.requests) == 2
    second_prompt = provider.requests[1].messages[1]["content"]
    assert "toolResults" in second_prompt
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
    prepared_bundle = write_rule_prepared_package_with_edits(
        tmp_path / "observatory.artifact-package.zip"
    )
    prepared_bundle_id = add_bundle_artifact_record(app, prepared_bundle, "prepared-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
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
        receive_stage_entry_outputs(websocket, group_id=100)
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
        public = receive_run_public_output(websocket)

    updated_run = client.get(f"/runs/{binding['runId']}").json()
    next_run_state = read_run_state_artifact(app, updated_run["currentRunArtifactId"])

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
            "paths": ["worldState.overlay.clocks"],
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
    prepared_bundle = write_rule_prepared_package_with_edits(
        tmp_path / "observatory.artifact-package.zip"
    )
    prepared_bundle_id = add_bundle_artifact_record(app, prepared_bundle, "prepared-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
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
        receive_stage_entry_outputs(websocket, group_id=100)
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
        public = receive_run_public_output(websocket)

    provider = app.state.floor_runtime.provider
    updated_run = client.get(f"/runs/{binding['runId']}").json()
    next_run_state = read_run_state_artifact(app, updated_run["currentRunArtifactId"])
    third_prompt = provider.requests[2].messages[1]["content"]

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
                '{"edits":[{"op":"set","path":"worldState.overlay.weather",'
                '"value":"bell-ringing"},'
                '{"op":"set","path":"position.location","value":"bell tower"}],'
                '"ruleTrace":[{"ruleRef":"bell.advance","trace":{"event":"bell"}}]}\n'
                "```"
            ),
        )
    )
    prepared_bundle = write_prepared_bundle(tmp_path / "observatory.artifact-package.zip")
    prepared_bundle_id = add_bundle_artifact_record(app, prepared_bundle, "prepared-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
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
        receive_stage_entry_outputs(websocket, group_id=100)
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
        public = receive_run_public_output(websocket)

    updated_run = client.get(f"/runs/{binding['runId']}").json()
    next_run_state = read_run_state_artifact(app, updated_run["currentRunArtifactId"])

    assert public["params"]["message"] == "The bell advances."
    assert "trpg-run-state-patch" not in public["params"]["message"]
    assert next_run_state["worldState"]["overlay"]["weather"] == "bell-ringing"
    assert next_run_state["position"]["location"] == "bell tower"
    assert next_run_state["ruleTraceLog"] == [
        {"seq": 1, "ruleRef": "bell.advance", "trace": {"event": "bell"}}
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
        tmp_path / "observatory.artifact-package.zip",
        safety={"stopSignal": "pause", "lines": ["eye injury"], "veils": []},
    )
    prepared_bundle_id = add_bundle_artifact_record(app, prepared_bundle, "prepared-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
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
        receive_stage_entry_outputs(websocket, group_id=100)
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
        public = receive_run_public_output(websocket)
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
    next_run_state = read_run_state_artifact(app, updated_run["currentRunArtifactId"])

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


def test_napcat_go_applies_allowed_patch_edits_while_ignoring_outside_runtime_paths(
    tmp_path,
):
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
    prepared_bundle = write_prepared_bundle(tmp_path / "observatory.artifact-package.zip")
    prepared_bundle_id = add_bundle_artifact_record(app, prepared_bundle, "prepared-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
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
        receive_stage_entry_outputs(websocket, group_id=100)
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
        public = receive_run_public_output(websocket)

    updated_run = client.get(f"/runs/{binding['runId']}").json()
    next_run_state = read_run_state_artifact(app, updated_run["currentRunArtifactId"])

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
    prepared_bundle = write_prepared_bundle(tmp_path / "observatory.artifact-package.zip")
    prepared_bundle_id = add_bundle_artifact_record(app, prepared_bundle, "prepared-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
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
        receive_stage_entry_outputs(websocket, group_id=100)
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
        public = receive_run_public_output(websocket)

    assert public["params"]["message"] == "Waiting for Lin."
    assert "待" not in public["params"]["message"]
    control_state = app.state.floor_runtime.run_controls[binding["runId"]]
    assert control_state.waiting_for == ["s1"]
    assert control_state.turn_finished is True
    assert control_state.phase_finished is True


def test_napcat_private_safety_signal_pauses_before_run_processing(tmp_path):
    app = create_app(
        settings=Settings(
            trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            fake_run_response="〔公开〕This response must not be requested while paused.",
        )
    )
    prepared_bundle = write_prepared_bundle(tmp_path / "observatory.artifact-package.zip")
    prepared_bundle_id = add_bundle_artifact_record(app, prepared_bundle, "prepared-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 745,
                "raw_message": f"/enter world {prepared_bundle_id}",
            }
        )
        receive_stage_entry_outputs(websocket, group_id=100)
        binding = client.get("/adapters/napcat/bindings").json()["items"][0]
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 746,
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
                "message_id": 747,
                "raw_message": "I open the red door.",
            }
        )
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "private",
                "user_id": 200,
                "message_id": 748,
                "raw_message": "X-card",
            }
        )
        paused = websocket.receive_json()
        assert paused["action"] == "send_group_msg"
        assert "暂停" in paused["params"]["message"]
        safety = app.state.floor_runtime.run_controls[binding["runId"]].safety
        assert safety.active is True
        assert safety.signal == "X-card"
        assert safety.channel == "private"
        assert "748" not in app.state.floor_runtime.messages
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 749,
                "raw_message": "/go",
            }
        )
        blocked = websocket.receive_json()

    assert blocked["action"] == "send_group_msg"
    assert "安全" in blocked["params"]["message"]
    assert "747" not in app.state.floor_runtime.messages
    assert "748" not in app.state.floor_runtime.messages
    assert app.state.floor_runtime.run_controls[binding["runId"]].safety.active is True


def test_napcat_custom_session_stop_signal_pauses_before_run_processing(tmp_path):
    app = create_app(
        settings=Settings(
            trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            fake_run_response="〔公开〕The custom stop word is treated as table input.",
        )
    )
    prepared_bundle = write_prepared_bundle(
        tmp_path / "observatory.artifact-package.zip",
        safety={"stopSignal": "brake", "lines": [], "veils": []},
    )
    prepared_bundle_id = add_bundle_artifact_record(app, prepared_bundle, "prepared-bundle")
    client = TestClient(app)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 855,
                "raw_message": f"/enter world {prepared_bundle_id}",
            }
        )
        receive_stage_entry_outputs(websocket, group_id=100)
        binding = client.get("/adapters/napcat/bindings").json()["items"][0]
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 856,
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
                "message_id": 857,
                "raw_message": "I open the red door.",
            }
        )
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 858,
                "raw_message": "brake",
            }
        )
        assert "858" not in app.state.floor_runtime.messages
        assert app.state.floor_runtime.run_controls.get(binding["runId"]) is None
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 859,
                "raw_message": "/go",
            }
        )
        paused = websocket.receive_json()

    assert paused["action"] == "send_group_msg"
    assert "安全" in paused["params"]["message"] or "暂停" in paused["params"]["message"]
    assert "The custom stop word is treated as table input." not in paused["params"]["message"]
    assert "857" not in app.state.floor_runtime.messages
    assert "858" not in app.state.floor_runtime.messages
    safety = app.state.floor_runtime.run_controls[binding["runId"]].safety
    assert safety.active is True
    assert safety.signal == "brake"
    assert safety.channel == "public"


def test_napcat_enter_world_command_rejects_non_prepared_bundle(tmp_path):
    app = create_app(settings=Settings(trpg_db_url=f"sqlite:///{tmp_path / 'api.db'}"))
    scenario_bundle_id = add_artifact_record(app, "scenario-bundle", )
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

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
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
        response = receive_stage_entry_outputs(websocket, group_id=100)

    assert response["action"] == "send_group_msg"
    assert response["params"]["group_id"] == 100
    assert "prepared-bundle" in response["params"]["message"]
    assert client.get("/adapters/napcat/bindings").json()["items"] == []
