import json
from pathlib import Path
import re
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from trpg_service.ai.providers.base import ModelResponse
from trpg_service.config import Settings
from trpg_service.main import create_app
from trpg_service.stage_sessions.build_bundle_tools import StageBuildBundleTools
from trpg_service.stage_sessions.build_ledger_tools import StageBuildLedgerTools
from trpg_service.stage_sessions.build_tools import StageBuildTools
from trpg_service.stage_sessions.prepare_bundle_tools import StagePrepareBundleTools
from trpg_service.stage_sessions.prepare_draft_tools import StagePrepareDraftTools


class PurposeSequencedProvider:
    def __init__(self, responses_by_purpose: dict[str, list[str]]):
        self.responses_by_purpose = responses_by_purpose
        self.requests = []
        self.counts: dict[str, int] = {}

    async def complete(self, request):
        self.requests.append(request)
        responses = self.responses_by_purpose.get(request.purpose, [])
        count = self.counts.get(request.purpose, 0)
        if count >= len(responses):
            raise AssertionError(
                f"No scripted response for purpose {request.purpose!r} "
                f"call {count + 1}; available responses: {len(responses)}"
            )
        self.counts[request.purpose] = count + 1
        return ModelResponse(text=responses[count], raw={"index": count})


@pytest.mark.asyncio
async def test_purpose_sequenced_provider_fails_when_response_script_is_exhausted():
    provider = PurposeSequencedProvider({"build-world": ["first response"]})
    request = SimpleNamespace(purpose="build-world")

    first = await provider.complete(request)

    assert first.text == "first response"
    with pytest.raises(
        AssertionError,
        match="build-world.*call.*2.*available.*1",
    ):
        await provider.complete(request)


@pytest.mark.asyncio
async def test_purpose_sequenced_provider_fails_when_purpose_is_unconfigured():
    provider = PurposeSequencedProvider({"build-world": ["first response"]})

    with pytest.raises(
        AssertionError,
        match="prepare-world.*call.*1.*available.*0",
    ):
        await provider.complete(SimpleNamespace(purpose="prepare-world"))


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
            trpg_db_url=f"sqlite:///{tmp_path / 'source-parity.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            model_provider="fake",
        )
    )


def install_lightweight_stage_tools(app, artifact_root: Path) -> None:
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
    app.state.stage_session_service.tool_handlers.update(
        StagePrepareDraftTools(
            validation_bridge=JsonPayloadValidationBridge()
        ).tool_handlers()
    )
    app.state.stage_session_service.tool_handlers.update(
        StagePrepareBundleTools(
            engine=app.state.engine,
            artifact_root=artifact_root,
            validation_bridge=AlwaysOkValidationBridge(),
            bundle_bridge=AlwaysOkBundleBridge(),
        ).tool_handlers()
    )


def group_message(message_id: int, text: str, user_id: int = 200) -> dict:
    return {
        "post_type": "message",
        "message_type": "group",
        "group_id": 100,
        "user_id": user_id,
        "message_id": message_id,
        "raw_message": text,
    }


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
                    "name": "Gate Envoy",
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


def build_world_responses() -> list[str]:
    scenario = stage_build_playable_scenario()
    return [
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
                        "sourceEventIds": ["101"],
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
                        "sourceEventIds": ["101"],
                    },
                    {
                        "id": "confirm_timeline",
                        "tool": "record_build_confirmation",
                        "category": "milestone",
                        "kind": "default_timeline",
                        "status": "confirmed",
                        "summary": "Author accepted the default timeline.",
                        "draftId": "draft_scn_1",
                        "sourceEventIds": ["101"],
                    },
                    {
                        "id": "confirm_beats",
                        "tool": "record_build_confirmation",
                        "category": "milestone",
                        "kind": "beats_details_sea",
                        "status": "confirmed",
                        "summary": "Author accepted the beats and details.",
                        "draftId": "draft_scn_1",
                        "sourceEventIds": ["101"],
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
                        "sourceEventIds": ["101"],
                    },
                    {
                        "id": "confirm_difficulty",
                        "tool": "record_build_confirmation",
                        "category": "required",
                        "kind": "difficulty-presets",
                        "status": "confirmed",
                        "summary": "Author accepted the difficulty presets.",
                        "draftId": "draft_scn_1",
                        "sourceEventIds": ["101"],
                    },
                    {
                        "id": "confirm_rules",
                        "tool": "record_build_confirmation",
                        "category": "required",
                        "kind": "rules-full-mechanics",
                        "status": "not-applicable",
                        "summary": "No custom rule package applies to this scenario.",
                        "draftId": "draft_scn_1",
                        "sourceEventIds": ["101"],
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
                        "sourceEventIds": ["101"],
                        "checks": {
                            "coreFactsChecklist": "passed",
                            "sourceRecall": "passed",
                            "claimPrecision": "passed",
                            "generatedConfirmedBasis": "passed",
                            "pendingReview": "passed",
                        },
                        "issues": [],
                    },
                ]
            },
            ensure_ascii=False,
        ),
        "Dragon Gate is ready for owner review.",
        json.dumps(
            {
                "toolRequests": [
                    {
                        "id": "seal_1",
                        "tool": "seal_scenario_bundle",
                        "draftId": "draft_scn_1",
                        "bundleId": "dragon-gate",
                        "sealId": "source-parity-scenario",
                    },
                ]
            },
            ensure_ascii=False,
        ),
        "Dragon Gate has been sealed for prepare-world.",
    ]


def prepare_world_responses(scenario_artifact_id: str) -> list[str]:
    return [
        json.dumps(
            {
                "toolRequests": [
                    {
                        "id": "select_1",
                        "tool": "select_scenario_bundle",
                        "artifactId": scenario_artifact_id,
                    },
                    {
                        "id": "read_lobby_1",
                        "tool": "read_scenario_lobby",
                        "artifactId": scenario_artifact_id,
                    },
                ]
            },
            ensure_ascii=False,
        ),
        json.dumps(
            {
                "toolRequests": [
                    {
                        "id": "pc_1",
                        "tool": "save_player_character_draft",
                        "pcId": "pc_lan",
                        "castingOptionRef": "envoy",
                        "seatId": "s1",
                        "reviewStatus": "confirmed",
                        "confirmationSummary": "Lan is confirmed as the gate envoy.",
                        "confirmationSourceEventIds": ["102"],
                        "sourceEventIds": ["102"],
                        "character": {
                            "id": "pc_lan",
                            "name": "Lan",
                            "stats": {"fire": 1},
                        },
                    },
                    {
                        "id": "seat_1",
                        "tool": "assign_prepare_seat",
                        "seatId": "s1",
                        "pcId": "pc_lan",
                        "displayName": "Lan",
                        "platform": "napcat",
                        "userId": "200",
                        "sourceEventIds": ["102"],
                    },
                    {
                        "id": "choices_1",
                        "tool": "save_table_choices",
                        "selectedDifficulty": "normal",
                        "selectedOptionalRules": [],
                        "sourceEventIds": ["102"],
                    },
                ]
            },
            ensure_ascii=False,
        ),
        json.dumps(
            {
                "toolRequests": [
                    {
                        "id": "safety_1",
                        "tool": "save_safety_draft",
                        "stopSignal": "pause",
                        "lines": [],
                        "veils": [],
                        "sourceEventIds": ["102"],
                    },
                    {
                        "id": "table_confirm_1",
                        "tool": "record_table_confirmation",
                        "summary": "Table choices, seat, and safety are confirmed.",
                        "sourceEventIds": ["102"],
                    },
                ]
            },
            ensure_ascii=False,
        ),
        json.dumps(
            {
                "toolRequests": [
                    {
                        "id": "assemble_1",
                        "tool": "assemble_session_draft",
                        "draftId": "draft_session_1",
                        "title": "Dragon Gate Table",
                        "sourceEventIds": ["102"],
                    },
                    {
                        "id": "validate_1",
                        "tool": "validate_session_draft",
                        "draftId": "draft_session_1",
                    },
                    {
                        "id": "seal_1",
                        "tool": "seal_prepared_bundle",
                        "draftId": "draft_session_1",
                        "bundleId": "dragon-gate-table",
                        "sealId": "source-parity-prepared",
                    },
                ]
            },
            ensure_ascii=False,
        ),
        "Dragon Gate table is sealed for run-world.",
    ]


def run_world_responses(prepared_artifact_id: str) -> list[str]:
    return [
        json.dumps(
            {
                "toolRequests": [
                    {
                        "id": "select_1",
                        "tool": "select_prepared_bundle",
                        "artifactId": prepared_artifact_id,
                    },
                    {
                        "id": "read_1",
                        "tool": "read_prepared_bundle_context",
                        "artifactId": prepared_artifact_id,
                    },
                    {
                        "id": "start_1",
                        "tool": "start_run_from_prepared_bundle",
                        "artifactId": prepared_artifact_id,
                    },
                ]
            },
            ensure_ascii=False,
        ),
        "The dragon gate opens.",
    ]


def run_responses() -> list[str]:
    return [
        json.dumps(
            {
                "deliveries": [
                    {
                        "audience": "public",
                        "text": "The council lanterns flare over the gate.",
                    },
                    {
                        "audience": "private",
                        "seatKeys": ["s1"],
                        "text": "Only Lan hears the hinge whisper.",
                    },
                ]
            },
            ensure_ascii=False,
        )
    ]


def messages_json(provider: PurposeSequencedProvider) -> str:
    return json.dumps(
        [request.messages for request in provider.requests],
        ensure_ascii=False,
        sort_keys=True,
        default=str,
    )


def consume_build_workbench_link(client: TestClient, private_link: dict) -> dict:
    message = private_link["params"]["message"]
    match = re.search(r"/build-workbench/([^?\s]+)\?token=(bw_[^\s]+)", message)
    assert match is not None
    stage_session_id, token = match.groups()
    response = client.post(
        "/build-workbench/api/auth/consume-token",
        json={"token": token},
    )
    assert response.status_code == 200
    session = response.json()["session"]
    assert session["stageSessionId"] == stage_session_id
    return {"stageSessionId": stage_session_id, "token": token}


def accept_current_review_blocks(client: TestClient, token: str) -> None:
    headers = {"X-Build-Workbench-Token": token}
    response = client.get("/build-workbench/api/review-blocks", headers=headers)
    assert response.status_code == 200
    for block in response.json()["reviewBlocks"]:
        block_id = block["id"]
        shown = client.post(
            f"/build-workbench/api/review-blocks/{block_id}/shown",
            json={"eventId": f"evt_show_{block_id}"},
            headers=headers,
        )
        assert shown.status_code == 200
        accepted = client.post(
            f"/build-workbench/api/review-blocks/{block_id}/decision",
            json={
                "decision": "accepted",
                "note": "Owner accepted this review block.",
                "eventId": f"evt_accept_{block_id}",
            },
            headers=headers,
        )
        assert accepted.status_code == 200


def receive_stage_entry_output(websocket) -> dict:
    websocket.receive_json()
    websocket.receive_json()
    return websocket.receive_json()


def test_source_skill_parity_flow_uses_ai_led_stage_sessions_and_real_artifact_handoff(
    tmp_path,
):
    app = make_app(tmp_path)
    install_lightweight_stage_tools(app, tmp_path / "artifacts")
    app.state.stage_session_service.max_tool_rounds = 5

    provider = PurposeSequencedProvider({"build-world": build_world_responses()})
    app.state.stage_session_service.provider = provider
    app.state.floor_runtime.provider = provider

    client = TestClient(app)
    with client.websocket_connect("/ws/napcat") as websocket:
        websocket.send_json(
            group_message(
                101,
                "/create world Build a playable dragon gate scenario.",
            )
        )
        created = websocket.receive_json()
        private_link = websocket.receive_json()
        workbench_auth = consume_build_workbench_link(client, private_link)
        build_response = client.post(
            "/build-workbench/api/messages",
            json={
                "text": "Build a playable dragon gate scenario.",
                "stageSessionId": workbench_auth["stageSessionId"],
            },
            headers={"X-Build-Workbench-Token": workbench_auth["token"]},
        )
        assert build_response.status_code == 200
        accept_current_review_blocks(client, workbench_auth["token"])
        seal_response = client.post(
            "/build-workbench/api/messages",
            json={
                "text": "Seal the reviewed Dragon Gate scenario.",
                "stageSessionId": workbench_auth["stageSessionId"],
            },
            headers={"X-Build-Workbench-Token": workbench_auth["token"]},
        )
        assert seal_response.status_code == 200
        scenario_artifact_id = app.state.stage_session_service.workspace[
            "buildWorkspace"
        ]["sealedScenarioBundle"]["artifactId"]

        provider.responses_by_purpose["prepare-world"] = prepare_world_responses(
            scenario_artifact_id
        )
        websocket.send_json(
            group_message(
                102,
                f"/prepare world Seat Lan and prepare {scenario_artifact_id}.",
            )
        )
        prepared = receive_stage_entry_output(websocket)
        prepared_artifact_id = app.state.stage_session_service.workspace[
            "prepareWorkspace"
        ]["sealedPreparedBundle"]["artifactId"]

        provider.responses_by_purpose["run-world"] = run_world_responses(
            prepared_artifact_id
        )
        provider.responses_by_purpose["run"] = run_responses()
        websocket.send_json(
            group_message(
                103,
                f"/enter world Start the prepared table {prepared_artifact_id}.",
            )
        )
        entered = receive_stage_entry_output(websocket)
        websocket.send_json(group_message(104, "I inspect the dragon gate."))
        websocket.send_json(group_message(105, "/go"))
        run_lead_in = websocket.receive_json()
        public = websocket.receive_json()
        private = websocket.receive_json()

    bindings = client.get("/adapters/napcat/bindings").json()["items"]

    assert created["action"] == "send_group_msg"
    assert "bw_" not in created["params"]["message"]
    assert private_link["action"] == "send_private_msg"
    assert "/build-workbench/" in private_link["params"]["message"]
    assert prepared["action"] == "send_group_msg"
    assert entered["action"] == "send_group_msg"
    assert [request.purpose for request in provider.requests] == [
        "build-world",
        "build-world",
        "build-world",
        "build-world",
        "build-world",
        "build-world",
        "build-world",
        "prepare-world",
        "prepare-world",
        "prepare-world",
        "prepare-world",
        "prepare-world",
        "run-world",
        "run-world",
        "run",
    ]
    assert "trpg build draft" not in messages_json(provider)
    assert scenario_artifact_id.startswith("art_")
    assert prepared_artifact_id.startswith("art_")
    assert scenario_artifact_id in messages_json(provider)
    assert prepared_artifact_id in messages_json(provider)
    assert bindings[0]["groupId"] == "100"
    assert run_lead_in["action"] == "send_group_msg"
    assert public["action"] == "send_group_msg"
    assert public["params"]["message"] == "The council lanterns flare over the gate."
    assert private["action"] == "send_private_msg"
    assert private["params"] == {
        "user_id": 200,
        "message": "Only Lan hears the hinge whisper.",
    }
