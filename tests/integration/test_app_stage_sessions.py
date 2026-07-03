import json
from datetime import datetime, timezone
from pathlib import Path
from zipfile import ZipFile

from fastapi.testclient import TestClient
from sqlalchemy import inspect

from trpg_service.artifact_packages import (
    ARTIFACT_FORMAT_VERSION,
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageReader,
    ArtifactPackageSpec,
    ArtifactPackageWriter,
    PackageStage,
    VisibilityPolicy,
    VisibilityRule,
)
from trpg_service.api.napcat import ENTRY_ACK
from trpg_service.ai.providers.base import ModelResponse
from trpg_service.floor.pacing import RUN_LEAD_IN
from trpg_service.config import Settings
from trpg_service.main import create_app
from trpg_service.runners.run_context import load_run_state
from trpg_service.stage_sessions.build_bundle_tools import StageBuildBundleTools
from trpg_service.stage_sessions.build_ledger_tools import StageBuildLedgerTools
from trpg_service.stage_sessions.build_tools import StageBuildTools
from trpg_service.stage_sessions.prepare_bundle_tools import StagePrepareBundleTools
from trpg_service.storage.artifact_repository import artifact_abs_path
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import (
    add_artifact,
    get_artifact,
    get_or_create_stage_session,
    list_stage_session_events,
)


class SequentialProvider:
    def __init__(self, responses: list[str]):
        self.responses = responses
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        index = min(len(self.requests) - 1, len(self.responses) - 1)
        return ModelResponse(text=self.responses[index], raw={"index": index})


class PurposeSequencedProvider:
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


class BridgeResult:
    def __init__(self, ok: bool = True):
        self.ok = ok
        self.stdout = "ok" if ok else "failed"
        self.stderr = "" if ok else "failed"
        self.returncode = 0 if ok else 1
        self.command = ["test-bridge"]


class JsonPayloadValidationBridge:
    def validate_json_payload(self, payload: dict, schema: str) -> dict:
        return {"ok": True, "schema": schema, "errors": []}


class AlwaysOkValidationBridge:
    def validate(self, artifact_path: Path, schema=None):
        return BridgeResult(ok=True)


class AlwaysOkBundleBridge:
    def verify(self, bundle_path: Path):
        return BridgeResult(ok=True)


def make_app(tmp_path: Path):
    return create_app(
        settings=Settings(
            trpg_db_url=f"sqlite:///{tmp_path / 'app-stage.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            model_provider="fake",
        )
    )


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


def receive_run_stage_and_public_outputs(websocket) -> tuple[dict, dict]:
    opened = receive_stage_entry_outputs(websocket, group_id=100)
    lead_in = websocket.receive_json()
    assert lead_in["action"] == "send_group_msg"
    assert lead_in["params"]["message"] == RUN_LEAD_IN
    public = websocket.receive_json()
    return opened, public


def install_lightweight_build_stage_tools(app, artifact_root: Path) -> None:
    build_tools = StageBuildTools(validation_bridge=JsonPayloadValidationBridge())
    build_bundle_tools = StageBuildBundleTools(
        engine=app.state.engine,
        artifact_root=artifact_root,
        validation_bridge=AlwaysOkValidationBridge(),
        bundle_bridge=AlwaysOkBundleBridge(),
    )
    app.state.stage_session_service.tool_handlers.update(build_tools.tool_handlers())
    app.state.stage_session_service.tool_handlers.update(
        build_bundle_tools.tool_handlers()
    )
    app.state.stage_session_service.tool_handlers.update(
        StageBuildLedgerTools().tool_handlers()
    )


def test_create_app_does_not_mount_legacy_group_job_scaffold(tmp_path):
    app = make_app(tmp_path)
    client = TestClient(app)

    assert not hasattr(app.state, "group_job_manager")
    assert not hasattr(app.state.floor_runtime, "group_job_manager")
    assert client.post("/jobs/build-world", json={"input": {"brief": "old"}}).status_code == 404
    assert {
        "jobs",
        "job_events",
        "napcat_job_bindings",
    }.isdisjoint(inspect(app.state.engine).get_table_names())


def make_skill_source(root: Path) -> Path:
    for stage in ("build-world", "prepare-world", "run-world"):
        skill_dir = root / "skills" / stage
        skill_dir.mkdir(parents=True, exist_ok=True)
        (skill_dir / "SKILL.md").write_text(
            f"{stage} app profile",
            encoding="utf-8",
        )
        (skill_dir / "references").mkdir()
    (
        root
        / "skills"
        / "build-world"
        / "references"
        / "worldgen-protocol.md"
    ).write_text("build-world app worldgen reference", encoding="utf-8")
    (
        root
        / "skills"
        / "build-world"
        / "references"
        / "canon-fidelity.md"
    ).write_text("build-world app canon reference", encoding="utf-8")
    (
        root
        / "skills"
        / "prepare-world"
        / "references"
        / "session-zero.md"
    ).write_text("prepare-world app session reference", encoding="utf-8")
    (
        root
        / "skills"
        / "run-world"
        / "references"
        / "session-state.md"
    ).write_text("run-world app session-state reference", encoding="utf-8")
    return root


def make_app_with_skill_source(tmp_path: Path):
    return create_app(
        settings=Settings(
            trpg_db_url=f"sqlite:///{tmp_path / 'app-stage.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            trpg_skill_source=make_skill_source(tmp_path / "skill-source"),
            model_provider="fake",
        )
    )


def add_scenario_artifact(app) -> str:
    scenario = {
        "meta": {"scenarioId": "dragon-gate", "schemaVersion": "0.1"},
        "playerSetup": {"briefSpoilerFree": "The dragon gate waits."},
    }
    package_path = (
        app.state.settings.trpg_artifact_root
        / "fixtures"
        / "dragon-gate.artifact-package.zip"
    )
    package_path.parent.mkdir(parents=True, exist_ok=True)
    manifest = ArtifactManifest(
        artifact_format_version="1.0",
        package_kind="artifact-package",
        domain_type="scenario",
        schema_version="0.1",
        id="scenario.dragon-gate",
        title="Dragon Gate",
        stage=PackageStage(produced_by="build", handoff_to="prepare"),
        primary_member_id="scenario.main",
        created_at=datetime(2026, 6, 28, tzinfo=timezone.utc),
        source={"type": "build-world-stage", "groupId": "100"},
        capabilities={"canPrepare": True},
        dependencies=[],
    )
    spec = ArtifactPackageSpec(
        manifest=manifest,
        members=[
            package_member("scenario.main", "scenario", "content/scenario.json"),
            package_member("scenario.lobby", "scenario-lobby", "content/lobby.json"),
            package_member(
                "scenario.player-setup",
                "scenario-player-setup",
                "content/player-setup.json",
            ),
            package_member(
                "validation.scenario",
                "validation-report",
                "audit/validation-scenario.json",
            ),
        ],
        ai_index={
            "readProfiles": {
                "prepare": {
                    "readFirst": [
                        "scenario.main",
                        "scenario.lobby",
                        "scenario.player-setup",
                        "validation.scenario",
                    ],
                    "readOnDemand": [],
                }
            }
        },
        visibility=VisibilityPolicy(
            default="deny",
            rules=[
                VisibilityRule(member="scenario.main", audience="group"),
                VisibilityRule(member="scenario.lobby", audience="group"),
                VisibilityRule(member="scenario.player-setup", audience="group"),
                VisibilityRule(member="validation.scenario", audience="group"),
            ],
        ),
        provenance={"producingStage": "build"},
        member_contents={
            "scenario.main": scenario,
            "scenario.lobby": {"scenarioId": "dragon-gate"},
            "scenario.player-setup": scenario["playerSetup"],
            "validation.scenario": {"ok": True},
        },
    )
    written = ArtifactPackageWriter(package_path.parent).write(
        spec,
        file_name=package_path.name,
    )
    manifest_json = manifest.to_json_dict()
    artifact = ArtifactRecord(
        kind="artifact-package",
        project_id=None,
        path=str(written.path),
        sha256="9" * 64,
        size_bytes=written.path.stat().st_size,
        schema_name=None,
        validation_status="skipped",
        validation_report=None,
        bundle_status="not-bundle",
        bundle_manifest=None,
        package_format_version=manifest_json["artifactFormatVersion"],
        package_kind=manifest_json["packageKind"],
        domain_type=manifest_json["domainType"],
        stage_produced_by=manifest_json["stage"]["producedBy"],
        stage_handoff_to=manifest_json["stage"]["handoffTo"],
        primary_member_id=manifest_json["primaryMemberId"],
        manifest=manifest_json,
        source={"type": "build-world-stage", "groupId": "100"},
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


def package_member(
    member_id: str,
    role: str,
    path: str,
    *,
    visibility: str = "group",
    read_priority: str = "read-first",
) -> ArtifactMember:
    return ArtifactMember(
        id=member_id,
        path=path,
        role=role,
        media_type="application/json",
        schema=None,
        sha256="",
        size_bytes=0,
        visibility=visibility,
        summary=member_id,
        read_priority=read_priority,
    )


def write_prepared_bundle(path: Path) -> Path:
    scenario = {
        "meta": {"scenarioId": "storm-gate", "contentMode": "authored-scenario"},
        "playerSetup": {"briefSpoilerFree": "The storm gate waits."},
        "scenes": [
            {"id": "scene_gate", "title": "Storm Gate"},
            {"id": "scene_tower", "title": "Signal Tower"},
        ],
    }
    session_doc = {
        "meta": {"scenarioId": "storm-gate", "schemaVersion": "0.1"},
        "playerCharacters": [{"id": "pc_1", "name": "Lin", "stats": {}}],
        "selectedDifficulty": "normal",
        "selectedOptionalRules": [],
        "safety": {"stopSignal": "pause"},
    }
    run_state = {
        "meta": {"campaignId": "camp_storm-gate", "schemaVersion": "0.1"},
        "activeScenario": {
            "scenarioId": "storm-gate",
            "scenarioRef": "storm-gate.scn.json",
            "sessionRef": "storm-gate.session.json",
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
        id="prepared.storm-gate",
        title="Storm Gate Prepared Session",
        stage=PackageStage(produced_by="prepare", handoff_to="run"),
        primary_member_id="session.public",
        created_at=datetime(2026, 6, 28, tzinfo=timezone.utc),
        source={"type": "prepare-world-stage", "groupId": "100", "sessionId": "storm-gate"},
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


def stage_build_playable_scenario() -> dict:
    return {
        "meta": {
            "scenarioId": "dragon-gate",
            "schemaVersion": "0.1",
            "contentMode": "authored-scenario",
        },
        "hardConstraints": ["The gate vote must happen tonight."],
        "arc": {"summary": "Decide whether the dragon gate opens."},
        "defaultTimeline": [],
        "endingConditions": ["The gate's fate is decided."],
        "playerSetup": {
            "briefSpoilerFree": "A dragon gate waits under a public vote.",
            "partySize": {
                "min": 1,
                "max": 3,
                "supportsSolo": True,
                "supportsMulti": True,
            },
            "castingOptions": [
                {
                    "id": "envoy",
                    "kind": "self-build",
                    "descriptionSpoilerFree": "An envoy with standing before the gate.",
                    "characterCreation": {
                        "hardRequirements": [
                            "Must have a reason to address the gate council."
                        ],
                    },
                    "entryRefs": ["petition"],
                    "strongStartRef": "summons",
                }
            ],
        },
        "accessPoints": [
            {
                "id": "petition",
                "where": "council-door",
                "bendsToward": "Challenge the gate vote.",
                "appliesToCasting": ["envoy"],
            }
        ],
        "strongStart": [
            {
                "id": "summons",
                "scene": "The council doors open before the last vote.",
                "appliesToCasting": ["envoy"],
            }
        ],
        "difficultyPresets": [
            {"id": "normal", "experienceNote": "Political pressure stays fair."}
        ],
        "statSchema": {
            "dimensions": [{"id": "fire", "name": "Fire"}],
        },
    }


def assert_v2_package_payload(
    payload: dict,
    *,
    domain_type: str,
    produced_by: str,
    handoff_to: str,
    primary_member_id: str,
) -> None:
    assert payload["kind"] == "artifact-package"
    assert payload["domainType"] == domain_type
    assert payload["packageFormatVersion"] == ARTIFACT_FORMAT_VERSION
    assert payload["packageKind"] == "artifact-package"
    assert payload["stageProducedBy"] == produced_by
    assert payload["stageHandoffTo"] == handoff_to
    assert payload["primaryMemberId"] == primary_member_id
    assert payload["manifest"]["artifactFormatVersion"] == ARTIFACT_FORMAT_VERSION
    assert payload["manifest"]["packageKind"] == "artifact-package"
    assert payload["manifest"]["domainType"] == domain_type
    assert payload["manifest"]["stage"] == {
        "producedBy": produced_by,
        "handoffTo": handoff_to,
    }
    assert payload["manifest"]["primaryMemberId"] == primary_member_id
    assert "path" not in payload


def ready_build_stage_workspace(scenario: dict) -> dict:
    draft_id = "draft_scn_1"
    confirmation = {
        "status": "accepted",
        "summary": "Confirmed.",
        "sourceEventIds": ["evt_confirm"],
        "appliesToDraftId": draft_id,
        "appliesToDraftVersion": 1,
    }
    return {
        "draftVersions": [
            {
                "id": draft_id,
                "draftType": "scenario",
                "version": 1,
                "title": "Dragon Gate",
                "content": scenario,
                "sourceEventIds": ["evt_draft"],
                "validation": {"ok": True},
            }
        ],
        "buildWorkspace": {
            "confirmationLedgers": {
                "scenario": {
                    "productType": "scenario",
                    "milestones": {
                        milestone: dict(confirmation)
                        for milestone in (
                            "scope_budget",
                            "diverse_skeleton",
                            "default_timeline",
                            "beats_details_sea",
                            "player_packaging",
                        )
                    },
                    "requiredConfirmations": [
                        dict(confirmation, kind="difficulty-presets"),
                        dict(confirmation, kind="rules-full-mechanics"),
                    ],
                    "clearanceItems": [],
                }
            },
            "canonFidelityReports": {
                "scenario": [
                    {
                        "draftId": draft_id,
                        "draftVersion": 1,
                        "status": "passed",
                        "issues": [],
                    }
                ]
            },
        },
    }


def prepared_stage_workspace(source_artifact_id: str) -> dict:
    session_doc = {
        "meta": {"scenarioId": "dragon-gate", "schemaVersion": "0.1"},
        "playerCharacters": [{"id": "pc_1", "name": "Lin", "stats": {}}],
        "selectedDifficulty": "normal",
        "selectedOptionalRules": [],
        "safety": {
            "stopSignal": "pause",
            "perPlayer": [
                {
                    "seat": "s1",
                    "lines": ["memory erasure"],
                }
            ],
        },
    }
    return {
        "prepareWorkspace": {
            "sourceScenario": {"artifactId": source_artifact_id},
            "playerCharacterDrafts": [
                {
                    "pcId": "pc_1",
                    "character": {"id": "pc_1", "name": "Lin", "stats": {}},
                    "reviewStatus": "confirmed",
                    "confirmation": {
                        "summary": "Lin is confirmed.",
                        "sourceEventIds": ["evt_pc"],
                    },
                }
            ],
            "seatDrafts": [{"seatId": "s1", "pcId": "pc_1"}],
            "tableChoices": {
                "selectedDifficulty": "normal",
                "selectedOptionalRules": [],
            },
            "safetyDraft": {
                "stopSignal": "pause",
                "privateTerms": [
                    {
                        "seat": "s1",
                        "lines": ["memory erasure"],
                        "sourceEventIds": ["evt_private_safety"],
                    }
                ],
            },
            "confirmationLedger": {
                "playerCharacters": [
                    {
                        "pcId": "pc_1",
                        "summary": "Lin is confirmed.",
                        "sourceEventIds": ["evt_pc"],
                    }
                ],
                "table": {
                    "summary": "Table setup is confirmed.",
                    "sourceEventIds": ["evt_table"],
                },
            },
        },
        "draftVersions": [
            {
                "id": "draft_session_1",
                "draftType": "session",
                "version": 1,
                "title": "Dragon Gate Table",
                "content": session_doc,
                "sourceEventIds": ["evt_session"],
            }
        ],
    }


def test_seal_scenario_bundle_returns_v1_package_metadata(tmp_path):
    app = make_app(tmp_path)
    tools = StageBuildBundleTools(
        engine=app.state.engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=AlwaysOkValidationBridge(),
        bundle_bridge=AlwaysOkBundleBridge(),
    )
    workspace = ready_build_stage_workspace(stage_build_playable_scenario())

    result = tools.seal_scenario_bundle(
        {"draftId": "draft_scn_1", "bundleId": "dragon-gate", "sealId": "seal-scn"},
        workspace,
    )

    assert result["ok"] is True
    assert_v2_package_payload(
        result["scenarioBundle"],
        domain_type="scenario",
        produced_by="build",
        handoff_to="prepare",
        primary_member_id="scenario.main",
    )
    assert result["scenarioBundle"]["manifest"]["id"] == "dragon-gate"
    assert str(tmp_path) not in json.dumps(result["scenarioBundle"])


def test_seal_prepared_bundle_returns_v1_package_metadata(tmp_path):
    app = make_app(tmp_path)
    source_artifact_id = add_scenario_artifact(app)
    tools = StagePrepareBundleTools(
        engine=app.state.engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=AlwaysOkValidationBridge(),
        bundle_bridge=AlwaysOkBundleBridge(),
    )
    workspace = prepared_stage_workspace(source_artifact_id)

    result = tools.seal_prepared_bundle(
        {"draftId": "draft_session_1", "bundleId": "dragon-table", "sealId": "seal-prep"},
        workspace,
    )

    assert result["ok"] is True
    assert_v2_package_payload(
        result["preparedBundle"],
        domain_type="prepared-session",
        produced_by="prepare",
        handoff_to="run",
        primary_member_id="session.public",
    )
    assert result["preparedBundle"]["sourceArtifactId"] == source_artifact_id
    assert result["preparedBundle"]["manifest"]["id"] == "dragon-table.prepared-session"
    assert str(tmp_path) not in json.dumps(result["preparedBundle"])


def add_real_prepared_artifact(app, bundle_path: Path) -> str:
    manifest = ArtifactPackageReader(bundle_path).manifest().to_json_dict()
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
        source={"type": "prepare-world-stage", "groupId": "100"},
    )
    with session_scope(app.state.engine) as session:
        return add_artifact(session, artifact).id


def add_real_prepared_artifact_with_seat_binding(app, bundle_path: Path) -> str:
    manifest = ArtifactPackageReader(bundle_path).manifest().to_json_dict()
    artifact = ArtifactRecord(
        kind="artifact-package",
        project_id=None,
        path=str(bundle_path),
        sha256="a" * 64,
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


def group_message(message_id: int, text: str) -> dict:
    return {
        "post_type": "message",
        "message_type": "group",
        "group_id": 100,
        "user_id": 200,
        "message_id": message_id,
        "raw_message": text,
    }


def message_payload(request, heading: str) -> dict:
    prefix = f"{heading}\n"
    for message in request.messages:
        content = message["content"]
        if isinstance(content, str) and content.startswith(prefix):
            return json.loads(content.removeprefix(prefix))
    raise AssertionError(f"request did not contain {heading}")


def test_app_prepare_world_uses_stage_session_service_not_internal_job_scaffold(tmp_path):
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
    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            group_message(
                1,
                f"/prepare world Use the dragon world with id {scenario_id}.",
            )
        )
        response = receive_stage_entry_outputs(websocket, group_id=100)

    assert response["action"] == "send_group_msg"
    assert response["params"]["message"] == (
        "The lobby door opens. Tell me who you want to be in this world."
    )
    with session_scope(app.state.engine) as session:
        scenario_artifact = get_artifact(session, scenario_id)
        assert scenario_artifact is not None
        scenario_path = scenario_artifact.path
    assert app.state.stage_session_service.workspace["prepareWorkspace"][
        "sourceScenario"
    ] == {
        "artifactId": scenario_id,
        "scenarioId": "scenario.dragon-gate",
        "path": scenario_path,
    }
    first_request = provider.requests[0]
    first_inbound = message_payload(first_request, "STAGE_INBOUND")

    assert first_request.purpose == "prepare-world"
    assert first_inbound["text"] == f"Use the dragon world with id {scenario_id}."
    assert scenario_id in first_inbound["text"]


def obsolete_app_build_world_stage_ai_can_save_validate_and_seal_scenario_bundle(
    tmp_path,
):
    app = make_app(tmp_path)
    install_lightweight_build_stage_tools(app, tmp_path / "artifacts")
    app.state.stage_session_service.max_tool_rounds = 4
    scenario = stage_build_playable_scenario()
    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "save_1",
                            "tool": "save_scenario_draft",
                            "draftId": "draft_scn_1",
                            "title": "Dragon Gate",
                            "scenario": scenario,
                        },
                        {
                            "id": "validate_1",
                            "tool": "validate_scenario_draft",
                            "draftId": "draft_scn_1",
                        },
                        {
                            "id": "confirm_scope",
                            "tool": "record_build_confirmation",
                            "category": "milestone",
                            "kind": "scope_budget",
                            "status": "confirmed",
                            "summary": "Author accepted the scope and budget.",
                            "draftId": "draft_scn_1",
                            "sourceEventIds": ["41"],
                        },
                    ]
                },
                ensure_ascii=False,
            ),
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "confirm_skeleton",
                            "tool": "record_build_confirmation",
                            "category": "milestone",
                            "kind": "diverse_skeleton",
                            "status": "confirmed",
                            "summary": "Author accepted the scenario skeleton.",
                            "draftId": "draft_scn_1",
                            "sourceEventIds": ["41"],
                        },
                        {
                            "id": "confirm_timeline",
                            "tool": "record_build_confirmation",
                            "category": "milestone",
                            "kind": "default_timeline",
                            "status": "confirmed",
                            "summary": "Author accepted the default timeline.",
                            "draftId": "draft_scn_1",
                            "sourceEventIds": ["41"],
                        },
                        {
                            "id": "confirm_beats",
                            "tool": "record_build_confirmation",
                            "category": "milestone",
                            "kind": "beats_details_sea",
                            "status": "confirmed",
                            "summary": "Author accepted the beats and details.",
                            "draftId": "draft_scn_1",
                            "sourceEventIds": ["41"],
                        },
                    ]
                },
                ensure_ascii=False,
            ),
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "confirm_packaging",
                            "tool": "record_build_confirmation",
                            "category": "milestone",
                            "kind": "player_packaging",
                            "status": "confirmed",
                            "summary": "Author accepted the player-facing packaging.",
                            "draftId": "draft_scn_1",
                            "sourceEventIds": ["41"],
                        },
                        {
                            "id": "confirm_difficulty",
                            "tool": "record_build_confirmation",
                            "category": "required",
                            "kind": "difficulty-presets",
                            "status": "confirmed",
                            "summary": "Author accepted the difficulty presets.",
                            "draftId": "draft_scn_1",
                            "sourceEventIds": ["41"],
                        },
                        {
                            "id": "confirm_rules",
                            "tool": "record_build_confirmation",
                            "category": "required",
                            "kind": "rules-full-mechanics",
                            "status": "not-applicable",
                            "summary": "No custom rule package applies to this scenario.",
                            "draftId": "draft_scn_1",
                            "sourceEventIds": ["41"],
                        },
                    ]
                },
                ensure_ascii=False,
            ),
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "canon_audit",
                            "tool": "record_canon_fidelity_report",
                            "productType": "scenario",
                            "draftId": "draft_scn_1",
                            "status": "passed",
                            "summary": "Core facts checked against author request and draft.",
                            "sourceEventIds": ["41"],
                            "checks": {
                                "coreFactsChecklist": "passed",
                                "sourceRecall": "passed",
                                "claimPrecision": "passed",
                                "generatedConfirmedBasis": "passed",
                                "pendingReview": "passed",
                            },
                            "issues": [],
                        },
                        {
                            "id": "seal_1",
                            "tool": "seal_scenario_bundle",
                            "draftId": "draft_scn_1",
                            "bundleId": "dragon-gate",
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            "Dragon Gate has been sealed for prepare-world.",
        ]
    )
    app.state.stage_session_service.provider = provider

    client = TestClient(app)
    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            group_message(
                41,
                "/create world Build an all-dragon political gate scenario.",
            )
        )
        response = receive_stage_entry_outputs(websocket, group_id=100)

    with session_scope(app.state.engine) as session:
        records = list(
            session.query(ArtifactRecord)
            .filter(ArtifactRecord.kind == "scenario-bundle")
            .all()
        )
        artifacts = [
            {
                "bundle_manifest": artifact.bundle_manifest,
                "bundle_status": artifact.bundle_status,
                "id": artifact.id,
                "path": artifact.path,
                "validation_status": artifact.validation_status,
            }
            for artifact in records
        ]

    workspace = app.state.stage_session_service.workspace
    artifact = artifacts[0]
    bundle_path = Path(artifact["path"])
    with ZipFile(bundle_path, "r") as archive:
        manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        sealed_scenario = json.loads(
            archive.read("dragon-gate.scn.json").decode("utf-8")
        )

    first_inbound = message_payload(provider.requests[0], "STAGE_INBOUND")
    tool_result_prompt = provider.requests[4].messages[-1]["content"]

    assert response["action"] == "send_group_msg"
    assert response["params"]["message"] == (
        "Dragon Gate has been sealed for prepare-world."
    )
    assert [request.purpose for request in provider.requests] == [
        "build-world",
        "build-world",
        "build-world",
        "build-world",
        "build-world",
    ]
    assert first_inbound["text"] == "Build an all-dragon political gate scenario."
    assert len(artifacts) == 1
    assert artifact["validation_status"] == "valid"
    assert artifact["bundle_status"] == "valid"
    assert manifest["bundleType"] == "scenario"
    assert manifest["primary"] == {"role": "scenario", "file": "dragon-gate.scn.json"}
    assert sealed_scenario == scenario
    assert workspace["buildWorkspace"]["sealedScenarioBundle"]["artifactId"] == (
        artifact["id"]
    )
    assert workspace["draftVersions"][0]["validation"]["readiness"]["ok"] is True
    assert "seal_scenario_bundle" in tool_result_prompt
    assert artifact["path"] not in tool_result_prompt


def test_app_prepare_world_stage_ai_can_save_table_choices_and_safety(tmp_path):
    app = make_app(tmp_path)
    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "choices_1",
                            "tool": "save_table_choices",
                            "selectedDifficulty": "normal",
                            "selectedOptionalRules": ["sky-duels"],
                        },
                        {
                            "id": "safety_1",
                            "tool": "save_safety_draft",
                            "stopSignal": "pause",
                            "lines": ["eye injury"],
                            "veils": ["romance"],
                        },
                    ]
                },
                ensure_ascii=False,
            ),
            "Table tone and safety are noted.",
        ]
    )
    app.state.stage_session_service.provider = provider

    client = TestClient(app)
    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            group_message(
                11,
                "/prepare world Difficulty normal, add sky duels, pause means stop.",
            )
        )
        response = receive_stage_entry_outputs(websocket, group_id=100)

    assert response["params"]["message"] == "Table tone and safety are noted."
    assert app.state.stage_session_service.workspace["prepareWorkspace"][
        "tableChoices"
    ] == {
        "selectedDifficulty": "normal",
        "selectedOptionalRules": ["sky-duels"],
        "sourceEventIds": [],
    }
    assert app.state.stage_session_service.workspace["prepareWorkspace"][
        "safetyDraft"
    ] == {
        "stopSignal": "pause",
        "lines": ["eye injury"],
        "veils": ["romance"],
        "sourceEventIds": ["11"],
    }


def test_app_stage_session_structured_delivery_routes_public_private_and_audit(
    tmp_path,
):
    app = make_app(tmp_path)
    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "seat_1",
                            "tool": "assign_prepare_seat",
                            "seatId": "s1",
                            "platform": "napcat",
                            "userId": "201",
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            json.dumps(
                {
                    "deliveries": [
                        {
                            "audience": "public",
                            "text": "Seat one is ready in the lobby.",
                        },
                        {
                            "audience": "private",
                            "seatId": "s1",
                            "text": "Your secret prologue is stored.",
                        },
                        {
                            "audience": "audit",
                            "text": "Private prologue routed by seat binding.",
                            "reason": "prepare_private_prologue",
                        },
                    ]
                },
                ensure_ascii=False,
            ),
        ]
    )
    app.state.stage_session_service.provider = provider

    client = TestClient(app)
    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 31,
                "raw_message": "/prepare world bind s1 to 201 and send a private prologue",
            }
        )
        public = receive_stage_entry_outputs(websocket, group_id=100)
        private = websocket.receive_json()

    with session_scope(app.state.engine) as session:
        stage_session = get_or_create_stage_session(
            session,
            stage="prepare-world",
            scope="group",
            group_id="100",
            user_id=None,
        )
        event_kinds = [
            event.kind
            for event in list_stage_session_events(session, stage_session.id)
        ]

    assert public["action"] == "send_group_msg"
    assert public["params"] == {
        "group_id": 100,
        "message": "Seat one is ready in the lobby.",
    }
    assert private["action"] == "send_private_msg"
    assert private["params"] == {
        "user_id": 201,
        "message": "Your secret prologue is stored.",
    }
    assert event_kinds == [
        "inbound",
        "model-response",
        "tool-result",
        "model-response",
        "delivery-plan",
        "audit-event",
    ]


def test_app_prepare_private_safety_uses_private_stage_context_and_seat_binding(
    tmp_path,
):
    app = make_app(tmp_path)
    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "seat_1",
                            "tool": "assign_prepare_seat",
                            "seatId": "s1",
                            "platform": "napcat",
                            "userId": "201",
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            json.dumps(
                {
                    "deliveries": [
                        {
                            "audience": "private",
                            "seatId": "s1",
                            "text": "Tell me any safety lines privately.",
                        }
                    ]
                },
                ensure_ascii=False,
            ),
        ]
    )
    app.state.stage_session_service.provider = provider

    client = TestClient(app)
    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 100,
                "user_id": 200,
                "message_id": 32,
                "raw_message": "/prepare world bind s1 to user 201 for private safety",
            }
        )
        first_private = receive_stage_entry_outputs(websocket, group_id=100)
        websocket.send_json(
            {
                "post_type": "message",
                "message_type": "private",
                "user_id": 201,
                "message_id": 33,
                "raw_message": "My line is memory erasure and veil body possession.",
            }
        )
        second_private = websocket.receive_json()

    assert first_private["action"] == "send_private_msg"
    assert first_private["params"] == {
        "user_id": 201,
        "message": "Tell me any safety lines privately.",
    }
    assert second_private["action"] == "send_private_msg"
    assert second_private["params"] == {
        "user_id": 201,
        "message": "Tell me any safety lines privately.",
    }
    assert app.state.floor_runtime.private_stage_context("201") == (
        "100",
        "prepare-world",
    )
    pending = app.state.inbound_queue.pending_for_conversation("napcat:private:201")
    assert pending == []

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
    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            group_message(
                1,
                f"/enter world Use {prepared_id} and start at the storm gate.",
            )
        )
        response = receive_stage_entry_outputs(websocket, group_id=100)

    assert response["action"] == "send_group_msg"
    assert response["params"]["message"] == "The storm gate opens."
    assert app.state.stage_session_service.workspace["summaries"][0]["summary"] == (
        "The run should start at the storm gate."
    )
    assert app.state.stage_session_service.workspace["runWorkspace"][
        "sourcePreparedBundle"
    ]["artifactId"] == prepared_id
    assert provider.requests[0].purpose == "run-world"
    assert "read_prepared_bundle_context" in app.state.stage_session_service.tool_handlers
    assert "read_relevant_scenario_slice" in app.state.stage_session_service.tool_handlers
    assert "start_run_from_prepared_bundle" in app.state.stage_session_service.tool_handlers


def test_app_run_world_stage_ai_can_read_prepared_bundle_context(tmp_path):
    app = make_app(tmp_path)
    prepared_path = write_prepared_bundle(tmp_path / "storm-gate.artifact-package.zip")
    prepared_id = add_real_prepared_artifact(app, prepared_path)
    provider = PurposeSequencedProvider(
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
                                "id": "read_1",
                                "tool": "read_prepared_bundle_context",
                            },
                        ]
                    },
                    ensure_ascii=False,
                ),
                "I have the prepared table context in view.",
            ],
        }
    )
    app.state.stage_session_service.provider = provider

    client = TestClient(app)
    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            group_message(
                1,
                f"/enter world Read {prepared_id} before starting.",
            )
        )
        response = receive_stage_entry_outputs(websocket, group_id=100)

    context = app.state.stage_session_service.workspace["runWorkspace"][
        "preparedBundleContext"
    ]
    tool_result_prompt = provider.requests[1].messages[-1]["content"]
    tool_results = json.loads(tool_result_prompt.removeprefix("STAGE_TOOL_RESULTS\n"))
    prepared_payload = next(
        result["payload"]
        for result in tool_results
        if result["tool"] == "read_prepared_bundle_context"
    )
    assert response["params"]["message"] == "I have the prepared table context in view."
    assert context["artifactId"] == prepared_id
    assert context["manifest"]["domainType"] == "prepared-session"
    assert context["manifest"]["stage"] == {"producedBy": "prepare", "handoffTo": "run"}
    assert context["manifest"]["primaryMemberId"] == "session.public"
    assert context["session"]["meta"]["scenarioId"] == "storm-gate"
    assert context["liveSave"]["activeScenario"]["scenarioId"] == "storm-gate"
    assert context["scenario"]["scenes"] == [
        {"id": "scene_gate", "title": "Storm Gate"},
        {"id": "scene_tower", "title": "Signal Tower"},
    ]
    assert "scenario" not in prepared_payload["preparedBundleContext"]
    assert "scene_tower" not in json.dumps(prepared_payload, ensure_ascii=False)


def test_app_run_world_stage_ai_can_read_relevant_scenario_slice(tmp_path):
    app = make_app(tmp_path)
    prepared_path = write_prepared_bundle(tmp_path / "storm-gate.artifact-package.zip")
    prepared_id = add_real_prepared_artifact(app, prepared_path)
    provider = PurposeSequencedProvider(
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
                                "id": "read_1",
                                "tool": "read_prepared_bundle_context",
                            },
                            {
                                "id": "slice_1",
                                "tool": "read_relevant_scenario_slice",
                                "ids": ["scene_gate"],
                            },
                        ]
                    },
                    ensure_ascii=False,
                ),
                "I have the requested scenario slice.",
            ],
        }
    )
    app.state.stage_session_service.provider = provider

    client = TestClient(app)
    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            group_message(
                1,
                f"/enter world Read only scene_gate from {prepared_id}.",
            )
        )
        response = receive_stage_entry_outputs(websocket, group_id=100)

    tool_result_prompt = provider.requests[1].messages[-1]["content"]
    tool_results = json.loads(tool_result_prompt.removeprefix("STAGE_TOOL_RESULTS\n"))
    slice_payload = next(
        result["payload"]
        for result in tool_results
        if result["tool"] == "read_relevant_scenario_slice"
    )
    read_payload = next(
        result["payload"]
        for result in tool_results
        if result["tool"] == "read_prepared_bundle_context"
    )
    assert response["params"]["message"] == "I have the requested scenario slice."
    assert "read_relevant_scenario_slice" in tool_result_prompt
    assert "scenario" not in read_payload["preparedBundleContext"]
    assert slice_payload == {
        "ok": True,
        "slice": {
            "scenarioId": "storm-gate",
            "requestedIds": ["scene_gate"],
            "items": [{"id": "scene_gate", "title": "Storm Gate"}],
        },
    }


def test_app_run_started_by_stage_session_accepts_group_messages_and_go(tmp_path):
    app = make_app(tmp_path)
    prepared_path = write_prepared_bundle(tmp_path / "storm-gate.artifact-package.zip")
    prepared_id = add_real_prepared_artifact(app, prepared_path)
    provider = PurposeSequencedProvider(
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
                    },
                    ensure_ascii=False,
                ),
                "The storm gate opens.",
            ],
            "run": [
                json.dumps(
                    {
                        "deliveries": [
                            {
                                "audience": "public",
                                "text": "The lens answers from the rain.",
                            }
                        ]
                    },
                    ensure_ascii=False,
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
                301,
                f"/enter world Use {prepared_id} and open on the storm gate.",
            )
        )
        opened = receive_stage_entry_outputs(websocket, group_id=100)
        websocket.send_json(group_message(302, "I inspect the cracked lens."))
        websocket.send_json(group_message(303, "/go"))
        lead_in = websocket.receive_json()
        assert lead_in["params"]["message"] == RUN_LEAD_IN
        public = websocket.receive_json()

    binding = client.get("/adapters/napcat/bindings").json()["items"][0]
    run = client.get(f"/runs/{binding['runId']}").json()
    with session_scope(app.state.engine) as session:
        run_artifact = get_artifact(session, run["currentRunArtifactId"])
        assert run_artifact is not None
        run_artifact_path = artifact_abs_path(
            run_artifact,
            app.state.settings.trpg_artifact_root,
        )
    run_state = load_run_state(run_artifact_path)
    run_request = [request for request in provider.requests if request.purpose == "run"][0]
    runtime_context = json.loads(run_request.messages[1]["content"])["runtimeContext"]

    assert opened["action"] == "send_group_msg"
    assert opened["params"]["message"] == "The storm gate opens."
    assert public["action"] == "send_group_msg"
    assert public["params"]["message"] == "The lens answers from the rain."
    assert binding["groupId"] == "100"
    assert runtime_context["runStateView"]["messages"] == [
        {"seat": None, "channel": "public", "text": "I inspect the cracked lens."}
    ]
    assert run_state["sessionLog"] == [
        {
            "seq": 1,
            "recap": "The lens answers from the rain.",
            "turn": 1,
            "messages": [
                {
                    "seat": None,
                    "channel": "public",
                    "text": "I inspect the cracked lens.",
                }
            ],
            "outputs": [
                {
                    "kind": "public",
                    "seatKeys": [],
                    "text": "The lens answers from the rain.",
                }
            ],
        }
    ]


def test_app_stage_started_run_uses_prepare_seat_binding_for_private_delivery(tmp_path):
    app = make_app(tmp_path)
    prepared_path = write_prepared_bundle(tmp_path / "storm-gate.artifact-package.zip")
    prepared_id = add_real_prepared_artifact_with_seat_binding(app, prepared_path)
    provider = PurposeSequencedProvider(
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
                    },
                    ensure_ascii=False,
                ),
                "The storm gate opens.",
            ],
            "run": [
                json.dumps(
                    {
                        "deliveries": [
                            {"audience": "public", "text": "Rain hits the lens."},
                            {
                                "audience": "private",
                                "seatKeys": ["s1"],
                                "text": "Only Lin hears the glass hum.",
                            },
                        ]
                    },
                    ensure_ascii=False,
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
                401,
                f"/enter world Use {prepared_id} and open on the storm gate.",
            )
        )
        receive_stage_entry_outputs(websocket, group_id=100)
        websocket.send_json(group_message(402, "I inspect the cracked lens."))
        websocket.send_json(group_message(403, "/go"))
        lead_in = websocket.receive_json()
        assert lead_in["params"]["message"] == RUN_LEAD_IN
        public = websocket.receive_json()
        private = websocket.receive_json()

    run_request = [request for request in provider.requests if request.purpose == "run"][0]
    runtime_context = json.loads(run_request.messages[1]["content"])["runtimeContext"]

    assert runtime_context["runStateView"]["messages"] == [
        {"seat": "s1", "channel": "public", "text": "I inspect the cracked lens."}
    ]
    assert public["action"] == "send_group_msg"
    assert public["params"]["message"] == "Rain hits the lens."
    assert private["action"] == "send_private_msg"
    assert private["params"]["user_id"] == 200
    assert private["params"]["message"] == "Only Lin hears the glass hum."


def test_app_stage_session_service_wires_material_tools(tmp_path):
    app = make_app(tmp_path)

    tool_names = set(app.state.stage_session_service.tool_handlers)

    assert "inspect_artifact" in tool_names
    assert "list_artifact_candidates" in tool_names
    assert "register_material_ref" in tool_names
    assert "search_web" in tool_names
    assert "read_material" in tool_names
    assert "fetch_group_file" in tool_names
    assert "import_message_attachment" in tool_names
    assert "list_group_files" in tool_names
    assert "list_message_attachments" in tool_names


def test_app_stage_session_service_wires_artifact_delivery_tools(tmp_path):
    app = make_app(tmp_path)

    tool_names = set(app.state.stage_session_service.tool_handlers)

    assert "propose_artifact_delivery" in tool_names
    assert "record_artifact_delivery_confirmation" in tool_names
    assert "commit_artifact_group_upload" in tool_names
    assert "read_artifact_delivery_status" in tool_names


def test_app_stage_session_service_wires_workspace_tools(tmp_path):
    app = make_app(tmp_path)

    tool_names = set(app.state.stage_session_service.tool_handlers)

    assert "update_workspace_summary" in tool_names
    assert "update_workspace_index" in tool_names
    assert "save_draft_version" in tool_names
    assert "read_draft_version" in tool_names
    assert "register_authoring_material" in tool_names
    assert "record_workspace_note" in tool_names


def obsolete_app_stage_session_service_filters_compact_tool_specs_for_build(tmp_path):
    app = make_app(tmp_path)
    provider = SequentialProvider(["Tool guide loaded."])
    app.state.stage_session_service.provider = provider

    client = TestClient(app)
    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            group_message(
                22,
                "/create world Build a world that needs research and draft saving.",
            )
        )
        receive_stage_entry_outputs(websocket, group_id=100)

    system_prompt = provider.requests[0].messages[0]["content"]
    assert "STAGE_TOOL_GUIDE" in system_prompt
    assert "These are model-callable service tools, not player QQ commands." in (
        system_prompt
    )
    assert "Do not present these as QQ commands." in system_prompt
    assert "Choose them yourself." in system_prompt
    assert "list_artifact_candidates: List recent artifact candidates" in system_prompt
    assert "search_web: Search the configured service-owned web bridge" in system_prompt
    assert "For bundle artifacts, pass materialRef.member to read a specific" in (
        system_prompt
    )
    assert "save_scenario_draft: Save a build-world scenario draft" in system_prompt
    assert "record_build_confirmation: Record internal build-world evidence" in (
        system_prompt
    )
    assert "record_build_clearance: Record that a build-world pending-review fact" in (
        system_prompt
    )
    assert "record_canon_fidelity_report: Record a build-world canon-fidelity" in (
        system_prompt
    )
    assert "select_scenario_bundle: Select and contract-check a scenario bundle" not in (
        system_prompt
    )
    assert "assemble_session_draft: Assemble confirmed prepare workspace data" not in (
        system_prompt
    )
    assert "seal_prepared_bundle: Package a validated prepare-world session draft" not in (
        system_prompt
    )


def obsolete_app_delivery_tools_are_listed_in_build_tool_guide(tmp_path):
    app = make_app(tmp_path)
    provider = SequentialProvider(["Delivery tools visible."])
    app.state.stage_session_service.provider = provider

    client = TestClient(app)
    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            group_message(
                810,
                "/create world Build a small artifact and explain delivery.",
            )
        )
        receive_stage_entry_outputs(websocket, group_id=100)

    system_prompt = provider.requests[0].messages[0]["content"]
    assert "propose_artifact_delivery: Create an upload proposal" in system_prompt
    assert (
        "record_artifact_delivery_confirmation: Record natural-language player "
        "confirmation"
    ) in system_prompt
    assert "commit_artifact_group_upload: Upload a confirmed registered artifact" in (
        system_prompt
    )
    assert "These are model-callable service tools, not player QQ commands." in (
        system_prompt
    )


def test_app_stage_session_service_filters_compact_tool_specs_for_prepare(tmp_path):
    app = make_app(tmp_path)
    provider = SequentialProvider(["Prepare tool guide loaded."])
    app.state.stage_session_service.provider = provider

    client = TestClient(app)
    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            group_message(
                22,
                "/prepare world Help us enter the dragon senate scenario.",
            )
        )
        receive_stage_entry_outputs(websocket, group_id=100)

    system_prompt = provider.requests[0].messages[0]["content"]
    assert "STAGE_TOOL_GUIDE" in system_prompt
    assert "These are model-callable service tools, not player QQ commands." in (
        system_prompt
    )
    assert "list_artifact_candidates: List recent artifact candidates" in system_prompt
    assert "search_web: Search the configured service-owned web bridge" in system_prompt
    assert "select_scenario_bundle: Select and contract-check a scenario bundle" in (
        system_prompt
    )
    assert "assemble_session_draft: Assemble confirmed prepare workspace data" in (
        system_prompt
    )
    assert "seal_prepared_bundle: Package a validated prepare-world session draft" in (
        system_prompt
    )
    assert "save_scenario_draft: Save a build-world scenario draft" not in system_prompt
    assert "record_build_confirmation: Record internal build-world evidence" not in (
        system_prompt
    )
    assert "record_canon_fidelity_report: Record a build-world canon-fidelity" not in (
        system_prompt
    )


def obsolete_app_stage_session_service_injects_skill_source_profile(tmp_path):
    app = make_app_with_skill_source(tmp_path)
    provider = SequentialProvider(["The profile is loaded."])
    app.state.stage_session_service.provider = provider

    client = TestClient(app)
    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            group_message(
                21,
                "/create world Build from the app skill profile.",
            )
        )
        receive_stage_entry_outputs(websocket, group_id=100)

    system_prompt = provider.requests[0].messages[0]["content"]
    assert "STAGE_PROFILE build-world" in system_prompt
    assert "build-world app profile" in system_prompt
    assert "prepare-world app profile" not in system_prompt


def obsolete_app_stage_session_service_injects_allowed_skill_reference_profiles(tmp_path):
    app = make_app_with_skill_source(tmp_path)
    provider = SequentialProvider(["The profile references are loaded."])
    app.state.stage_session_service.provider = provider

    client = TestClient(app)
    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            group_message(
                23,
                "/create world Build from the app skill profile references.",
            )
        )
        receive_stage_entry_outputs(websocket, group_id=100)

    system_prompt = provider.requests[0].messages[0]["content"]
    assert (
        "STAGE_PROFILE_REFERENCE build-world "
        "path=skills/build-world/references/worldgen-protocol.md"
    ) in system_prompt
    assert "build-world app worldgen reference" in system_prompt
    assert "build-world app canon reference" in system_prompt
    assert "prepare-world app session reference" not in system_prompt
    assert "run-world app session-state reference" not in system_prompt


def test_app_stage_session_service_wires_build_tools(tmp_path):
    app = make_app(tmp_path)

    tool_names = set(app.state.stage_session_service.tool_handlers)

    assert "save_scenario_draft" in tool_names
    assert "save_background_package_draft" in tool_names
    assert "save_rule_package_draft" in tool_names
    assert "validate_scenario_draft" in tool_names
    assert "validate_background_package_draft" in tool_names
    assert "validate_rule_package_draft" in tool_names
    assert "record_build_confirmation" in tool_names
    assert "record_build_clearance" in tool_names
    assert "record_canon_fidelity_report" in tool_names
    assert "seal_scenario_bundle" in tool_names
    assert "seal_background_package" in tool_names
    assert "seal_rule_package" in tool_names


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
    assert "save_prepare_content_extension" in tool_names
    assert "save_table_choices" in tool_names
    assert "save_safety_draft" in tool_names
