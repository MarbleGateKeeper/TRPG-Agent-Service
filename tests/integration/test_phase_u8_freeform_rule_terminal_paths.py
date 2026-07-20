from __future__ import annotations

import asyncio
import json
from contextlib import ExitStack, closing
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.support.library_versions import persist_rule_package_fixture
from tests.support.packages import write_v2_rule_package
from tests.support.phase_u8_run_parity import (
    AUTHOR_QQ,
    GROUP_ID,
    HOST_QQ,
    FixedClock,
    create_u8_app,
    group_event,
    install_provider,
    login,
    provision,
)
from trpg_service.adapters.napcat.onebot_events import NormalizedNapCatEvent
from trpg_service.ai.providers.base import ModelRequest, ModelResponse
from trpg_service.runners import run_turn as run_turn_module
from trpg_service.runners.run_context import load_run_state
from trpg_service.storage.achievement_awards import AchievementAwardStore
from trpg_service.storage.artifact_paths import DatabaseArtifactPathResolver
from trpg_service.storage.db import session_scope
from trpg_service.storage.evolution_proposals import EvolutionProposalStore
from trpg_service.storage.library import AchievementDefinitionStore
from trpg_service.storage.models import (
    AchievementAwardRecord,
    ArtifactRecord,
    CardNodeRecord,
    CharacterCardRecord,
)
from trpg_service.storage.runtime_context import NapCatBindingRuntimeContextResolver
from trpg_service.storage.table_run_repository import get_run
from trpg_service.tables.achievements import (
    SYSTEM_FIRST_TABLE_ID,
    SYSTEM_FIVE_TABLES_ID,
    SYSTEM_THREE_CARD_SURVIVALS_ID,
)

RULE_A_ID = "u8b-road-a"
RULE_B_ID = "u8b-road-b"
RULE_A_MIGRATION_NOTES = "Carry resolve forward and rebuild the road defense."
SHARED_PATH = "party[0].sheet.resolve"
RULE_B_ONLY_PATH = "worldState.overlay.ruleBSeen"
RULE_A_RESULT = 11
RULE_B_RESULT = 22
RULE_A_TRACE = "U8B_RULE_A_SERVER_TRACE"
RULE_B_TRACE = "U8B_RULE_B_SERVER_TRACE"
ENDING_GROWTH = "U8B_UNCONFIRMED_ENDING_GROWTH"
SUMMARY_GROWTH = "U8B_UNCONFIRMED_SUMMARY_GROWTH"
REDACTED_LOCAL_PATH = "[redacted-local-path]"

RULE_REQUEST_SCHEMA = {
    "type": "object",
    "required": ["kind"],
    "properties": {"kind": {"type": "string"}},
}
RULE_RESULT_SCHEMA = {
    "type": "object",
    "required": ["total", "edits", "trace"],
    "properties": {
        "total": {"type": "integer"},
        "edits": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "op": {"type": "string"},
                    "path": {"type": "string"},
                    "value": {"type": "integer"},
                },
            },
        },
        "trace": {
            "type": "object",
            "properties": {
                "ruleRef": {"type": "string"},
                "trace": {
                    "type": "object",
                    "properties": {"serverAuthored": {"type": "string"}},
                },
            },
        },
    },
}

RULE_A_ENGINE_SOURCE = f'''\
def resolve(request, state):
    return {{
        "total": {RULE_A_RESULT},
        "edits": [
            {{"op": "set", "path": "{SHARED_PATH}", "value": {RULE_A_RESULT}}}
        ],
        "trace": {{
            "ruleRef": "{RULE_A_ID}.shared",
            "trace": {{"serverAuthored": "{RULE_A_TRACE}"}},
        }},
    }}


def run_examples():
    result = resolve({{"kind": "shared"}}, {{}})
    return [{{"desc": "A resolves shared path", "passed": result["total"] == {RULE_A_RESULT}}}]
'''

RULE_B_ENGINE_SOURCE = f'''\
def resolve(request, state):
    return {{
        "total": {RULE_B_RESULT},
        "edits": [
            {{"op": "set", "path": "{SHARED_PATH}", "value": {RULE_A_RESULT}}},
            {{"op": "set", "path": "{RULE_B_ONLY_PATH}", "value": {RULE_B_RESULT}}},
        ],
        "trace": {{
            "ruleRef": "{RULE_B_ID}.distinct",
            "trace": {{"serverAuthored": "{RULE_B_TRACE}"}},
        }},
    }}


def run_examples():
    result = resolve({{"kind": "distinct"}}, {{}})
    return [{{"desc": "B resolves distinct path", "passed": result["total"] == {RULE_B_RESULT}}}]
'''


@dataclass
class StackedTerminalProvider:
    requests: list[ModelRequest] = field(default_factory=list)
    run_table_by_id: dict[str, str] = field(default_factory=dict)
    seat_ids_by_table: dict[str, tuple[str, ...]] = field(default_factory=dict)
    natural_tables: set[str] = field(default_factory=set)

    def configure_run(self, run_id: str, table_id: str, seat_ids: list[str]) -> None:
        self.run_table_by_id[run_id] = table_id
        self.seat_ids_by_table[table_id] = tuple(seat_ids)

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        operation = request.metadata.get("operation")
        table_id = str(request.metadata.get("tableId") or "")
        if request.purpose == "card-assist":
            return _response({"fit": True, "issues": []})
        if request.purpose == "run":
            run_id = str(request.metadata.get("runId") or "")
            if run_id not in self.run_table_by_id:
                raise AssertionError(f"run table not configured: {run_id}")
            if not _tool_results(request):
                return _response(
                    {
                        "toolRequests": [
                            {
                                "id": "u8b-rule-a",
                                "tool": "resolve_rule",
                                "package": RULE_A_ID,
                                "request": {"kind": "shared"},
                                "state": {"forged": "MODEL_STATE_MUST_NOT_WIN"},
                            },
                            {
                                "id": "u8b-rule-b",
                                "tool": "resolve_rule",
                                "package": RULE_B_ID,
                                "request": {"kind": "distinct"},
                                "state": {"forged": "MODEL_STATE_MUST_NOT_WIN"},
                            },
                        ]
                    }
                )
            return _response(
                {
                    "deliveries": [
                        {"audience": "public", "text": "Both road rules answer."}
                    ]
                }
            )
        if request.purpose == "table-narrative" and operation == "ending-evaluation":
            seat_ids = self.seat_ids_by_table[table_id]
            if table_id in self.natural_tables:
                return _response(
                    {
                        "hasNaturalEnding": True,
                        "options": [],
                        "cardGrowthProposals": [
                            {
                                "seatId": seat_ids[0],
                                "chapter": ENDING_GROWTH,
                                "sheetDelta": {
                                    "set": {"resolve": 98},
                                    "remove": [],
                                },
                            }
                        ],
                    }
                )
            return _response(
                {
                    "hasNaturalEnding": False,
                    "options": [{"text": "Leave the road unfinished."}],
                }
            )
        if request.purpose == "table-narrative" and operation == "ending-narrative":
            return _text_response("The company leaves the unfinished road behind.")
        if request.purpose == "table-narrative" and operation == "settlement-summary":
            seat_ids = self.seat_ids_by_table[table_id]
            return _response(
                {
                    "summary": f"The road table {table_id} reaches its terminal record.",
                    "seats": [
                        {
                            "seatId": seat_id,
                            "summary": f"Experience chapter for {seat_id}.",
                            "highlights": ["Called both rule packages."],
                            "stateChanges": ["The road remembers the answer."],
                        }
                        for seat_id in seat_ids
                    ],
                    "cardGrowthProposals": [
                        {
                            "seatId": seat_id,
                            "chapter": SUMMARY_GROWTH,
                            "sheetDelta": {
                                "set": {"resolve": 99},
                                "remove": [],
                            },
                        }
                        for seat_id in seat_ids
                    ],
                }
            )
        if request.purpose == "table-narrative" and operation == "achievement-adjudication":
            return _response({"awards": []})
        if request.purpose == "table-narrative" and operation == "evolution-extraction":
            return _response({"overlay": None, "world": None})
        raise AssertionError(
            f"unhandled model request: {request.purpose}/{operation}/{table_id}"
        )


def _response(payload: dict) -> ModelResponse:
    return ModelResponse(
        text=json.dumps(payload, ensure_ascii=False),
        raw={"fixture": "u8b"},
        tool_calls=[],
        usage={"inputTokens": 0, "outputTokens": 0},
    )


def _text_response(text: str) -> ModelResponse:
    return ModelResponse(
        text=text,
        raw={"fixture": "u8b"},
        tool_calls=[],
        usage={"inputTokens": 0, "outputTokens": 0},
    )


def _tool_results(request: ModelRequest) -> list[dict]:
    for message in reversed(request.messages):
        content = message.get("content")
        if not isinstance(content, str):
            continue
        try:
            payload = json.loads(content)
        except json.JSONDecodeError:
            continue
        runtime_context = payload.get("runtimeContext") if isinstance(payload, dict) else None
        results = (
            runtime_context.get("toolResults")
            if isinstance(runtime_context, dict)
            else None
        )
        if isinstance(results, list):
            return results
    return []


def _scenario_payload(scenario_id: str, title: str) -> dict:
    return {
        "meta": {
            "scenarioId": scenario_id,
            "schemaVersion": "0.1",
            "source": "request",
            "contentMode": "freeform",
            "title": title,
            "intendedExperience": "Prove stacked freeform terminal parity.",
            "experienceProfile": {
                "anchor": "Follow the two road rules in pin order.",
                "axes": [{"axis": "exploration", "role": "dominant"}],
            },
            "scope": {
                "targetScale": "one-shot",
                "primaryCurrency": "nodes",
                "contentBudget": {},
            },
        },
        "hardConstraints": ["Use both pinned road rules."],
        "playerSetup": {
            "briefSpoilerFree": "Two road rules wait for one traveler.",
            "partySize": {
                "min": 1,
                "max": 1,
                "supportsSolo": True,
                "supportsMulti": False,
            },
            "castingOptions": [
                {
                    "id": "road-traveler",
                    "label": "Road Traveler",
                    "kind": "self-build",
                    "characterCreation": {
                        "hardRequirements": ["The traveler follows the road."],
                        "recommendedRequirements": [],
                    },
                }
            ],
        },
        "freeformContent": {"prompt": "Ask which rule owns the shared road."},
    }


def _rule_metadata(package_id: str, title: str) -> dict:
    return {
        "meta": {"id": package_id, "version": "2.0", "title": title},
        "entry": "engine.py",
        "rulesDoc": "rules.md",
        "resolveRequestSchema": RULE_REQUEST_SCHEMA,
        "resolveResultSchema": RULE_RESULT_SCHEMA,
    }


def _import_standalone_rule_artifact(
    app,
    author,
    clock: FixedClock,
    tmp_path: Path,
    *,
    package_id: str,
    title: str,
    engine_source: str,
    abi_controlled_paths: tuple[str, ...],
) -> str:
    source = write_v2_rule_package(
        tmp_path / f"{package_id}-source",
        package_id=package_id,
        engine_source=engine_source,
        manifest_content=_rule_metadata(package_id, title),
        abi_controlled_paths=abi_controlled_paths,
        request_schema=RULE_REQUEST_SCHEMA,
        result_schema=RULE_RESULT_SCHEMA,
    )
    imported = app.state.library_import_service.import_package(
        author.id,
        source,
        now=clock.advance(minutes=1),
    )
    return imported.artifact_id


def _publish_world(app, author, clock: FixedClock, tmp_path: Path):
    series = app.state.library_service.create_series(
        author.id,
        name="U8b Stacked Road Chronicle",
        now=clock.advance(minutes=1),
    )
    app.state.library_service.create_canon_node(
        author.id,
        series.id,
        parent_id=None,
        title="U8b Stacked Road Root",
        anchored_stack=[],
        accumulated_overlays=[],
        openable=True,
        now=clock.advance(minutes=1),
    )
    rule_a = app.state.library_service.create_content_package(
        author.id,
        name="Road Rule A",
        kind="rule",
        overlay=False,
        series_id=series.id,
        now=clock.advance(minutes=1),
    )
    rule_a_v1 = app.state.library_service.publish_content_package_version(
        author.id,
        rule_a.id,
        artifact_id=None,
        migration_notes=None,
        now=clock.advance(minutes=1),
    )
    persist_rule_package_fixture(
        app.state.content_entry_service,
        rule_a_v1.id,
        package_id=RULE_A_ID,
        title="Road Rule A v1",
    )
    rule_a_artifact_id = _import_standalone_rule_artifact(
        app,
        author,
        clock,
        tmp_path,
        package_id=RULE_A_ID,
        title="Road Rule A v2",
        engine_source=RULE_A_ENGINE_SOURCE,
        abi_controlled_paths=(SHARED_PATH,),
    )
    rule_a_v2 = app.state.library_service.publish_content_package_version(
        author.id,
        rule_a.id,
        artifact_id=rule_a_artifact_id,
        migration_notes=RULE_A_MIGRATION_NOTES,
        now=clock.advance(minutes=1),
    )
    rule_b = app.state.library_service.create_content_package(
        author.id,
        name="Road Rule B",
        kind="rule",
        overlay=False,
        series_id=series.id,
        now=clock.advance(minutes=1),
    )
    rule_b_artifact_id = _import_standalone_rule_artifact(
        app,
        author,
        clock,
        tmp_path,
        package_id=RULE_B_ID,
        title="Road Rule B v1",
        engine_source=RULE_B_ENGINE_SOURCE,
        abi_controlled_paths=(SHARED_PATH, RULE_B_ONLY_PATH),
    )
    rule_b_v1 = app.state.library_service.publish_content_package_version(
        author.id,
        rule_b.id,
        artifact_id=rule_b_artifact_id,
        migration_notes="Rule B begins with its distinct road marker.",
        now=clock.advance(minutes=1),
    )
    scenario = app.state.library_service.create_scenario(
        author.id,
        name="U8b Stacked Freeform Road",
        summary="A stacked freeform terminal parity scenario.",
        series_id=series.id,
        evolution_profile="full",
        now=clock.advance(minutes=1),
    )
    scenario_version = app.state.library_service.publish_scenario_version(
        author.id,
        scenario.id,
        rule_stack=[rule_a_v2.id, rule_b_v1.id],
        background_stack=[],
        min_players=1,
        max_players=1,
        artifact_id=None,
        migration_notes=None,
        now=clock.advance(minutes=1),
    )
    payload = _scenario_payload(scenario.id, scenario.name)
    app.state.content_entry_service.persist_document(
        scenario_version.id,
        "scenario",
        payload,
        audience_by_key={key: ["group"] for key in payload},
    )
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
    return series, scenario, scenario_version, rule_a_v1, rule_a_v2, rule_b_v1


def _open_qq_table(client, app, host, scenario, *, message_id: int):
    before = {table.id for table in app.state.play_table_store.list_by_group(GROUP_ID)}
    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            group_event(
                message_id=message_id,
                user_id=host.qq_user_id,
                text=f"/开桌 {scenario.share_code.lower()}",
            )
        )
        actions = [websocket.receive_json(), websocket.receive_json()]
        if not any(action["action"] == "send_private_msg" for action in actions):
            actions.append(websocket.receive_json())
        assert any(action["action"] == "send_group_msg" for action in actions)
        assert any(action["action"] == "send_private_msg" for action in actions)
    [table] = [
        item
        for item in app.state.play_table_store.list_by_group(GROUP_ID)
        if item.id not in before
    ]
    return table


def _current_run_state(app, run_id: str) -> dict:
    with session_scope(app.state.engine) as session:
        run = get_run(session, run_id)
        assert run is not None
        artifact_id = run.current_run_artifact_id
    resolved = DatabaseArtifactPathResolver(
        app.state.engine,
        app.state.settings.trpg_artifact_root,
    ).resolve(artifact_id)
    assert resolved is not None
    return load_run_state(resolved.path)


def _terminal_nodes(app, table_id: str) -> list[CardNodeRecord]:
    with session_scope(app.state.engine) as session:
        records = list(
            session.scalars(
                select(CardNodeRecord)
                .where(CardNodeRecord.source_table_id == table_id)
                .order_by(CardNodeRecord.created_at, CardNodeRecord.id)
            )
        )
        for record in records:
            session.expunge(record)
        return records


def _card_chapters(app, card_id: str) -> list[dict]:
    with session_scope(app.state.engine) as session:
        card = session.get(CharacterCardRecord, card_id)
        assert card is not None
        return deepcopy(card.experience_chapters)


def _provider_operation_count(provider: StackedTerminalProvider, table_id: str) -> int:
    return sum(request.metadata.get("tableId") == table_id for request in provider.requests)


def _milestone_award_count(app) -> int:
    with session_scope(app.state.engine) as session:
        return len(
            list(
                session.scalars(
                    select(AchievementAwardRecord).where(
                        AchievementAwardRecord.source == "milestone"
                    )
                )
            )
        )


def test_imported_stacked_freeform_rules_reach_natural_and_aborted_terminal_paths(
    tmp_path,
    monkeypatch,
):
    clock = FixedClock()
    app = create_u8_app(tmp_path, clock)
    provider = StackedTerminalProvider()
    install_provider(app, provider)

    with ExitStack() as stack:
        client = stack.enter_context(TestClient(app, base_url="https://trpg.example"))
        author, _ = provision(app, AUTHOR_QQ, clock)
        host, host_password = provision(app, HOST_QQ, clock)
        host_client = stack.enter_context(
            closing(login(app, host.qq_user_id, host_password))
        )
        (
            series,
            scenario,
            scenario_version,
            rule_a_v1,
            rule_a_v2,
            rule_b_v1,
        ) = _publish_world(app, author, clock, tmp_path)
        visible_achievement = AchievementDefinitionStore(app.state.engine).create(
            scope_type="series",
            scope_id=series.id,
            name="Road Stack Witness",
            condition_text="Reach the end of a table using both road rules.",
            hidden=False,
            now=clock.advance(minutes=1),
        )
        source_card = app.state.card_service.create_card(
            host.id,
            series_id=series.id,
            name="Migrating Road Guide",
            sheet={"name": "Migrating Road Guide", "resolve": 4},
            rule_version_ref=rule_a_v1.id,
            source_scenario_version_id=None,
            now=clock.advance(minutes=1),
        )
        source_root = app.state.card_node_store.tree_for_card(source_card.id)[0]
        root_before = {
            "sheet": deepcopy(source_root.sheet),
            "ruleVersionRef": source_root.rule_version_ref,
            "parentId": source_root.parent_id,
            "kind": source_root.kind,
            "experience": deepcopy(source_root.experience),
        }
        card_before = {
            "sheet": deepcopy(source_card.sheet),
            "ruleVersionRef": source_card.rule_version_ref,
            "experienceChapters": deepcopy(source_card.experience_chapters),
        }

        natural_table = _open_qq_table(
            client,
            app,
            host,
            scenario,
            message_id=1,
        )
        preparation = host_client.get(
            f"/platform/api/tables/{natural_table.id}/preparation"
        )
        assert preparation.status_code == 200, preparation.text
        assert preparation.json()["table"]["ruleStack"] == [
            rule_a_v2.id,
            rule_b_v1.id,
        ]
        usable_root = next(
            item
            for item in preparation.json()["usableNodes"]
            if item["id"] == source_root.id
        )
        assert usable_root["needsAdaptation"] is True
        entered = host_client.post(
            f"/platform/api/tables/{natural_table.id}/enter-with-node",
            json={"nodeId": source_root.id},
        )
        assert entered.status_code == 200, entered.text
        revision = entered.json()["workingCopy"]["revision"]
        options = host_client.get(
            f"/platform/api/tables/{natural_table.id}/upgrade-options",
            params={"targetVersionId": rule_a_v2.id},
        )
        assert options.status_code == 200, options.text
        published_rule_a_v2 = app.state.content_package_store.get_version(
            rule_a_v2.id
        )
        assert published_rule_a_v2.migration_notes == RULE_A_MIGRATION_NOTES
        expected_chain = {
            "crossPackage": False,
            "steps": [
                {
                    "version": rule_a_v2.version,
                    "migrationNotes": published_rule_a_v2.migration_notes,
                }
            ],
        }
        assert options.json()["migrationChain"] == expected_chain
        adapted = host_client.post(
            f"/platform/api/tables/{natural_table.id}/adapt",
            json={
                "sheet": {"name": "Migrating Road Guide", "resolve": 5},
                "targetVersionId": rule_a_v2.id,
                "expectedRevision": revision,
            },
        )
        assert adapted.status_code == 200, adapted.text
        assert adapted.json()["migrationChain"] == expected_chain
        assert adapted.json()["workingCopy"]["ruleVersionRef"] == rule_a_v2.id
        persisted_root = app.state.card_node_store.get(source_root.id)
        persisted_card = app.state.character_card_store.get(source_card.id)
        assert {
            "sheet": persisted_root.sheet,
            "ruleVersionRef": persisted_root.rule_version_ref,
            "parentId": persisted_root.parent_id,
            "kind": persisted_root.kind,
            "experience": persisted_root.experience,
        } == root_before
        assert {
            "sheet": persisted_card.sheet,
            "ruleVersionRef": persisted_card.rule_version_ref,
            "experienceChapters": persisted_card.experience_chapters,
        } == card_before
        assert [
            node.id for node in app.state.card_node_store.tree_for_card(source_card.id)
        ] == [source_root.id]
        assert (
            host_client.post(
                f"/platform/api/tables/{natural_table.id}/ready",
                json={"ready": True},
            ).status_code
            == 200
        )
        started = host_client.post(f"/platform/api/tables/{natural_table.id}/start")
        assert started.status_code == 200, started.text
        link = app.state.play_table_run_store.get_for_play_table(natural_table.id)
        assert link is not None
        [seat] = app.state.play_table_seat_store.seats_for(natural_table.id)
        provider.configure_run(link.run_id, natural_table.id, [seat.id])
        provider.natural_tables.add(natural_table.id)

        expected_artifact_ids = [rule_a_v2.artifact_id, rule_b_v1.artifact_id]
        assert all(expected_artifact_ids)
        with session_scope(app.state.engine) as session:
            assert all(
                session.get(ArtifactRecord, artifact_id) is not None
                for artifact_id in expected_artifact_ids
            )
            expected_paths = [
                str(
                    DatabaseArtifactPathResolver(
                        app.state.engine,
                        app.state.settings.trpg_artifact_root,
                    ).resolve(artifact_id).path
                )
                for artifact_id in expected_artifact_ids
            ]
        runtime_input = NapCatBindingRuntimeContextResolver(app.state.engine)(
            NormalizedNapCatEvent(
                kind="message",
                scope="group",
                user_id=host.qq_user_id,
                group_id=GROUP_ID,
                message_id="u8b-runtime-input",
                text="Inspect both road rules.",
                raw={},
            )
        )
        assert runtime_input is not None
        with session_scope(app.state.engine) as session:
            runtime_input_types = {
                artifact_id: session.get(ArtifactRecord, artifact_id).domain_type
                for artifact_id in runtime_input.input_artifact_ids
            }
        rule_input_artifact_ids = [
            artifact_id
            for artifact_id in runtime_input.input_artifact_ids
            if runtime_input_types[artifact_id] == "rule-package"
        ]
        assert rule_input_artifact_ids == expected_artifact_ids
        assert runtime_input.input_artifact_ids[:2] == expected_artifact_ids

        abi_observations: list[dict] = []
        resolution_observations: list[dict] = []
        routing_observations: list[object] = []
        production_load_rule_abis = run_turn_module._load_rule_abis
        production_resolve_rule = run_turn_module.resolve_rule_request
        production_rule_routing = run_turn_module.rule_routing_decision

        def observe_rule_abis(prepared_paths, **kwargs):
            abis = production_load_rule_abis(prepared_paths, **kwargs)
            rule_prepared_paths = [
                str(path)
                for path in prepared_paths
                if production_load_rule_abis([path])
            ]
            abi_observations.append(
                {
                    "preparedPaths": [str(path) for path in prepared_paths],
                    "rulePreparedPaths": rule_prepared_paths,
                    "packageIds": [abi.package_id for abi in abis],
                    "controlledPaths": [list(abi.controlled_paths) for abi in abis],
                }
            )
            return abis

        def observe_resolution(prepared_paths, request):
            result = production_resolve_rule(prepared_paths, request)
            rule_prepared_paths = [
                str(path)
                for path in prepared_paths
                if production_load_rule_abis([path])
            ]
            resolution_observations.append(
                {
                    "preparedPaths": [str(path) for path in prepared_paths],
                    "rulePreparedPaths": rule_prepared_paths,
                    "package": request.get("package"),
                    "status": result.get("status"),
                    "result": deepcopy(result.get("result")),
                    "requestState": deepcopy(request.get("state")),
                }
            )
            return result

        def observe_routing(*, patch, rule_abis, tool_results):
            decision = production_rule_routing(
                patch=patch,
                rule_abis=rule_abis,
                tool_results=tool_results,
            )
            routing_observations.append(decision)
            return decision

        monkeypatch.setattr(run_turn_module, "_load_rule_abis", observe_rule_abis)
        monkeypatch.setattr(run_turn_module, "resolve_rule_request", observe_resolution)
        monkeypatch.setattr(run_turn_module, "rule_routing_decision", observe_routing)
        actions = asyncio.run(
            app.state.floor_runtime.process_run_events(
                [
                    NormalizedNapCatEvent(
                        kind="message",
                        scope="group",
                        user_id=host.qq_user_id,
                        group_id=GROUP_ID,
                        message_id="u8b-rule-input",
                        text="Which road rule answers?",
                        raw={},
                    ),
                    NormalizedNapCatEvent(
                        kind="message",
                        scope="group",
                        user_id=host.qq_user_id,
                        group_id=GROUP_ID,
                        message_id="u8b-rule-go",
                        text="/go",
                        raw={},
                    ),
                ]
            )
        )
        assert any(
            action.get("params", {}).get("message") == "Both road rules answer."
            for action in actions
        )
        rule_results = [
            result
            for request in provider.requests
            if request.purpose == "run"
            for result in _tool_results(request)
            if result.get("tool") == "resolve_rule"
        ]
        expected_rule_results = [
            {
                "requestId": "u8b-rule-a",
                "tool": "resolve_rule",
                "status": "ok",
                "package": RULE_A_ID,
                "result": {
                    "total": RULE_A_RESULT,
                    "edits": [
                        {
                            "op": "set",
                            "path": SHARED_PATH,
                            "value": RULE_A_RESULT,
                        }
                    ],
                    "trace": {
                        "ruleRef": f"{RULE_A_ID}.shared",
                        "trace": {"serverAuthored": RULE_A_TRACE},
                    },
                },
            },
            {
                "requestId": "u8b-rule-b",
                "tool": "resolve_rule",
                "status": "ok",
                "package": RULE_B_ID,
                "result": {
                    "total": RULE_B_RESULT,
                    "edits": [
                        {
                            "op": "set",
                            "path": SHARED_PATH,
                            "value": RULE_A_RESULT,
                        },
                        {
                            "op": "set",
                            "path": RULE_B_ONLY_PATH,
                            "value": RULE_B_RESULT,
                        },
                    ],
                    "trace": {
                        "ruleRef": f"{RULE_B_ID}.distinct",
                        "trace": {"serverAuthored": RULE_B_TRACE},
                    },
                },
            },
        ]
        expected_provider_rule_results = deepcopy(expected_rule_results)
        for result in expected_provider_rule_results:
            for edit in result["result"]["edits"]:
                edit["path"] = REDACTED_LOCAL_PATH
        assert rule_results == expected_provider_rule_results
        assert [item["package"] for item in resolution_observations] == [
            RULE_A_ID,
            RULE_B_ID,
        ]
        assert all(item["status"] != "not-found" for item in resolution_observations)
        assert [item["status"] for item in resolution_observations] == ["ok", "ok"]
        assert [item["result"] for item in resolution_observations] == [
            item["result"] for item in expected_rule_results
        ]
        for observation in resolution_observations:
            assert observation["requestState"]["worldState"]["basePins"] == [
                scenario_version.id,
                rule_a_v2.id,
                rule_b_v1.id,
            ]
            assert observation["requestState"]["party"][0]["sheet"]["resolve"] == 5
            assert "forged" not in observation["requestState"]
        assert abi_observations
        assert abi_observations[-1]["packageIds"] == [RULE_A_ID, RULE_B_ID]
        assert abi_observations[-1]["rulePreparedPaths"] == expected_paths
        assert abi_observations[-1]["controlledPaths"] == [
            [SHARED_PATH],
            [SHARED_PATH, RULE_B_ONLY_PATH],
        ]
        assert all(
            observation["rulePreparedPaths"] == expected_paths
            for observation in resolution_observations
        )
        assert routing_observations
        priority = routing_observations[-1]
        assert priority.required is True
        assert priority.reason is None
        assert priority.rule_package_id == RULE_A_ID
        assert priority.controlled_paths == (SHARED_PATH, RULE_B_ONLY_PATH)

        run_state = _current_run_state(app, link.run_id)
        assert run_state["party"][0]["sheet"]["resolve"] == RULE_A_RESULT
        assert run_state["worldState"]["overlay"]["ruleBSeen"] == RULE_B_RESULT
        assert run_state["ruleTraceLog"] == [
            {
                "requestId": "u8b-rule-a",
                "rulePackId": RULE_A_ID,
                "ruleRef": f"{RULE_A_ID}.shared",
                "trace": {"serverAuthored": RULE_A_TRACE},
                "paths": [SHARED_PATH],
                "seq": 1,
            },
            {
                "requestId": "u8b-rule-b",
                "rulePackId": RULE_B_ID,
                "ruleRef": f"{RULE_B_ID}.distinct",
                "trace": {"serverAuthored": RULE_B_TRACE},
                "paths": [SHARED_PATH, RULE_B_ONLY_PATH],
                "seq": 1,
            },
        ]

        natural = host_client.post(
            f"/platform/api/tables/{natural_table.id}/settlement"
        )
        assert natural.status_code == 200, natural.text
        natural_payload = natural.json()
        assert natural_payload["decisionId"] is None
        assert natural_payload["cardGrowthProposals"] == {}
        assert natural_payload["kind"] == "settled"
        assert natural_payload["settlement"]["kind"] == "settled"
        assert app.state.play_table_settlement_decision_store.pending_for_table(
            natural_table.id
        ) is None
        assert app.state.play_table_store.get(natural_table.id).status == "settled"
        [settled_node] = _terminal_nodes(app, natural_table.id)
        assert settled_node.kind == "settled"
        assert settled_node.sheet["resolve"] == 5
        natural_chapters = _card_chapters(app, source_card.id)
        assert natural_chapters == [
            {
                "summary": f"Experience chapter for {seat.id}.",
                "tableId": natural_table.id,
                "nodeId": settled_node.id,
                "kind": "settled",
            }
        ]
        serialized_terminal = json.dumps(
            {"node": settled_node.sheet, "chapters": natural_chapters},
            ensure_ascii=False,
        )
        assert ENDING_GROWTH not in serialized_terminal
        assert SUMMARY_GROWTH not in serialized_terminal
        assert app.state.card_node_store.get(source_root.id).sheet == root_before["sheet"]
        assert app.state.character_card_store.get(source_card.id).sheet == card_before["sheet"]
        natural_awards = AchievementAwardStore(app.state.engine).list_for_table(
            natural_table.id
        )
        assert visible_achievement.id not in {
            award.definition_id for award in natural_awards
        }
        assert app.state.achievement_service.applicable_definitions(natural_table.id) == [
            {
                "definitionId": visible_achievement.id,
                "name": visible_achievement.name,
                "condition": visible_achievement.condition_text,
                "hidden": False,
            }
        ]
        natural_operations = [
            request.metadata.get("operation")
            for request in provider.requests
            if request.metadata.get("tableId") == natural_table.id
        ]
        assert natural_operations.count("achievement-adjudication") == 1
        assert natural_operations.count("evolution-extraction") == 1
        natural_provider_calls = _provider_operation_count(provider, natural_table.id)
        natural_request_replay = host_client.post(
            f"/platform/api/tables/{natural_table.id}/settlement"
        )
        natural_confirm_replay = host_client.post(
            f"/platform/api/tables/{natural_table.id}/settlement/confirm",
            json={"selection": 99},
        )
        for replay in (natural_request_replay, natural_confirm_replay):
            assert replay.status_code == 200, replay.text
            assert replay.json()["decisionId"] is None
            assert replay.json()["settlement"] == natural_payload["settlement"]
        assert _provider_operation_count(provider, natural_table.id) == natural_provider_calls
        assert len(_terminal_nodes(app, natural_table.id)) == 1
        assert _card_chapters(app, source_card.id) == natural_chapters
        assert len(AchievementAwardStore(app.state.engine).list_for_table(natural_table.id)) == len(
            natural_awards
        )
        milestone_count_before_abort = _milestone_award_count(app)

        aborted_card = app.state.card_service.create_card(
            host.id,
            series_id=series.id,
            name="Aborted Road Guide",
            sheet={"name": "Aborted Road Guide", "resolve": 6},
            rule_version_ref=rule_a_v2.id,
            source_scenario_version_id=scenario_version.id,
            now=clock.advance(minutes=1),
        )
        aborted_root = app.state.card_node_store.tree_for_card(aborted_card.id)[0]
        aborted_table = _open_qq_table(
            client,
            app,
            host,
            scenario,
            message_id=2,
        )
        entered_aborted = host_client.post(
            f"/platform/api/tables/{aborted_table.id}/enter-with-node",
            json={"nodeId": aborted_root.id},
        )
        assert entered_aborted.status_code == 200, entered_aborted.text
        assert (
            host_client.post(
                f"/platform/api/tables/{aborted_table.id}/ready",
                json={"ready": True},
            ).status_code
            == 200
        )
        aborted_started = host_client.post(
            f"/platform/api/tables/{aborted_table.id}/start"
        )
        assert aborted_started.status_code == 200, aborted_started.text
        aborted_link = app.state.play_table_run_store.get_for_play_table(aborted_table.id)
        assert aborted_link is not None
        [aborted_seat] = app.state.play_table_seat_store.seats_for(aborted_table.id)
        provider.configure_run(aborted_link.run_id, aborted_table.id, [aborted_seat.id])

        proposed_abort = host_client.post(
            f"/platform/api/tables/{aborted_table.id}/settlement"
        )
        assert proposed_abort.status_code == 200, proposed_abort.text
        proposal_payload = proposed_abort.json()
        assert proposal_payload["decisionId"] is not None
        assert proposal_payload["kind"] is None
        request_calls = _provider_operation_count(provider, aborted_table.id)
        request_replay = host_client.post(
            f"/platform/api/tables/{aborted_table.id}/settlement"
        )
        assert request_replay.status_code == 200, request_replay.text
        assert request_replay.json()["decisionId"] == proposal_payload["decisionId"]
        assert _provider_operation_count(provider, aborted_table.id) == request_calls
        assert _terminal_nodes(app, aborted_table.id) == []
        confirmed_abort = host_client.post(
            f"/platform/api/tables/{aborted_table.id}/settlement/confirm",
            json={"selection": len(proposal_payload["options"])},
        )
        assert confirmed_abort.status_code == 200, confirmed_abort.text
        abort_payload = confirmed_abort.json()
        assert abort_payload["decisionId"] == proposal_payload["decisionId"]
        assert abort_payload["kind"] == "aborted"
        assert abort_payload["settlement"]["kind"] == "aborted"
        [aborted_node_before_replay] = _terminal_nodes(app, aborted_table.id)
        aborted_chapters = _card_chapters(app, aborted_card.id)
        assert aborted_chapters == [
            {
                "summary": f"Experience chapter for {aborted_seat.id}.",
                "tableId": aborted_table.id,
                "nodeId": aborted_node_before_replay.id,
                "kind": "aborted",
            }
        ]
        abort_provider_calls = _provider_operation_count(provider, aborted_table.id)
        terminal_request_replay = host_client.post(
            f"/platform/api/tables/{aborted_table.id}/settlement"
        )
        confirm_replay = host_client.post(
            f"/platform/api/tables/{aborted_table.id}/settlement/confirm",
            json={"selection": 1},
        )
        for replay in (terminal_request_replay, confirm_replay):
            assert replay.status_code == 200, replay.text
            assert replay.json()["decisionId"] == proposal_payload["decisionId"]
            assert replay.json()["settlement"] == abort_payload["settlement"]
        assert _provider_operation_count(provider, aborted_table.id) == abort_provider_calls
        [aborted_node] = _terminal_nodes(app, aborted_table.id)
        assert aborted_node.id == aborted_node_before_replay.id
        assert aborted_node.kind == "aborted"
        assert _card_chapters(app, aborted_card.id) == aborted_chapters
        aborted_awards = AchievementAwardStore(app.state.engine).list_for_table(
            aborted_table.id
        )
        assert aborted_awards == []
        assert _milestone_award_count(app) == milestone_count_before_abort
        assert {
            award.definition_id
            for award in aborted_awards
        }.isdisjoint(
            {
                SYSTEM_FIRST_TABLE_ID,
                SYSTEM_FIVE_TABLES_ID,
                SYSTEM_THREE_CARD_SURVIVALS_ID,
            }
        )
        assert [
            item
            for item in EvolutionProposalStore(app.state.engine).list_for_series(series.id)
            if item.table_id == aborted_table.id
        ] == []
        aborted_operations = [
            request.metadata.get("operation")
            for request in provider.requests
            if request.metadata.get("tableId") == aborted_table.id
        ]
        assert "achievement-adjudication" not in aborted_operations
        assert "evolution-extraction" not in aborted_operations
        assert len(_terminal_nodes(app, aborted_table.id)) == 1
        assert _card_chapters(app, aborted_card.id) == aborted_chapters
