import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
from typing import Any
import warnings
from zipfile import BadZipFile, ZipFile

from trpg_service.ai.providers.base import ModelResponse
from trpg_service.artifact_packages import (
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageSpec,
    ArtifactPackageWriter,
    PackageStage,
    VisibilityPolicy,
    VisibilityRule,
)
from trpg_service.artifacts.hashing import sha256_file
from trpg_service.config import Settings
from trpg_service.main import create_app
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import add_artifact, get_artifact
from trpg_service.storage.stage_routes import StageRouteBindingStore
from trpg_service.stage_sessions.types import StageInbound, StageSessionResult


class RecordingStageSessionService:
    def __init__(self):
        self.inbounds: list[StageInbound] = []

    async def handle_inbound(self, inbound: StageInbound) -> StageSessionResult:
        self.inbounds.append(inbound)
        if inbound.stage == "build-world":
            return StageSessionResult(public_replies=["build stage noted"])
        if inbound.scope == "private":
            return StageSessionResult(public_replies=["private prepare noted"])
        return StageSessionResult(public_replies=["prepare stage noted"])


class PurposeQueueProvider:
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


def run_offline_napcat_flow(root: str | Path | None = None) -> dict:
    from fastapi.testclient import TestClient

    root_path = Path(root) if root is not None else Path(tempfile.mkdtemp(prefix="og-smoke-"))
    root_path.mkdir(parents=True, exist_ok=True)
    app = create_app(
        settings=Settings(
            trpg_db_url=f"sqlite:///{root_path / 'smoke.db'}",
            trpg_artifact_root=root_path / "artifacts",
            trpg_skill_source=_make_fake_skill_source(root_path / "skill-source"),
            model_provider="fake",
            napcat_access_token="test-token",
            fake_run_response=(
                "〔公开〕The observatory answers.\n"
                "〔私·s1〕Only Lin feels the key warm.\n"
                "〔私·s2〕Only Mara hears the second bell.\n"
                "〔私·s1,s2〕Both keys turn in the hidden lock."
            ),
        )
    )
    client = TestClient(app)
    build = _register_build_fixture(app, root_path)
    prepare = _register_prepare_fixture(
        app,
        root_path,
        build["scenarioBundleId"],
    )
    _script_run_stage_start(app, prepare["preparedBundleId"])
    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        run = _drive_run(client, websocket, prepare["preparedBundleId"])
        run["promptDiagnostics"] = _read_run_prompt_diagnostics(
            app,
            run["currentRunArtifactId"],
        )
        stage_sessions = _drive_stage_session_routes(app, websocket)
    checks = {
        "buildScenarioBundleCreated": bool(build["scenarioBundleId"]),
        "preparedBundleCreated": bool(prepare["preparedBundleId"]),
        "runStarted": bool(run["runId"]),
        "naturalLanguageSettle": run["settleText"] == "settle turn",
        "publicAndPrivateDelivery": run["groupActions"] >= 1 and run["privateActions"] >= 1,
        "multiUserPrivateRouting": run["privateRoutes"] == [
            {"userId": 200, "message": "Only Lin feels the key warm."},
            {"userId": 201, "message": "Only Mara hears the second bell."},
            {"userId": 200, "message": "Both keys turn in the hidden lock."},
            {"userId": 201, "message": "Both keys turn in the hidden lock."},
        ],
        "runStatePersisted": bool(run["currentRunArtifactId"]),
        "runPromptBudgeted": run["promptDiagnostics"]["budgeted"],
        "buildWorkbenchEntryDoesNotRouteGroupFollowups": stage_sessions[
            "buildWorkbenchGroupAck"
        ]
        == "创世织机已打开。我已把作者专属链接发到你的私聊，请从私聊进入创作台继续。"
        and stage_sessions["buildTexts"] == []
        and stage_sessions["groupRouteAfterBuildEntry"] is None,
        "prepareStageSessionRoutesFollowups": stage_sessions[
            "usesStageSessions"
        ]
        and stage_sessions["prepareTexts"]
        == [
            "Use the observatory scenario.",
            "confirm my private safety line is eye injury.",
        ]
        and stage_sessions["privatePrepareReply"]["action"] == "send_private_msg"
        and stage_sessions["privatePrepareReply"]["params"]
        == {"user_id": 200, "message": "private prepare noted"},
    }
    return {
        "ok": all(checks.values()),
        "root": str(root_path),
        "build": build,
        "prepare": prepare,
        "run": run,
        "stageSessions": stage_sessions,
        "checks": checks,
    }


def _register_build_fixture(app: Any, root_path: Path) -> dict:
    bundle_path = root_path / "fixtures" / "observatory.scenario-bundle.zip"
    bundle_path.parent.mkdir(parents=True, exist_ok=True)
    manifest = {
        "bundleType": "scenario",
        "schemaVersion": "0.1",
        "scenarioId": "observatory",
        "producedBy": "build",
        "handoffTo": "prepare",
        "primary": {"role": "scenario", "file": "observatory.scn.json"},
    }
    scenario = {
        "meta": {
            "scenarioId": "observatory",
            "contentMode": "authored-scenario",
        },
        "playerSetup": {
            "briefSpoilerFree": "The old observatory waits under locked stars.",
        },
    }
    with ZipFile(bundle_path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("observatory.scn.json", json.dumps(scenario))
    artifact_id = _register_artifact(
        app,
        kind="scenario-bundle",
        path=bundle_path,
        manifest=manifest,
        source={"type": "offline-smoke-fixture", "stage": "build-world"},
    )
    return {
        "source": "fixture",
        "scenarioBundleId": artifact_id,
        "bundleStatus": "valid",
    }


def _register_prepare_fixture(
    app: Any,
    root_path: Path,
    scenario_bundle_id: str,
) -> dict:
    bundle_path = root_path / "fixtures" / "observatory.artifact-package.zip"
    scenario = {
        "meta": {"scenarioId": "observatory", "contentMode": "authored-scenario"},
        "playerSetup": {"briefSpoilerFree": "The old observatory waits."},
    }
    characters = [
        {"id": "pc_1", "name": "Lin", "seatId": "s1", "stats": {}},
        {"id": "pc_2", "name": "Mara", "seatId": "s2", "stats": {}},
    ]
    session_doc = {
        "meta": {"scenarioId": "observatory", "schemaVersion": "0.1"},
        "playerCharacters": characters,
        "seats": [
            {"seatId": "s1", "pcId": "pc_1"},
            {"seatId": "s2", "pcId": "pc_2"},
        ],
        "selectedDifficulty": "standard",
        "selectedOptionalRules": [],
        "safety": {"stopSignal": "pause", "lines": ["eye injury"], "veils": ["romance"]},
    }
    run_state = {
        "meta": {"campaignId": "camp_observatory", "schemaVersion": "0.1"},
        "activeScenario": {
            "scenarioId": "observatory",
            "scenarioRef": "observatory.scn.json",
            "sessionRef": "observatory.session.json",
        },
        "worldState": {"basePins": [], "overlay": {}},
        "position": {"scene": "opening", "location": "old observatory"},
        "party": characters,
        "sessionLog": [],
        "pending": [],
        "focusMemory": [],
    }
    source = {
        "type": "prepare-world-stage",
        "groupId": "100",
        "sourceScenarioBundleId": scenario_bundle_id,
        "sessionId": "observatory",
        "prepareSeatBindings": {"200": "s1", "201": "s2"},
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
        source=source,
        capabilities={},
        dependencies=[],
    )
    spec = ArtifactPackageSpec(
        manifest=manifest,
        members=[
            _package_member("session.public", "session-public", "content/session-public.json"),
            _package_member("scenario.carried", "scenario", "content/scenario.json"),
            _package_member("run.initial-public", "run-public", "runtime/initial-public.json"),
            _package_member("run.initial-gm", "run-gm", "runtime/initial-gm.json"),
            _package_member(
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
    written = ArtifactPackageWriter(bundle_path.parent).write(spec, file_name=bundle_path.name)
    artifact_id = _register_artifact_package(
        app,
        path=written.path,
        manifest=manifest.to_json_dict(),
        source=source,
    )
    return {
        "source": "fixture",
        "sourceScenarioBundleId": scenario_bundle_id,
        "preparedBundleId": artifact_id,
        "bundleStatus": "valid",
    }


def _script_run_stage_start(app: Any, prepared_bundle_id: str) -> None:
    app.state.stage_session_service.provider = PurposeQueueProvider(
        {
            "run-world": [
                json.dumps(
                    {
                        "toolRequests": [
                            {
                                "id": "select_1",
                                "tool": "select_prepared_bundle",
                                "artifactId": prepared_bundle_id,
                            },
                            {
                                "id": "start_1",
                                "tool": "start_run_from_prepared_bundle",
                            },
                        ]
                    }
                ),
                "Run stage opened.",
            ],
        }
    )


def _package_member(member_id: str, role: str, path: str) -> ArtifactMember:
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


def _register_artifact(
    app: Any,
    *,
    kind: str,
    path: Path,
    manifest: dict,
    source: dict,
) -> str:
    with session_scope(app.state.engine) as session:
        artifact = add_artifact(
            session,
            ArtifactRecord(
                kind=kind,
                project_id=None,
                path=str(path),
                sha256=sha256_file(path),
                size_bytes=path.stat().st_size,
                schema_name=None,
                validation_status="valid",
                validation_report=None,
                bundle_status="valid",
                bundle_manifest=manifest,
                source=source,
            ),
        )
        return artifact.id


def _register_artifact_package(
    app: Any,
    *,
    path: Path,
    manifest: dict,
    source: dict,
) -> str:
    with session_scope(app.state.engine) as session:
        artifact = add_artifact(
            session,
            ArtifactRecord(
                kind="artifact-package",
                project_id=None,
                path=str(path),
                sha256=sha256_file(path),
                size_bytes=path.stat().st_size,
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
                group_id=source.get("groupId"),
                source=source,
            ),
        )
        return artifact.id


def _read_run_prompt_diagnostics(app: Any, current_run_artifact_id: str | None) -> dict:
    diagnostics = {
        "available": False,
        "budgeted": False,
        "primaryEstimated": None,
        "maxPromptTokens": None,
        "repairPassCount": None,
        "calls": [],
    }
    if not current_run_artifact_id:
        return diagnostics

    with session_scope(app.state.engine) as session:
        artifact = get_artifact(session, current_run_artifact_id)
        if artifact is None:
            return diagnostics
        artifact_path = Path(artifact.path)

    try:
        with ZipFile(artifact_path, "r") as archive:
            runtime_diagnostics = json.loads(
                archive.read("audit/runtime-context-diagnostics.json").decode("utf-8")
            )
    except (OSError, KeyError, json.JSONDecodeError, BadZipFile, UnicodeDecodeError):
        return diagnostics

    if not isinstance(runtime_diagnostics, dict):
        return diagnostics

    totals = runtime_diagnostics.get("prompt_token_totals")
    budget = runtime_diagnostics.get("budget")
    if not isinstance(totals, list) or not isinstance(budget, dict):
        return diagnostics

    primary = next(
        (
            total
            for total in totals
            if isinstance(total, dict) and total.get("call") == "primary"
        ),
        None,
    )
    max_tool_rounds = budget.get("max_tool_rounds")
    calls = [
        safe_call
        for total in totals
        if isinstance(total, dict)
        for safe_call in [
            _safe_prompt_call_label(
                total.get("call"),
                max_tool_rounds=max_tool_rounds,
            )
        ]
        if safe_call is not None
    ]
    estimated = primary.get("estimated") if isinstance(primary, dict) else None
    max_prompt_tokens = budget.get("max_prompt_tokens")
    repair_pass_count = runtime_diagnostics.get("repair_pass_count")
    estimated_valid = type(estimated) is int and estimated >= 0
    max_prompt_tokens_valid = type(max_prompt_tokens) is int and max_prompt_tokens > 0
    repair_pass_count_valid = (
        type(repair_pass_count) is int and repair_pass_count >= 0
    )
    budgeted = (
        estimated_valid
        and max_prompt_tokens_valid
        and estimated <= max_prompt_tokens
        and repair_pass_count_valid
    )
    return {
        "available": True,
        "budgeted": budgeted,
        "primaryEstimated": estimated if estimated_valid else None,
        "maxPromptTokens": max_prompt_tokens if max_prompt_tokens_valid else None,
        "repairPassCount": repair_pass_count if repair_pass_count_valid else None,
        "calls": calls,
    }


def _safe_prompt_call_label(value, *, max_tool_rounds) -> str | None:
    if type(value) is not str:
        return None
    if value in {"primary", "repair"}:
        return value
    prefix = "tool_round_"
    if not value.startswith(prefix):
        return None
    suffix = value[len(prefix) :]
    if not suffix.isdecimal():
        return None
    round_number = int(suffix)
    if round_number < 1:
        return None
    if type(max_tool_rounds) is int and max_tool_rounds > 0:
        if round_number > max_tool_rounds:
            return None
    else:
        return None
    return value


def _drive_run(client: Any, websocket, prepared_bundle_id: str) -> dict:
    websocket.send_json(_group_message(300, 200, f"/enter world {prepared_bundle_id}"))
    _receive_stage_entry_outputs(websocket)
    binding = client.get("/adapters/napcat/bindings").json()["items"][0]
    websocket.send_json(_group_message(301, 200, "/join"))
    websocket.receive_json()
    websocket.send_json(_group_message(302, 201, "/join"))
    websocket.receive_json()
    websocket.send_json(_group_message(303, 200, "I listen at the sealed wing."))
    websocket.send_json(_group_message(304, 201, "I watch the telescope stairs."))
    settle_text = "settle turn"
    websocket.send_json(_group_message(305, 200, settle_text))
    actions = [websocket.receive_json() for _ in range(6)]
    run = client.get(f"/runs/{binding['runId']}").json()
    return {
        "tableId": binding["tableId"],
        "runId": binding["runId"],
        "currentRunArtifactId": run["currentRunArtifactId"],
        "settleText": settle_text,
        "groupActions": sum(1 for action in actions if action["action"] == "send_group_msg"),
        "privateActions": sum(1 for action in actions if action["action"] == "send_private_msg"),
        "privateRoutes": [
            {
                "userId": action["params"]["user_id"],
                "message": action["params"]["message"],
            }
            for action in actions
            if action["action"] == "send_private_msg"
        ],
    }


def _drive_stage_session_routes(app: Any, websocket) -> dict:
    service = RecordingStageSessionService()
    app.state.stage_session_service = service
    app.state.floor_runtime.stage_session_service = service
    app.state.floor_runtime.stage_route_store = StageRouteBindingStore(app.state.engine)
    route_store = app.state.floor_runtime.stage_route_store
    group_id = "500"

    websocket.send_json(
        _group_message(400, 200, "/create world Haunted observatory", group_id=500)
    )
    build_group_ack = websocket.receive_json()
    build_private_link = websocket.receive_json()
    websocket.send_json(
        _group_message(
            401,
            201,
            "Keep the softer ending and add an old star chart.",
            group_id=500,
        )
    )
    group_route_after_build_entry = route_store.active_group_stage(group_id)

    websocket.send_json(
        _group_message(
            402,
            200,
            "/prepare world Use the observatory scenario.",
            group_id=500,
        )
    )
    _receive_stage_entry_outputs(websocket)
    coauthor_private_route_after_prepare = route_store.private_stage_context("201")
    websocket.send_json(
        _private_message(403, 200, "confirm my private safety line is eye injury.")
    )
    private_prepare_reply = websocket.receive_json()
    private_prepare_reply_summary = {
        "action": private_prepare_reply["action"],
        "params": private_prepare_reply["params"],
    }

    return {
        "usesStageSessions": bool(service.inbounds),
        "buildTexts": [
            inbound.text for inbound in service.inbounds if inbound.stage == "build-world"
        ],
        "buildWorkbenchGroupAck": build_group_ack["params"]["message"],
        "buildWorkbenchPrivateLinkSent": build_private_link["action"] == "send_private_msg"
        and "/build-workbench/" in build_private_link["params"]["message"],
        "groupRouteAfterBuildEntry": group_route_after_build_entry,
        "prepareTexts": [
            inbound.text for inbound in service.inbounds if inbound.stage == "prepare-world"
        ],
        "coauthorPrivateRouteAfterPrepare": coauthor_private_route_after_prepare,
        "groupRouteAfterPrepare": route_store.active_group_stage(group_id),
        "privateRouteAfterPrepare": list(route_store.private_stage_context("200") or []),
        "privatePrepareReply": private_prepare_reply_summary,
    }


def _receive_stage_entry_outputs(websocket) -> dict:
    websocket.receive_json()
    websocket.receive_json()
    return websocket.receive_json()


def _make_fake_skill_source(root: Path) -> Path:
    (root / "engine").mkdir(parents=True, exist_ok=True)
    for skill_name in ("build-world", "prepare-world", "run-world"):
        skill_dir = root / "skills" / skill_name
        skill_dir.mkdir(parents=True, exist_ok=True)
        (skill_dir / "SKILL.md").write_text(skill_name, encoding="utf-8")
    log_file = root / "engine-calls.jsonl"
    (root / "engine" / "validate.py").write_text(
        "import json, sys\n"
        f"open({str(log_file)!r}, 'a', encoding='utf-8').write(json.dumps("
        "{'tool': 'validate', 'args': sys.argv[1:]}, ensure_ascii=False) + '\\n')\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    (root / "engine" / "bundle.py").write_text(
        "import json, sys\n"
        f"open({str(log_file)!r}, 'a', encoding='utf-8').write(json.dumps("
        "{'tool': 'bundle', 'args': sys.argv[1:]}, ensure_ascii=False) + '\\n')\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    return root


def _group_message(
    message_id: int,
    user_id: int,
    raw_message: str,
    *,
    group_id: int = 100,
) -> dict:
    return {
        "post_type": "message",
        "message_type": "group",
        "group_id": group_id,
        "user_id": user_id,
        "message_id": message_id,
        "raw_message": raw_message,
    }


def _private_message(message_id: int, user_id: int, raw_message: str) -> dict:
    return {
        "post_type": "message",
        "message_type": "private",
        "user_id": user_id,
        "message_id": message_id,
        "raw_message": raw_message,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run offline NapCat flow smoke.")
    parser.add_argument("--root", help="Optional output root for smoke artifacts.")
    parser.add_argument("--pretty", action="store_true", help="Print indented JSON.")
    args = parser.parse_args()
    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore",
            message=r"Using `httpx` with `starlette\.testclient` is deprecated.*",
        )
        report = run_offline_napcat_flow(args.root)
    print(json.dumps(report, ensure_ascii=False, indent=2 if args.pretty else None))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
