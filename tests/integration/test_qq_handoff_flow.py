from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

from tests.support.artifact_package_compat import (
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageSpec,
    VisibilityPolicy,
    VisibilityRule,
)
from trpg_service.adapters.napcat.dispatcher import DispatchResult
from trpg_service.ai.providers.base import ModelResponse
from trpg_service.api.napcat import _stage_for_event
from trpg_service.artifact_packages import (
    ARTIFACT_FORMAT_VERSION,
    ArtifactPackageReader,
    ArtifactPackageWriter,
    PackageStage,
)
from trpg_service.config import Settings
from trpg_service.floor.runtime import FloorRuntime
from trpg_service.main import create_app
from trpg_service.stage_sessions.artifact_delivery_tools import ArtifactDeliveryTools
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import add_artifact


class PurposeSequencedProvider:
    def __init__(self, responses_by_purpose: dict[str, list[str]], app):
        self.responses_by_purpose = responses_by_purpose
        self.app = app
        self.requests = []
        self.counts: dict[str, int] = {}

    async def complete(self, request):
        self.requests.append(request)
        responses = self.responses_by_purpose[request.purpose]
        count = self.counts.get(request.purpose, 0)
        self.counts[request.purpose] = count + 1
        index = min(count, len(responses) - 1)
        return ModelResponse(
            text=self._resolve_placeholders(responses[index]),
            raw={"index": index},
        )

    def _resolve_placeholders(self, text: str) -> str:
        workspace = getattr(self.app.state.stage_session_service, "workspace", {}) or {}
        text = text.replace(
            "__LATEST_RUN_ARTIFACT__",
            _latest_run_artifact_id(workspace),
        )
        text = text.replace("__LATEST_PROPOSAL__", _latest_proposal_id(workspace))
        return text


class FakeBroker:
    def __init__(self):
        self.calls: list[dict] = []

    async def call(self, action: dict, *, timeout_sec: float | None = None) -> dict:
        self.calls.append(action)
        return {
            "ok": True,
            "action": action["action"],
            "data": {"file_id": f"fake-{action['action']}"},
        }


class FakeDispatcher:
    def __init__(self):
        self.actions: list[dict] = []

    async def send_action(self, action: dict) -> DispatchResult:
        self.actions.append(action)
        return DispatchResult(True)


def test_qq_handoff_flow_prepare_enter_at_wrap_and_archive_delivery(tmp_path):
    app = create_app(
        settings=Settings(
            trpg_db_url=f"sqlite:///{tmp_path / 'qq-handoff.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            model_provider="fake",
        )
    )
    scenario_id = _add_scenario_artifact(app)
    prepared_path = tmp_path / "sealed-observatory.artifact-package.zip"
    app.state.stage_session_service.tool_handlers["seal_prepared_bundle"] = (
        _seal_prepared_bundle_for_e2e(app, prepared_path)
    )
    broker = FakeBroker()
    app.state.stage_session_service.tool_handlers.update(
        ArtifactDeliveryTools(
            engine=app.state.engine,
            broker=broker,
            artifact_root=app.state.settings.trpg_artifact_root,
        ).tool_handlers()
    )
    app.state.stage_session_service.debug_snapshots = True
    provider = PurposeSequencedProvider(
        {
            "prepare-world": [
                _tool_calls(
                    {
                        "id": "select_scenario",
                        "tool": "select_scenario_bundle",
                        "artifactId": scenario_id,
                    },
                    {
                        "id": "seal_prepared",
                        "tool": "seal_prepared_bundle",
                        "title": "Observatory Table",
                    },
                ),
                "准备封包已经完成。",
            ],
            "run-world": [
                _tool_calls(
                    {
                        "id": "select_latest_prepared",
                        "tool": "select_prepared_bundle",
                    },
                    {
                        "id": "start_run",
                        "tool": "start_run_from_prepared_bundle",
                    },
                ),
                "The observatory run opens.",
                _tool_calls(
                    {
                        "id": "seal_campaign",
                        "tool": "seal_campaign_wrapup",
                        "confirmNote": "The table confirmed campaign wrap-up.",
                        "camp": _campaign_wrapup(),
                    }
                ),
                "战役已经收官。我可以把战役档发到群文件。",
                _tool_calls(
                    {
                        "id": "propose_save",
                        "tool": "propose_artifact_delivery",
                        "artifactId": "__LATEST_RUN_ARTIFACT__",
                    }
                ),
                "我会先确认，再把公开版存档发到群文件。",
                _tool_calls(
                    {
                        "id": "record_confirm",
                        "tool": "record_artifact_delivery_confirmation",
                        "proposalId": "__LATEST_PROPOSAL__",
                        "decision": "yes",
                    },
                    {
                        "id": "group_upload",
                        "tool": "commit_artifact_group_upload",
                        "proposalId": "__LATEST_PROPOSAL__",
                    },
                    {
                        "id": "private_upload",
                        "tool": "commit_artifact_private_upload",
                        "proposalId": "__LATEST_PROPOSAL__",
                        "userId": "200",
                    },
                ),
                "公开版已上传群文件，完整版已私发给确认人。",
            ],
        },
        app,
    )
    app.state.stage_session_service.provider = provider
    app.state.floor_runtime.provider = provider
    dispatcher = FakeDispatcher()
    app.state.conversation_worker.dispatcher = dispatcher

    runtime: FloorRuntime = app.state.floor_runtime

    prepare_actions = asyncio.run(
        runtime.handle_event(_event(_group_message(1, f"/prepare world use {scenario_id}")))
    )
    prepare_opened = prepare_actions[0]
    prepare_notice = prepare_actions[1]

    assert prepare_opened["params"]["message"] == "准备封包已经完成。"
    assert prepare_notice["params"]["message"] == (
        "《Observatory Table》已准备完成。发送 /enter world 即可开团。"
    )

    enter_actions = asyncio.run(runtime.handle_event(_event(_group_message(2, "/enter world"))))
    binding = _binding(app)

    assert enter_actions[0]["params"]["message"] == "The observatory run opens."

    wrap_actions = _process_at_bot(app, dispatcher, _at_bot_message(3, "收官并封战役档"))
    wrap_reply = wrap_actions[0]

    assert wrap_reply["params"]["message"] == "战役已经收官。我可以把战役档发到群文件。"
    wrap_inbound = _stage_inbound_by_message(provider.requests, "3")
    assert wrap_inbound["stage"] == "run-world"
    assert "收官" in wrap_inbound["text"]

    proposal_actions = _process_at_bot(app, dispatcher, _at_bot_message(4, "把存档发群里"))
    proposal_reply = proposal_actions[0]
    run_artifact_id = binding["currentRunArtifactId"]

    assert proposal_reply["params"]["message"] == "我会先确认，再把公开版存档发到群文件。"
    proposal_workspace = app.state.stage_session_service.workspace
    proposal = next(iter(proposal_workspace["artifactDeliveryProposals"].values()))
    assert proposal["artifactId"] == run_artifact_id
    assert proposal["status"] == "proposed"

    confirm_actions = _process_at_bot(
        app,
        dispatcher,
        _at_bot_message(5, "确认，请发公开版并私发完整版给我"),
    )
    final_reply = confirm_actions[0]
    group_upload = broker.calls[0]
    private_upload = broker.calls[1]

    assert group_upload["action"] == "upload_group_file"
    assert group_upload["params"]["name"].endswith(".public.artifact-package.zip")
    assert ".public.artifact-package.zip" in Path(group_upload["params"]["file"]).name
    assert private_upload["action"] == "upload_private_file"
    assert private_upload["params"]["user_id"] == 200
    assert private_upload["params"]["file"] != group_upload["params"]["file"]
    assert Path(private_upload["params"]["file"]).name.endswith(".artifact-package.zip")
    assert final_reply["params"]["message"] == "公开版已上传群文件，完整版已私发给确认人。"
    assert "3" not in app.state.floor_runtime.messages
    assert "4" not in app.state.floor_runtime.messages
    assert "5" not in app.state.floor_runtime.messages


def _process_at_bot(app, dispatcher: FakeDispatcher, payload: dict) -> list[dict]:
    event = _event(payload)
    assert _stage_for_event(app.state.floor_runtime, event) == "run-world"
    before = len(dispatcher.actions)
    result = app.state.inbound_queue.enqueue_event(
        platform="napcat",
        scope=event.scope,
        group_id=event.group_id,
        user_id=event.user_id,
        message_id=event.message_id,
        text=event.text,
        route_stage="run-world",
        route_text=event.text,
        raw=event.raw,
        attachments=event.attachments,
    )
    handled = asyncio.run(
        app.state.conversation_worker.run_once(
            result.conversation_key,
            stage="run-world",
        )
    )
    assert handled is True
    return dispatcher.actions[before:]


def _tool_calls(*requests: dict) -> str:
    return json.dumps({"toolRequests": list(requests)}, ensure_ascii=False)


def _group_message(message_id: int, text: str) -> dict:
    return {
        "post_type": "message",
        "message_type": "group",
        "self_id": 999,
        "group_id": 100,
        "user_id": 200,
        "message_id": message_id,
        "raw_message": text,
    }


def _at_bot_message(message_id: int, text: str) -> dict:
    return {
        **_group_message(message_id, text),
        "raw_message": f"@bot {text}",
        "message": [
            {"type": "at", "data": {"qq": "999"}},
            {"type": "text", "data": {"text": f" {text}"}},
        ],
    }


def _event(payload: dict):
    from trpg_service.adapters.napcat.onebot_events import normalize_event

    return normalize_event(payload)


def _stage_inbound(request) -> dict:
    return _message_payload(request, "STAGE_INBOUND")


def _stage_inbound_by_message(requests: list, message_id: str) -> dict:
    for request in requests:
        inbound = _stage_inbound(request)
        if inbound.get("messageId") == message_id:
            return inbound
    raise AssertionError(f"request did not contain messageId {message_id}")


def _workspace_prompt(request) -> dict:
    return _message_payload(request, "STAGE_WORKSPACE")


def _message_payload(request, heading: str) -> dict:
    prefix = f"{heading}\n"
    for message in request.messages:
        content = message["content"]
        if isinstance(content, str) and content.startswith(prefix):
            return json.loads(content.removeprefix(prefix))
    raise AssertionError(f"request did not contain {heading}")


def _latest_run_artifact_id(workspace: dict) -> str:
    active_run = workspace.get("runWorkspace", {}).get("activeRun", {})
    artifact_id = active_run.get("currentRunArtifactId")
    if isinstance(artifact_id, str) and artifact_id:
        return artifact_id
    return "__MISSING_RUN_ARTIFACT__"


def _latest_proposal_id(workspace: dict) -> str:
    proposals = workspace.get("artifactDeliveryProposals")
    if isinstance(proposals, dict) and proposals:
        return next(reversed(proposals))
    return "__MISSING_PROPOSAL__"


def _binding(app):
    from trpg_service.storage.db import session_scope
    from trpg_service.storage.repositories import get_napcat_binding_by_group, get_run

    with session_scope(app.state.engine) as session:
        binding = get_napcat_binding_by_group(session, "100")
        assert binding is not None
        run = get_run(session, binding.run_id)
        assert run is not None
        return {
            "runId": run.id,
            "currentRunArtifactId": run.current_run_artifact_id,
        }


def _add_scenario_artifact(app) -> str:
    package_path = (
        Path(app.state.settings.trpg_artifact_root)
        / "fixtures"
        / "observatory-scenario.artifact-package.zip"
    )
    scenario = {
        "meta": {"scenarioId": "observatory", "schemaVersion": "0.1"},
        "playerSetup": {
            "briefSpoilerFree": "The old observatory waits.",
            "partySize": {"min": 1, "max": 4},
        },
    }
    lobby = {
        "scenarioId": "observatory",
        "contentMode": "authored-scenario",
        "briefSpoilerFree": scenario["playerSetup"]["briefSpoilerFree"],
        "partySize": scenario["playerSetup"]["partySize"],
        "castingOptions": [],
        "difficultyPresets": [],
        "optionalRules": [],
    }
    manifest = ArtifactManifest(
        artifact_format_version=ARTIFACT_FORMAT_VERSION,
        package_kind="artifact-package",
        domain_type="scenario",
        schema_version="0.1",
        id="scenario.observatory",
        title="Observatory Scenario",
        stage=PackageStage(produced_by="build", handoff_to="prepare"),
        primary_member_id="scenario.main",
        created_at=datetime(2026, 7, 7, tzinfo=UTC),
        source={"type": "build-world-stage", "groupId": "100"},
        capabilities={
            "scenario": {
                "mainMemberId": "scenario.main",
                "lobbyMemberId": "scenario.lobby",
                "playerSetupMemberId": "scenario.player-setup",
            }
        },
        dependencies=[],
    )
    spec = ArtifactPackageSpec(
        manifest=manifest,
        members=[
            _package_member("scenario.main", "scenario", "content/scenario.json"),
            _package_member("scenario.lobby", "scenario-lobby", "content/lobby.json"),
            _package_member(
                "scenario.player-setup",
                "scenario-player-setup",
                "content/player-setup.json",
            ),
            _package_member(
                "validation.scenario",
                "validation-report",
                "audit/validation-scenario.json",
            ),
        ],
        ai_index={
            "readProfiles": {
                "prepare": {
                    "readFirst": ["scenario.lobby", "scenario.player-setup"],
                    "readOnDemand": ["scenario.main"],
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
        member_contents={
            "scenario.main": scenario,
            "scenario.lobby": lobby,
            "scenario.player-setup": scenario["playerSetup"],
            "validation.scenario": {"ok": True},
        },
    )
    written = ArtifactPackageWriter(package_path.parent).write(
        spec,
        file_name=package_path.name,
    )
    manifest_json = ArtifactPackageReader(written.path).manifest().to_json_dict()
    artifact = ArtifactRecord(
        kind="artifact-package",
        project_id=None,
        path=str(written.path),
        sha256="1" * 64,
        size_bytes=written.path.stat().st_size,
        validation_status="valid",
        validation_report=None,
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


def _seal_prepared_bundle_for_e2e(app, prepared_path: Path):
    def seal_prepared_bundle(request: dict, workspace: dict) -> dict:
        written = _write_prepared_bundle(prepared_path, title=request["title"])
        manifest_json = ArtifactPackageReader(written).manifest().to_json_dict()
        artifact = ArtifactRecord(
            kind="artifact-package",
            project_id=None,
            path=str(written),
            sha256="2" * 64,
            size_bytes=written.stat().st_size,
            validation_status="valid",
            validation_report=None,
            package_format_version=manifest_json["artifactFormatVersion"],
            package_kind=manifest_json["packageKind"],
            domain_type=manifest_json["domainType"],
            stage_produced_by=manifest_json["stage"]["producedBy"],
            stage_handoff_to=manifest_json["stage"]["handoffTo"],
            primary_member_id=manifest_json["primaryMemberId"],
            manifest=manifest_json,
            source={"type": "prepare-world-stage", "groupId": "100"},
        )
        with session_scope(app.state.engine) as session:
            artifact_id = add_artifact(session, artifact).id
        workspace.setdefault("prepareWorkspace", {})["sealedPreparedBundle"] = {
            "artifactId": artifact_id,
            "title": request["title"],
        }
        return {"ok": True, "artifactId": artifact_id}

    return seal_prepared_bundle


def _write_prepared_bundle(path: Path, *, title: str) -> Path:
    scenario = {
        "meta": {"scenarioId": "observatory", "contentMode": "authored-scenario"},
        "playerSetup": {"briefSpoilerFree": "The old observatory waits."},
    }
    session_doc = {
        "meta": {"scenarioId": "observatory", "schemaVersion": "0.1"},
        "playerCharacters": [{"id": "pc_1", "name": "Lin", "stats": {}}],
        "selectedDifficulty": "normal",
        "safety": {"stopSignal": "pause"},
    }
    run_state = {
        "meta": {"campaignId": "camp_observatory", "schemaVersion": "0.1"},
        "activeScenario": {"scenarioId": "observatory"},
        "worldState": {"basePins": [], "overlay": {}},
        "party": session_doc["playerCharacters"],
        "sessionLog": [],
    }
    manifest = ArtifactManifest(
        artifact_format_version=ARTIFACT_FORMAT_VERSION,
        package_kind="artifact-package",
        domain_type="prepared-session",
        schema_version="0.1",
        id="prepared.observatory",
        title=title,
        stage=PackageStage(produced_by="prepare", handoff_to="run"),
        primary_member_id="session.public",
        created_at=datetime(2026, 7, 7, tzinfo=UTC),
        source={"type": "prepare-world-stage", "groupId": "100", "sessionId": "observatory"},
        capabilities={
            "preparedSession": {
                "sessionMemberId": "session.public",
                "scenarioMemberId": "scenario.carried",
                "runPublicMemberId": "run.initial-public",
                "runGmMemberId": "run.initial-gm",
            }
        },
        dependencies=[],
    )
    spec = ArtifactPackageSpec(
        manifest=manifest,
        members=[
            _package_member("session.public", "session-public", "content/session.json"),
            _package_member("scenario.carried", "scenario", "content/scenario.json"),
            _package_member(
                "run.initial-public",
                "run-public",
                "runtime/initial-public.json",
            ),
            _package_member("run.initial-gm", "run-gm", "runtime/initial-gm.json"),
            _package_member(
                "validation.prepared-session",
                "validation-report",
                "audit/validation-prepared-session.json",
                audience="audit",
            ),
            _package_member(
                "private/s1.log",
                "run-seat-private-log",
                "private/s1-log.json",
                audience="seat",
                seat_id="s1",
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
                VisibilityRule(member="run.initial-gm", audience="gm"),
                VisibilityRule(member="validation.prepared-session", audience="audit"),
                VisibilityRule(member="private/s1.log", audience="seat", seat_id="s1"),
            ],
        ),
        member_contents={
            "session.public": session_doc,
            "scenario.carried": scenario,
            "run.initial-public": run_state,
            "run.initial-gm": run_state,
            "validation.prepared-session": {"ok": True},
            "private/s1.log": {"secret": "seat private"},
        },
    )
    return ArtifactPackageWriter(path.parent).write(spec, file_name=path.name).path


def _package_member(
    member_id: str,
    role: str,
    path: str,
    *,
    audience: str = "group",
    seat_id: str | None = None,
) -> ArtifactMember:
    from trpg_service.artifact_packages import MemberAudience

    return ArtifactMember(
        id=member_id,
        path=path,
        role=role,
        media_type="application/json",
        schema=None,
        sha256="",
        size_bytes=0,
        audiences=(MemberAudience(audience, seat_id),),
        summary=member_id,
        read_priority="read-first",
    )


def _campaign_wrapup() -> dict:
    return {
        "meta": {
            "campaignId": "camp_observatory",
            "schemaVersion": "0.1",
            "backgroundStack": [],
        },
        "worldState": {"basePins": [], "overlay": {"ended": True}},
        "party": [{"id": "pc_1", "name": "Lin", "stats": {}}],
        "scenarioLog": [{"scenarioId": "observatory", "status": "played"}],
        "standingConfig": {"safety": {"stopSignal": "pause"}},
    }
