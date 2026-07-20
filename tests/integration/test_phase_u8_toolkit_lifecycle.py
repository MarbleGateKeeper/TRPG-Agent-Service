from __future__ import annotations

import asyncio
import hashlib
import json
import re
from contextlib import ExitStack, closing
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import timedelta
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.integration.test_build_workbench_api import (
    FakeNotificationDispatcher,
    _confirm_all_review_units,
    authenticate_owner,
    create_stage_session,
    freeze_workbench_time,
    issue_owner_token,
    ready_scenario_workspace,
)
from tests.integration.test_phase_u8_freeform_lifecycle import (
    AUDIT_SECRET,
    GM_RUNTIME_CANARY,
    GROUP_RUNTIME_CANARY,
    MAIN_GROUP_SECRET,
    REVEAL_CANARY,
    LifecycleContext,
    OpenPrepareResult,
    RunArtifactResult,
    _current_artifact_id,
    _current_run_state,
    _expect_json,
    _normalized_table_surface,
    _phase_evolution_profiles_post_settlement_projection,
    _phase_run_empty_stack_artifact,
    _phase_settle_growth_awards,
    _phase_terminal_surfaces_archive_adoption,
)
from tests.support.phase_u8_run_parity import (
    AUTHOR_QQ,
    CASTING_SECRET,
    FORGED_NUMERIC_TRACE,
    GROUP_ID,
    HOST_QQ,
    OUTSIDER_QQ,
    PLAYER_QQ,
    DeterministicLifecycleProvider,
    FixedClock,
    create_u8_app,
    group_event,
    install_provider,
    login,
    provision,
)
from tests.unit.test_build_bundle_tools import (
    _ready_workspace_with_current_playability_records,
    flexible_scenario_draft,
)
from trpg_service.adapters.napcat.onebot_events import NormalizedNapCatEvent
from trpg_service.ai.providers.base import ModelRequest, ModelResponse
from trpg_service.artifact_packages import ArtifactPackageReader, AudienceContext
from trpg_service.build_workbench.playability import canonical_content_hash
from trpg_service.records.service import _resource_id as record_resource_id
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import NapCatBindingRecord, SeatBindingRecord

WORLDGEN_PROTOCOL_CANARY = "TOOLKIT_WORLDGEN_PROTOCOL_CANARY"
TOOLKIT_GENERATED_RUN_CANARY = "TOOLKIT_GENERATED_RUN_CANARY"
OTHER_SEAT_PRIVATE_CANARY = "TOOLKIT_OTHER_SEAT_PRIVATE_CANARY"
TOOLKIT_BRIEF = "Generate the road together from the protocol prompts."
GENERATION_DOCUMENT = "generation/generation-contract.json"


@dataclass(frozen=True)
class SealedToolkitWorld:
    app: object
    author: object
    author_password: str
    series: object
    scenario: object
    version: object
    generation_contract: dict
    seal_payload: dict


@dataclass(frozen=True)
class ImportedToolkitChain:
    scenario: object
    version: object
    second_scenario: object
    second_version: object


@dataclass
class ToolkitLifecycleProvider(DeterministicLifecycleProvider):
    protocol_run_requests: list[ModelRequest] = field(default_factory=list)

    async def complete(self, request: ModelRequest) -> ModelResponse:
        if request.purpose != "run":
            response = await super().complete(request)
            return ModelResponse(
                text=response.text,
                raw={"fixture": "phase-u8-toolkit"},
                tool_calls=list(response.tool_calls or []),
                usage={"inputTokens": 0, "outputTokens": 0},
            )
        self.requests.append(request)
        run_id = str(request.metadata.get("runId") or "")
        if run_id not in self.table_id_by_run_id:
            raise AssertionError(f"run table not configured for run {run_id}")
        table_id = self.table_id_by_run_id[run_id]
        runtime_context = _request_runtime_context(request)
        if WORLDGEN_PROTOCOL_CANARY not in json.dumps(
            runtime_context,
            ensure_ascii=False,
        ):
            raise AssertionError("toolkit protocol missing from run context")
        self.protocol_run_requests.append(request)
        tool_results = runtime_context.get("toolResults")
        if not isinstance(tool_results, list) or not tool_results:
            return _json_response(
                {
                    "toolRequests": [
                        {
                            "id": "numeric-u8-1",
                            "tool": "resolve_numeric",
                            "expression": "2d6+1",
                            "editPath": "party[0].sheet.resolve",
                        }
                    ]
                }
            )
        numeric_result = tool_results[0]
        seat_keys = self.seat_keys_by_table[table_id]
        return _json_response(
            {
                "deliveries": [
                    {"audience": "public", "text": "FREEFORM_PUBLIC_RUN_CANARY"},
                    {"audience": "public", "text": TOOLKIT_GENERATED_RUN_CANARY},
                    *[
                        {
                            "audience": "private",
                            "seatKeys": [seat_key],
                            "text": f"FREEFORM_PRIVATE_RUN_CANARY_{index}",
                        }
                        for index, seat_key in enumerate(seat_keys, start=1)
                    ],
                ],
                "numericFallbackTrace": [
                    {
                        "status": FORGED_NUMERIC_TRACE,
                        "editPath": "party[0].sheet.resolve",
                        "result": 999,
                    }
                ],
                "runStatePatch": {
                    "edits": [
                        {
                            "op": "set",
                            "path": "party[0].sheet.resolve",
                            "value": numeric_result["result"],
                        }
                    ]
                },
            }
        )


def _json_response(payload: dict) -> ModelResponse:
    return ModelResponse(
        text=json.dumps(payload, ensure_ascii=False),
        raw={"fixture": "phase-u8-toolkit"},
        tool_calls=[],
        usage={"inputTokens": 0, "outputTokens": 0},
    )


def _request_runtime_context(request: ModelRequest) -> dict:
    for message in reversed(request.messages):
        content = message.get("content")
        if not isinstance(content, str):
            continue
        try:
            payload = json.loads(content)
        except json.JSONDecodeError:
            continue
        runtime_context = payload.get("runtimeContext") if isinstance(payload, dict) else None
        if isinstance(runtime_context, dict):
            return runtime_context
    raise AssertionError("runtime context missing from provider request")


def _toolkit_scenario() -> dict:
    scenario = flexible_scenario_draft("toolkit-generator")
    scenario["meta"].pop("endingPosture", None)
    scenario["meta"]["worldGenProtocol"]["facilitationKit"] = {
        "yesAndProtocol": (
            "Accept an offer, ground its details, and preserve "
            f"{WORLDGEN_PROTOCOL_CANARY}."
        )
    }
    scenario["playerSetup"] = {
        "briefSpoilerFree": TOOLKIT_BRIEF,
        "castingOptions": [
            {
                "id": "toolkit-road-wanderer",
                "label": "Toolkit Road Wanderer",
                "kind": "self-build",
                "secretObjective": {"goal": CASTING_SECRET},
            }
        ],
    }
    return scenario


def _ready_toolkit_workspace(clock: FixedClock, monkeypatch) -> dict:
    monkeypatch.setattr(
        "trpg_service.build_workbench.review_units._now",
        lambda: clock().isoformat(),
    )
    scenario = _toolkit_scenario()
    quality_workspace = _ready_workspace_with_current_playability_records(
        include_generation_contract=True,
        scenario=scenario,
    )
    workspace = ready_scenario_workspace()
    draft = workspace["draftVersions"][0]
    draft["title"] = "Toolkit Open Road"
    draft["content"] = scenario
    draft["contentHash"] = canonical_content_hash(scenario)
    workspace["buildWorkbench"]["playability"] = deepcopy(
        quality_workspace["buildWorkbench"]["playability"]
    )
    for report in workspace["buildWorkbench"]["playability"][
        "semanticGateReports"
    ]:
        report["evaluatedAt"] = clock().isoformat()
    _confirm_all_review_units(workspace)
    review_events = workspace["buildWorkbench"]["reviewEvents"]
    assert review_events
    assert {event["createdAt"] for event in review_events} == {
        clock().isoformat()
    }
    return workspace


def _seal_toolkit_world(
    client: TestClient,
    monkeypatch,
    clock: FixedClock,
) -> SealedToolkitWorld:
    app = client.app
    production_dispatcher = app.state.napcat_dispatcher
    notification_dispatcher = FakeNotificationDispatcher()
    app.state.napcat_dispatcher = notification_dispatcher
    provisioned = app.state.account_service.provision(
        AUTHOR_QQ,
        now=clock.advance(minutes=-1),
    )
    assert provisioned.initial_password is not None
    author = provisioned.account
    series = app.state.library_service.create_series(
        author.id,
        name="Toolkit Open Road Chronicle",
        summary="A generator toolkit proved through the complete runtime lifecycle.",
        now=clock.advance(minutes=1),
    )
    app.state.library_service.create_canon_node(
        author.id,
        series.id,
        parent_id=None,
        title="Toolkit Open Road Mainline",
        anchored_stack=[],
        accumulated_overlays=[],
        openable=True,
        now=clock.advance(minutes=1),
    )
    scenario = app.state.library_service.create_scenario(
        author.id,
        name="Toolkit Open Road",
        summary="Generate the road through a pinned world protocol.",
        series_id=series.id,
        evolution_profile="full",
        now=clock.advance(minutes=1),
    )
    workspace = _ready_toolkit_workspace(clock, monkeypatch)
    generation_contract = deepcopy(
        workspace["buildWorkbench"]["playability"]["generationContracts"][0]
    )
    session_data = workspace["buildWorkbench"]["session"]
    session_data.update(
        {
            "groupId": GROUP_ID,
            "ownerUserId": AUTHOR_QQ,
            "lastActivityAt": clock().isoformat(),
            "activeIdleExpiresAt": (clock() + timedelta(days=2)).isoformat(),
            "artifactRetentionExpiresAt": (clock() + timedelta(days=30)).isoformat(),
            "materialRetentionExpiresAt": (clock() + timedelta(days=30)).isoformat(),
        }
    )
    timestamp_years = set(
        re.findall(
            r'"(\d{4})-\d{2}-\d{2}T',
            json.dumps(workspace, ensure_ascii=False),
        )
    )
    assert timestamp_years == {str(clock().year)}
    workspace["buildWorkspace"]["draftArtifacts"] = {
        "scenario": {
            "draftId": "draft_scn_1",
            "version": 1,
            "title": "Toolkit Open Road",
        }
    }
    workspace["buildWorkbench"]["platformTarget"] = {
        "productType": "scenario",
        "entityId": scenario.id,
    }
    create_stage_session(
        client,
        group_id=GROUP_ID,
        owner_user_id=AUTHOR_QQ,
        workspace=workspace,
    )
    freeze_workbench_time(monkeypatch, clock())
    authenticate_owner(client, issue_owner_token(client, group_id=GROUP_ID))

    try:
        response = client.post(
            "/build-workbench/api/seal",
            json={"productType": "scenario", "draftId": "draft_scn_1"},
        )
    finally:
        app.state.napcat_dispatcher = production_dispatcher

    assert response.status_code == 200, response.text
    assert [item["groupId"] for item in notification_dispatcher.group_messages] == [
        GROUP_ID
    ]
    payload = response.json()
    assert payload["rowNative"]["status"] == "materialized"
    assert payload["rowNative"]["entityId"] == scenario.id
    version = app.state.scenario_store.get_version(payload["rowNative"]["versionId"])
    assert version is not None
    app.state.library_service.set_publish_level(
        author.id,
        "scenario",
        scenario.id,
        "public",
        now=clock.advance(minutes=1),
    )
    app.state.library_service.set_publish_level(
        author.id,
        "series",
        series.id,
        "public",
        now=clock.advance(minutes=1),
    )
    return SealedToolkitWorld(
        app=app,
        author=author,
        author_password=provisioned.initial_password,
        series=series,
        scenario=scenario,
        version=version,
        generation_contract=generation_contract,
        seal_payload=payload,
    )


def _sealed_package_bytes(client: TestClient, world: SealedToolkitWorld) -> bytes:
    artifact_id = world.seal_payload["scenarioBundle"]["artifactId"]
    download = client.get(f"/build-workbench/api/artifacts/{artifact_id}/download")
    assert download.status_code == 200, download.text
    return download.content


def _assert_toolkit_seal_and_secret_projections(
    app,
    world: SealedToolkitWorld,
    package_bytes: bytes,
) -> dict:
    with ZipFile(BytesIO(package_bytes), "r") as archive:
        package_document = json.loads(archive.read("package.json").decode("utf-8"))
        scenario = json.loads(archive.read("content/scenario.json").decode("utf-8"))
        lobby = json.loads(archive.read("content/lobby.json").decode("utf-8"))
        player_setup = json.loads(
            archive.read("content/player-setup.json").decode("utf-8")
        )
        generation_contract = json.loads(
            archive.read("generation/generation-contract.json").decode("utf-8")
        )

    assert scenario["meta"]["contentMode"] == "toolkit-generator"
    assert "endingPosture" not in scenario["meta"]
    protocol = scenario["meta"]["worldGenProtocol"]
    assert WORLDGEN_PROTOCOL_CANARY in json.dumps(protocol, ensure_ascii=False)
    assert lobby["contentMode"] == "toolkit-generator"
    assert lobby["briefSpoilerFree"] == TOOLKIT_BRIEF
    assert lobby["worldGenProtocol"] == protocol
    public_casting = {
        "id": "toolkit-road-wanderer",
        "label": "Toolkit Road Wanderer",
        "kind": "self-build",
    }
    assert scenario["playerSetup"]["castingOptions"] == [
        {**public_casting, "secretObjective": {"goal": CASTING_SECRET}}
    ]
    for projection in (lobby, player_setup):
        assert CASTING_SECRET not in json.dumps(projection, ensure_ascii=False)
    assert lobby["castingOptions"] == [public_casting]
    assert player_setup["playerSetup"]["castingOptions"] == [public_casting]

    members = {member["id"]: member for member in package_document["members"]}
    generation_member = members["quality.generation-contract"]
    assert generation_member["role"] == "generation-contract"
    assert generation_member["path"] == "generation/generation-contract.json"
    assert generation_member["audiences"] == [{"audience": "group"}]
    assert generation_contract == world.generation_contract
    assert generation_contract["contentHash"] == canonical_content_hash(scenario)
    assert {
        item["ref"] for item in package_document["readProfiles"]["prepare"]["read"]
    } >= {"quality.generation-contract"}
    assert {
        item["ref"] for item in package_document["readProfiles"]["run"]["read"]
    } >= {"quality.generation-contract"}

    row_lobby = app.state.content_entry_service.reassemble(world.version.id, "lobby")
    row_player_setup = app.state.content_entry_service.reassemble(
        world.version.id,
        "player-setup",
    )
    for projection in (row_lobby, row_player_setup):
        assert CASTING_SECRET not in json.dumps(projection, ensure_ascii=False)
    assert row_lobby["worldGenProtocol"] == protocol
    assert row_lobby["castingOptions"] == [public_casting]
    assert row_player_setup["playerSetup"]["castingOptions"] == [public_casting]
    return {
        "scenario": scenario,
        "lobby": lobby,
        "playerSetup": player_setup,
        "generationContract": deepcopy(world.generation_contract),
        "protocol": protocol,
        "publicCasting": public_casting,
    }


def _bound_payload(bound) -> object:
    if bound.entry.payload_kind == "text":
        return bound.entry.payload_text
    if bound.entry.payload_kind == "blob":
        return bound.entry.payload_blob
    return bound.entry.payload_json


def _generation_row_snapshot(app, version_id: str) -> list[dict]:
    return [
        {
            "document": item.binding.document,
            "documentKey": item.binding.document_key,
            "documentRole": item.binding.document_role,
            "position": item.binding.position,
            "audience": list(item.binding.audience),
            "payload": deepcopy(_bound_payload(item)),
        }
        for item in app.state.content_entry_store.entries_for_version(version_id)
        if item.binding.document == GENERATION_DOCUMENT
    ]


def _import_derive_reimport(
    tmp_path: Path,
    app,
    author_client: TestClient,
    world: SealedToolkitWorld,
    package_bytes: bytes,
    expected: dict,
    clock: FixedClock,
) -> ImportedToolkitChain:
    imported_response = author_client.post(
        "/platform/api/author/import",
        files={
            "file": (
                "toolkit-open-road.artifact-package.zip",
                package_bytes,
                "application/zip",
            )
        },
    )
    assert imported_response.status_code == 201, imported_response.text
    imported_payload = imported_response.json()
    imported_scenario = app.state.scenario_store.get(imported_payload["entity"]["id"])
    assert imported_scenario is not None
    imported_version = app.state.scenario_store.latest_version(imported_scenario.id)
    assert imported_version is not None
    imported_scenario_document = app.state.content_entry_service.reassemble(
        imported_version.id,
        "scenario",
    )
    imported_lobby = app.state.content_entry_service.reassemble(
        imported_version.id,
        "lobby",
    )
    imported_player_setup = app.state.content_entry_service.reassemble(
        imported_version.id,
        "player-setup",
    )
    imported_generation = app.state.content_entry_service.reassemble(
        imported_version.id,
        GENERATION_DOCUMENT,
    )
    assert imported_scenario_document["meta"]["contentMode"] == "toolkit-generator"
    assert imported_lobby["worldGenProtocol"] == expected["protocol"]
    assert imported_generation == expected["generationContract"]
    for projection in (imported_lobby, imported_player_setup):
        assert CASTING_SECRET not in json.dumps(projection, ensure_ascii=False)
    generation_rows = _generation_row_snapshot(app, imported_version.id)
    assert generation_rows
    assert generation_rows == sorted(
        generation_rows,
        key=lambda item: item["position"],
    )
    assert {item["documentRole"] for item in generation_rows} == {
        "generation-contract"
    }
    assert {tuple(item["audience"]) for item in generation_rows} == {("group",)}

    derived_response = author_client.get(
        f"/platform/api/author/artifacts/by-version/{imported_version.id}/download"
    )
    assert derived_response.status_code == 200, derived_response.text
    derived_path = tmp_path / "toolkit-derived.artifact-package.zip"
    derived_path.write_bytes(derived_response.content)
    reader = ArtifactPackageReader(derived_path)
    reader.validate_metadata()
    members = reader.all_members()
    assert [member.id for member in members] == sorted(member.id for member in members)
    service_audience = AudienceContext(roles=frozenset({"service"}))
    derived_generation = []
    for member in members:
        chunking = member.chunking or {}
        if chunking.get("document") != GENERATION_DOCUMENT:
            continue
        result = reader.read_member(member.id, service_audience)
        payload = (
            result.json
            if member.media_type == "application/json"
            or member.media_type.endswith("+json")
            else result.text
            if member.media_type.startswith("text/")
            else result.bytes
        )
        derived_generation.append(
            {
                "document": chunking["document"],
                "documentKey": chunking["documentKey"],
                "documentRole": member.role,
                "position": chunking["position"],
                "audience": [audience.audience for audience in member.audiences],
                "payload": deepcopy(payload),
            }
        )
    assert sorted(
        derived_generation,
        key=lambda item: item["position"],
    ) == generation_rows

    second_response = author_client.post(
        "/platform/api/author/import",
        files={
            "file": (
                derived_path.name,
                derived_response.content,
                "application/zip",
            )
        },
    )
    assert second_response.status_code == 201, second_response.text
    second_scenario = app.state.scenario_store.get(second_response.json()["entity"]["id"])
    assert second_scenario is not None
    second_version = app.state.scenario_store.latest_version(second_scenario.id)
    assert second_version is not None
    assert app.state.content_entry_service.reassemble(
        second_version.id,
        "scenario",
    ) == imported_scenario_document
    assert app.state.content_entry_service.reassemble(
        second_version.id,
        "lobby",
    ) == imported_lobby
    assert app.state.content_entry_service.reassemble(
        second_version.id,
        GENERATION_DOCUMENT,
    ) == imported_generation
    assert _generation_row_snapshot(app, second_version.id) == generation_rows
    second_player_setup = app.state.content_entry_service.reassemble(
        second_version.id,
        "player-setup",
    )
    for projection in (
        app.state.content_entry_service.reassemble(second_version.id, "lobby"),
        second_player_setup,
    ):
        assert CASTING_SECRET not in json.dumps(projection, ensure_ascii=False)

    app.state.library_service.set_publish_level(
        world.author.id,
        "scenario",
        imported_scenario.id,
        "public",
        now=clock.advance(minutes=1),
    )
    return ImportedToolkitChain(
        scenario=imported_scenario,
        version=imported_version,
        second_scenario=second_scenario,
        second_version=second_version,
    )


def _open_qq_table(
    client: TestClient,
    app,
    host,
    scenario,
    *,
    message_id: int,
):
    before = {item.id for item in app.state.play_table_store.list_by_group(GROUP_ID)}
    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            group_event(
                message_id=message_id,
                user_id=host.qq_user_id,
                text=f"/开桌 {scenario.share_code.lower()}",
            )
        )
        actions = [websocket.receive_json(), websocket.receive_json()]
    assert {action["action"] for action in actions} == {
        "send_group_msg",
        "send_private_msg",
    }
    private_action = next(
        action for action in actions if action["action"] == "send_private_msg"
    )
    assert private_action["params"]["user_id"] == int(host.qq_user_id)
    assert "/platform/tables/" in private_action["params"]["message"]
    [table] = [
        item
        for item in app.state.play_table_store.list_by_group(GROUP_ID)
        if item.id not in before
    ]
    return table


def _canonical_bytes(value) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _phase_open_prepare_toolkit(
    stack: ExitStack,
    client: TestClient,
    world: SealedToolkitWorld,
    imported: ImportedToolkitChain,
    clock: FixedClock,
) -> OpenPrepareResult:
    app = world.app
    provider = ToolkitLifecycleProvider()
    install_provider(app, provider)
    host, host_password = provision(app, HOST_QQ, clock)
    player, player_password = provision(app, PLAYER_QQ, clock)
    outsider, outsider_password = provision(app, OUTSIDER_QQ, clock)
    host_client = stack.enter_context(
        closing(login(app, host.qq_user_id, host_password))
    )
    player_client = stack.enter_context(
        closing(login(app, player.qq_user_id, player_password))
    )
    outsider_client = stack.enter_context(
        closing(login(app, outsider.qq_user_id, outsider_password))
    )
    author_client = stack.enter_context(
        closing(login(app, world.author.qq_user_id, world.author_password))
    )

    imported_qq_table = _open_qq_table(
        client,
        app,
        host,
        imported.scenario,
        message_id=31,
    )
    assert imported_qq_table.scenario_version_id == imported.version.id
    imported_web = _expect_json(
        host_client.post(
            "/platform/api/tables/open",
            json={"groupId": GROUP_ID, "shareCode": imported.scenario.share_code},
        )
    )
    assert imported_web["scenarioVersionId"] == imported.version.id
    assert imported_web["ruleStack"] == []
    assert imported_web["backgroundStack"] == []
    imported_preparation = _expect_json(
        host_client.get(f"/platform/api/tables/{imported_web['id']}/preparation")
    )
    imported_qq_preparation = _expect_json(
        host_client.get(
            f"/platform/api/tables/{imported_qq_table.id}/preparation"
        )
    )
    assert _normalized_table_surface(imported_preparation) == (
        _normalized_table_surface(imported_qq_preparation)
    )
    imported_console = _expect_json(
        host_client.get(f"/platform/api/tables/{imported_web['id']}/console")
    )
    imported_qq_console = _expect_json(
        host_client.get(f"/platform/api/tables/{imported_qq_table.id}/console")
    )
    assert _normalized_table_surface(imported_console) == _normalized_table_surface(
        imported_qq_console
    )
    imported_lobby = _expect_json(
        host_client.get(f"/platform/api/tables/{imported_web['id']}/lobby")
    )
    assert imported_lobby["contentMode"] == "toolkit-generator"
    assert WORLDGEN_PROTOCOL_CANARY in json.dumps(imported_lobby, ensure_ascii=False)
    assert imported_lobby["castingOptions"] == [
        {
            "id": "toolkit-road-wanderer",
            "label": "Toolkit Road Wanderer",
            "kind": "self-build",
        }
    ]
    assert CASTING_SECRET not in json.dumps(imported_lobby, ensure_ascii=False)

    qq_table = _open_qq_table(
        client,
        app,
        host,
        world.scenario,
        message_id=32,
    )
    assert qq_table.scenario_version_id == world.version.id
    opened = _expect_json(
        host_client.post(
            "/platform/api/tables/open",
            json={"groupId": GROUP_ID, "shareCode": world.scenario.share_code},
        )
    )
    table_id = opened["id"]
    assert opened["scenarioVersionId"] == world.version.id
    assert opened["status"] == "preparing"
    assert opened["ruleStack"] == []
    assert opened["backgroundStack"] == []
    for surface in ("preparation", "console"):
        web_surface = _expect_json(
            host_client.get(f"/platform/api/tables/{table_id}/{surface}")
        )
        qq_surface = _expect_json(
            host_client.get(f"/platform/api/tables/{qq_table.id}/{surface}")
        )
        assert _normalized_table_surface(web_surface) == _normalized_table_surface(
            qq_surface
        )
    assert (
        host_client.post(
            f"/platform/api/tables/{table_id}/invite",
            json={"qqUserId": player.qq_user_id},
        ).status_code
        == 201
    )
    assert (
        player_client.post(
            f"/platform/api/tables/{table_id}/respond",
            json={"accept": True},
        ).status_code
        == 200
    )
    seats_by_account = {
        seat.player_account_id: seat
        for seat in app.state.play_table_seat_store.seats_for(table_id)
    }
    seats = [seats_by_account[host.id], seats_by_account[player.id]]
    provider.configure_table(
        table_id,
        [seat.id for seat in seats],
        fitness=[
            {"fit": False, "issues": ["The first draft ignores the protocol."]},
            {"fit": True, "issues": []},
            {"fit": True, "issues": []},
        ],
    )

    app.state.content_entry_service.persist_entry(
        version_ref=world.version.id,
        document="runtime-public",
        document_key="road",
        payload={"text": GROUP_RUNTIME_CANARY},
        audience=["group"],
        position=20,
    )
    app.state.content_entry_service.persist_entry(
        version_ref=world.version.id,
        document="runtime-gm",
        document_key="road",
        payload={"text": GM_RUNTIME_CANARY},
        audience=["gm"],
        position=21,
    )
    for position, (document, payload, audience) in enumerate(
        (
            ("scenario-main", MAIN_GROUP_SECRET, ["group"]),
            ("audit-secret", AUDIT_SECRET, ["audit"]),
        ),
        start=22,
    ):
        app.state.content_entry_service.persist_entry(
            version_ref=world.version.id,
            document=document,
            document_key="canary",
            payload=payload,
            audience=audience,
            position=position,
        )
    app.state.content_entry_service.persist_entry(
        version_ref=world.version.id,
        document="truth",
        document_key="ending",
        payload={"text": REVEAL_CANARY},
        audience=["reveal-on-settlement"],
        position=25,
        document_role="scenario-truth",
    )
    reveal_binding = next(
        item
        for item in app.state.content_entry_store.entries_for_version(world.version.id)
        if item.binding.document == "truth"
        and item.binding.document_key == "ending"
    )
    known_reveal_resource_id = record_resource_id(
        "entry",
        reveal_binding.entry.id,
        reveal_binding.binding.version_ref,
        reveal_binding.binding.document,
        reveal_binding.binding.document_key,
    )
    lobby = _expect_json(player_client.get(f"/platform/api/tables/{table_id}/lobby"))
    qq_lobby = _expect_json(
        host_client.get(f"/platform/api/tables/{qq_table.id}/lobby")
    )
    assert lobby["contentMode"] == qq_lobby["contentMode"] == "toolkit-generator"
    assert WORLDGEN_PROTOCOL_CANARY in json.dumps(lobby, ensure_ascii=False)
    assert lobby["contentEntries"] == qq_lobby["contentEntries"]
    assert lobby["castingOptions"] == qq_lobby["castingOptions"]
    lobby_serialized = json.dumps(lobby, ensure_ascii=False)
    assert TOOLKIT_BRIEF in lobby_serialized
    assert CASTING_SECRET not in lobby_serialized
    for canary in (
        MAIN_GROUP_SECRET,
        GM_RUNTIME_CANARY,
        AUDIT_SECRET,
        REVEAL_CANARY,
    ):
        assert canary not in lobby_serialized

    cards = {}
    for account, account_client, name, sheet in (
        (
            host,
            host_client,
            "Open Road Guide",
            {"name": "Open Road Guide", "resolve": 4, "temporary": "chalk"},
        ),
        (
            player,
            player_client,
            "Open Road Wanderer",
            {"name": "Open Road Wanderer", "resolve": 5},
        ),
    ):
        created = account_client.post(
            f"/platform/api/tables/{table_id}/cards",
            json={"name": name, "sheet": sheet, "ruleVersionRef": None},
        )
        assert created.status_code == 201, created.text
        cards[account.id] = created.json()["card"]
    blocked = player_client.post(
        f"/platform/api/tables/{table_id}/ready",
        json={"ready": True},
    )
    assert blocked.status_code == 400
    assert blocked.json()["detail"] == {
        "reason": "card_unfit",
        "issues": ["The first draft ignores the protocol."],
    }
    assert (
        player_client.post(
            f"/platform/api/tables/{table_id}/ready",
            json={"ready": True},
        ).status_code
        == 200
    )
    assert (
        host_client.post(
            f"/platform/api/tables/{table_id}/ready",
            json={"ready": True},
        ).status_code
        == 200
    )
    fitness_requests = [
        request
        for request in provider.requests
        if request.purpose == "card-assist"
        and request.metadata.get("tableId") == table_id
    ]
    assert len(fitness_requests) == 3
    for request in fitness_requests:
        serialized = json.dumps(request.messages, ensure_ascii=False)
        assert TOOLKIT_BRIEF in serialized
        assert WORLDGEN_PROTOCOL_CANARY in serialized
        for canary in (
            CASTING_SECRET,
            MAIN_GROUP_SECRET,
            GM_RUNTIME_CANARY,
            AUDIT_SECRET,
            REVEAL_CANARY,
        ):
            assert canary not in serialized
    assert app.state.play_table_store.get(table_id).status == "ready"

    raw_safety = {
        host.id: "  Fade: mirrors\nNo storms  ",
        player.id: "No storms\n  Veil: falling  ",
    }
    for account, account_client in (
        (host, host_client),
        (player, player_client),
    ):
        response = account_client.post(
            f"/platform/api/tables/{table_id}/safety",
            json={"text": raw_safety[account.id]},
        )
        assert response.status_code == 200
    started = host_client.post(f"/platform/api/tables/{table_id}/start")
    assert started.status_code == 200, started.text
    assert started.json()["status"] == "active"
    snapshots_before = {
        item["cardId"]: _canonical_bytes(item["sheet"])
        for item in started.json()["snapshots"]
    }
    snapshot_hashes_before = {
        card_id: hashlib.sha256(value).hexdigest()
        for card_id, value in snapshots_before.items()
    }
    assert set(snapshots_before) == {
        cards[host.id]["id"],
        cards[player.id]["id"],
    }
    validation_cache = app.state.scenario_run_validation_store.get(world.version.id)
    assert validation_cache is not None and validation_cache.passed is True
    link = app.state.play_table_run_store.get_for_play_table(table_id)
    assert link is not None
    initial_artifact_id = _current_artifact_id(app, link.run_id)
    assert _current_run_state(app, link.run_id)["meta"]["campaignId"] == table_id
    with session_scope(app.state.engine) as session:
        binding = session.scalar(
            select(NapCatBindingRecord).where(NapCatBindingRecord.group_id == GROUP_ID)
        )
        binding_run_id = binding.run_id if binding is not None else None
        accepted_bindings = list(
            session.scalars(
                select(SeatBindingRecord).where(
                    SeatBindingRecord.table_id == link.table_id,
                    SeatBindingRecord.run_id == link.run_id,
                    SeatBindingRecord.status == "active",
                )
            )
        )
    assert binding_run_id == link.run_id
    assert len(accepted_bindings) == 2
    host_seat_key = app.state.floor_runtime.seat_binding_store.seat_key_for_run_user(
        link.table_id,
        link.run_id,
        host.qq_user_id,
    )
    assert host_seat_key is not None
    app.state.content_entry_service.persist_entry(
        version_ref=world.version.id,
        document="seat-secret",
        document_key="canary",
        payload=OTHER_SEAT_PRIVATE_CANARY,
        audience=[f"seat:{host_seat_key}"],
        position=24,
    )
    context = LifecycleContext(
        clock=clock,
        app=app,
        world=world,
        provider=provider,
        client=client,
        host=host,
        player=player,
        outsider=outsider,
        host_client=host_client,
        player_client=player_client,
        outsider_client=outsider_client,
        author_client=author_client,
    )
    return OpenPrepareResult(
        context=context,
        qq_table=qq_table,
        table_id=table_id,
        seats_by_account=seats_by_account,
        seats=tuple(seats),
        cards=cards,
        raw_safety=raw_safety,
        known_reveal_resource_id=known_reveal_resource_id,
        snapshots_before=snapshots_before,
        snapshot_hashes_before=snapshot_hashes_before,
        link=link,
        initial_artifact_id=initial_artifact_id,
    )


def _phase_run_toolkit(
    opened: OpenPrepareResult,
    monkeypatch,
) -> RunArtifactResult:
    ran = _phase_run_empty_stack_artifact(opened, monkeypatch)
    context = opened.context
    provider = context.provider
    assert isinstance(provider, ToolkitLifecycleProvider)
    initial_run_requests = [
        request
        for request in provider.requests
        if request.purpose == "run"
        and request.metadata.get("runId") == opened.link.run_id
    ]
    assert len(initial_run_requests) == 2
    initial_runtime_context = _request_runtime_context(initial_run_requests[0])
    assert OTHER_SEAT_PRIVATE_CANARY not in json.dumps(
        initial_runtime_context,
        ensure_ascii=False,
    )

    host_request_count = len(provider.requests)
    host_actions = asyncio.run(
        context.app.state.floor_runtime.process_run_events(
            [
                NormalizedNapCatEvent(
                    kind="message",
                    scope="private",
                    user_id=context.host.qq_user_id,
                    group_id=None,
                    message_id="u8-toolkit-host-private",
                    text="TOOLKIT_HOST_PRIVATE_INPUT",
                    raw={},
                ),
                NormalizedNapCatEvent(
                    kind="message",
                    scope="group",
                    user_id=context.host.qq_user_id,
                    group_id=GROUP_ID,
                    message_id="u8-toolkit-host-go",
                    text="/go",
                    raw={},
                )
            ]
        )
    )
    assert any(
        action.get("params", {}).get("message") == TOOLKIT_GENERATED_RUN_CANARY
        for action in host_actions
    )
    host_requests = [
        request
        for request in provider.requests[host_request_count:]
        if request.purpose == "run"
    ]
    assert len(host_requests) == 2
    assert OTHER_SEAT_PRIVATE_CANARY in json.dumps(
        _request_runtime_context(host_requests[0]),
        ensure_ascii=False,
    )

    player_request_count = len(provider.requests)
    player_actions = asyncio.run(
        context.app.state.floor_runtime.process_run_events(
            [
                NormalizedNapCatEvent(
                    kind="message",
                    scope="private",
                    user_id=context.player.qq_user_id,
                    group_id=None,
                    message_id="u8-toolkit-player-private",
                    text="TOOLKIT_PLAYER_PRIVATE_INPUT",
                    raw={},
                ),
                NormalizedNapCatEvent(
                    kind="message",
                    scope="group",
                    user_id=context.player.qq_user_id,
                    group_id=GROUP_ID,
                    message_id="u8-toolkit-player-go",
                    text="/go",
                    raw={},
                )
            ]
        )
    )
    assert any(
        action.get("params", {}).get("message") == TOOLKIT_GENERATED_RUN_CANARY
        for action in player_actions
    )
    requests = [
        request
        for request in provider.requests[player_request_count:]
        if request.purpose == "run"
    ]
    assert len(requests) == 2
    runtime_context = _request_runtime_context(requests[0])
    public_context = json.dumps(
        runtime_context["inlineMembers"]["playTable.public"],
        ensure_ascii=False,
    )
    gm_context = json.dumps(
        runtime_context["inlineMembers"]["playTable.gm"],
        ensure_ascii=False,
    )
    serialized_context = json.dumps(runtime_context, ensure_ascii=False)
    assert WORLDGEN_PROTOCOL_CANARY in public_context
    assert GM_RUNTIME_CANARY not in public_context
    assert GM_RUNTIME_CANARY in gm_context
    assert OTHER_SEAT_PRIVATE_CANARY not in serialized_context
    for source in opened.raw_safety.values():
        assert source not in serialized_context
    for account in (context.host, context.player):
        assert account.id not in serialized_context
        assert account.qq_user_id not in serialized_context
    for seat in opened.seats:
        assert seat.id not in serialized_context
    assert runtime_context["tableState"]["safety"] == {
        "items": ["Fade: mirrors", "No storms", "Veil: falling"]
    }
    assert runtime_context["ruleContext"]["pinnedStack"] == {
        "scenarioVersionId": context.world.version.id,
        "ruleVersionIds": [],
        "backgroundVersionIds": [],
    }
    assert len(provider.protocol_run_requests) == 6
    run_state = _current_run_state(context.app, opened.link.run_id)
    assert TOOLKIT_GENERATED_RUN_CANARY in json.dumps(
        run_state["sessionLog"],
        ensure_ascii=False,
    )
    return ran


def _story_context_payload(request: ModelRequest) -> dict:
    content = request.messages[-1].get("content")
    assert isinstance(content, str)
    payload = json.loads(content.rsplit("\n", 1)[-1])
    assert isinstance(payload, dict)
    return payload


def _assert_settlement_protocol_context(settled) -> None:
    opened = settled.ran.opened
    context = opened.context
    requests = [
        request
        for request in context.provider.requests
        if request.metadata.get("tableId") == opened.table_id
        and request.metadata.get("operation")
        in {"ending-evaluation", "ending-narrative"}
    ]
    assert [request.metadata["operation"] for request in requests] == [
        "ending-evaluation",
        "ending-narrative",
    ]
    for request in requests:
        story_context = _story_context_payload(request)
        pinned_content = json.dumps(
            story_context["pinnedContent"],
            ensure_ascii=False,
        )
        assert WORLDGEN_PROTOCOL_CANARY in pinned_content
        assert OTHER_SEAT_PRIVATE_CANARY not in pinned_content
        for source in opened.raw_safety.values():
            assert source not in pinned_content
        for account in (context.host, context.player):
            assert account.id not in pinned_content
            assert account.qq_user_id not in pinned_content
        for seat in opened.seats:
            assert seat.id not in pinned_content
        assert set(story_context["acceptedSeatIds"]) == {
            seat.id for seat in opened.seats
        }


def test_toolkit_generator_full_lifecycle_and_generation_observation(
    tmp_path: Path,
    monkeypatch,
):
    clock = FixedClock()
    app = create_u8_app(tmp_path, clock)
    assert app.state.settings.build_model_context_window_tokens == 353_400
    with ExitStack() as stack:
        client = stack.enter_context(TestClient(app, base_url="https://trpg.example"))
        world = _seal_toolkit_world(client, monkeypatch, clock)
        package_bytes = _sealed_package_bytes(client, world)
        expected = _assert_toolkit_seal_and_secret_projections(
            app,
            world,
            package_bytes,
        )
        author_client = stack.enter_context(
            closing(login(app, world.author.qq_user_id, world.author_password))
        )
        imported = _import_derive_reimport(
            tmp_path,
            app,
            author_client,
            world,
            package_bytes,
            expected,
            clock,
        )
        opened = _phase_open_prepare_toolkit(
            stack,
            client,
            world,
            imported,
            clock,
        )
        ran = _phase_run_toolkit(opened, monkeypatch)
        settled = _phase_settle_growth_awards(ran)
        _assert_settlement_protocol_context(settled)
        terminal = _phase_terminal_surfaces_archive_adoption(settled, monkeypatch)
        terminal_serialized = json.dumps(
            {
                "completion": settled.completion,
                "record": terminal.terminal_record,
                "personal": terminal.personal,
                "home": terminal.home,
                "authorTables": terminal.author_tables,
                "authorCards": terminal.author_cards,
                "audits": [audit.payload for audit in settled.audits],
                "evolution": [proposal.payload for proposal in settled.full_proposals],
            },
            ensure_ascii=False,
        )
        assert OTHER_SEAT_PRIVATE_CANARY not in terminal_serialized
        _phase_evolution_profiles_post_settlement_projection(terminal)
