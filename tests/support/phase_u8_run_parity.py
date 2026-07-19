from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from tests.integration.test_build_workbench_api import (
    _confirm_all_review_units,
    _install_current_playability_records,
    authenticate_owner,
    create_stage_session,
    freeze_workbench_time,
    issue_owner_token,
    ready_freeform_scenario_workspace,
)
from trpg_service.ai.providers.base import ModelRequest, ModelResponse
from trpg_service.config import Settings
from trpg_service.main import create_app

NOW = datetime(2057, 4, 12, 9, 30, tzinfo=UTC)
GROUP_ID = "98101"
AUTHOR_QQ = "owner-200"
HOST_QQ = "98102"
PLAYER_QQ = "98103"
OUTSIDER_QQ = "98104"
BRIEF = "Build the world together along an open road."
CASTING_SECRET = "FREEFORM_CASTING_SECRET_CANARY"
FORGED_SEAT_ID = "pts_forged_u8"
FORGED_NUMERIC_TRACE = "MODEL_FORGED_NUMERIC_TRACE"


@dataclass
class FixedClock:
    current: datetime = NOW

    def __call__(self) -> datetime:
        return self.current

    def advance(self, **kwargs: int) -> datetime:
        self.current += timedelta(**kwargs)
        return self.current


@dataclass(frozen=True)
class SealedFreeformWorld:
    app: object
    author: object
    author_password: str
    series: object
    scenario: object
    version: object
    seal_payload: dict


@dataclass
class DeterministicLifecycleProvider:
    requests: list[ModelRequest] = field(default_factory=list)
    fitness_responses: dict[str, list[dict]] = field(default_factory=dict)
    seat_ids_by_table: dict[str, tuple[str, ...]] = field(default_factory=dict)
    seat_keys_by_table: dict[str, tuple[str, ...]] = field(default_factory=dict)
    table_id_by_run_id: dict[str, str] = field(default_factory=dict)
    awards_by_table: dict[str, tuple[tuple[str, str], ...]] = field(default_factory=dict)
    growth_tables: set[str] = field(default_factory=set)
    run_calls_by_table: dict[str, int] = field(default_factory=dict)

    def configure_table(
        self,
        table_id: str,
        seat_ids: list[str],
        *,
        fitness: list[dict] | None = None,
        awards: list[tuple[str, str]] | None = None,
        include_growth: bool = False,
    ) -> None:
        self.seat_ids_by_table[table_id] = tuple(seat_ids)
        self.fitness_responses[table_id] = list(
            fitness or [{"fit": True, "issues": []}] * 8
        )
        self.awards_by_table[table_id] = tuple(awards or ())
        if include_growth:
            self.growth_tables.add(table_id)

    def configure_run(
        self,
        run_id: str,
        table_id: str,
        seat_keys: list[str],
    ) -> None:
        self.table_id_by_run_id[run_id] = table_id
        self.seat_keys_by_table[table_id] = tuple(seat_keys)

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        table_id = str(request.metadata.get("tableId") or "")
        operation = request.metadata.get("operation")
        if request.purpose == "card-assist":
            responses = self.fitness_responses.setdefault(
                table_id,
                [{"fit": True, "issues": []}],
            )
            return _model_response(responses.pop(0) if responses else {"fit": True, "issues": []})
        if request.purpose == "run":
            run_id = str(request.metadata.get("runId") or "")
            if run_id not in self.table_id_by_run_id:
                raise AssertionError(f"run table not configured for run {run_id}")
            table_id = self.table_id_by_run_id[run_id]
            call_index = self.run_calls_by_table.get(table_id, 0)
            self.run_calls_by_table[table_id] = call_index + 1
            if call_index == 0:
                return _model_response(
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
            tool_result = _numeric_tool_result(request)
            if table_id not in self.seat_keys_by_table:
                raise AssertionError(f"run seat keys not configured for table {table_id}")
            seat_keys = self.seat_keys_by_table[table_id]
            deliveries = [
                {
                    "audience": "public",
                    "text": "FREEFORM_PUBLIC_RUN_CANARY",
                },
                *[
                    {
                        "audience": "private",
                        "seatKeys": [seat_key],
                        "text": f"FREEFORM_PRIVATE_RUN_CANARY_{index}",
                    }
                    for index, seat_key in enumerate(seat_keys, start=1)
                ],
            ]
            return _model_response(
                {
                    "deliveries": deliveries,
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
                                "value": tool_result["result"],
                            }
                        ]
                    },
                }
            )
        if request.purpose == "table-narrative" and operation == "ending-evaluation":
            payload = {
                "hasNaturalEnding": False,
                "options": [{"text": "Name the road and return home."}],
                "acceptedSeatIds": [FORGED_SEAT_ID, *self.seat_ids_by_table[table_id]],
            }
            if table_id in self.growth_tables:
                seat_ids = self.seat_ids_by_table[table_id]
                payload["cardGrowthProposals"] = [
                    {
                        "seatId": seat_ids[0],
                        "chapter": "The guide learns the road's true name.",
                        "sheetDelta": {
                            "set": {"resolve": 7, "roadName": "Silver Mile"},
                            "remove": ["temporary"],
                        },
                    },
                    {
                        "seatId": seat_ids[1],
                        "chapter": "The wanderer keeps a dangerous lesson as experience only.",
                        "sheetDelta": {
                            "set": {"resolve": 8, "__proto__.owned": True},
                            "remove": [],
                        },
                    },
                    {
                        "seatId": FORGED_SEAT_ID,
                        "chapter": "A forged seat must never survive normalization.",
                        "sheetDelta": {"set": {"resolve": 1}, "remove": []},
                    },
                ]
            return _model_response(payload)
        if request.purpose == "table-narrative" and operation == "ending-narrative":
            return ModelResponse(text="FREEFORM_ENDING_NARRATIVE_CANARY")
        if request.purpose == "table-narrative" and operation == "settlement-summary":
            seat_ids = self.seat_ids_by_table[table_id]
            return _model_response(
                {
                    "summary": f"The open road table {table_id} reaches a quiet ending.",
                    "seats": [
                        {
                            "seatId": seat_id,
                            "summary": f"Experience summary for {seat_id}.",
                            "highlights": ["Named the road together."],
                            "stateChanges": ["Carries the road's memory."],
                        }
                        for seat_id in seat_ids
                    ],
                    "cardGrowthProposals": [
                        {
                            "seatId": seat_id,
                            "chapter": "UNCONFIRMED_SUMMARY_GROWTH_CANARY",
                            "sheetDelta": {"set": {"resolve": 99}, "remove": []},
                        }
                        for seat_id in seat_ids
                    ],
                }
            )
        if (
            request.purpose == "table-narrative"
            and operation == "achievement-adjudication"
        ):
            return _model_response(
                {
                    "awards": [
                        {
                            "definitionId": definition_id,
                            "seatId": seat_id,
                            "reason": "The freeform table satisfied the authored condition.",
                        }
                        for definition_id, seat_id in self.awards_by_table.get(
                            table_id,
                            (),
                        )
                    ]
                }
            )
        if request.purpose == "table-narrative" and operation == "evolution-extraction":
            return _model_response(
                {
                    "overlay": {
                        "title": "Open Road Echoes",
                        "summary": "Travelers repeat the table's road-name ritual.",
                        "materials": [
                            {
                                "kind": "rumor",
                                "name": "The Silver Mile",
                                "description": "A road appears for those who name it together.",
                            }
                        ],
                    },
                    "world": {
                        "title": "The Named Road",
                        "summary": "The shared road becomes part of the chronicle.",
                        "stateDelta": {"openRoad": "named"},
                        "anchoredStack": ["MODEL_FORGED_ANCHOR"],
                        "accumulatedOverlays": ["MODEL_FORGED_OVERLAY"],
                    },
                }
            )
        raise AssertionError(
            f"unhandled model request: {request.purpose}/{operation}/{table_id}"
        )


def _model_response(payload: dict) -> ModelResponse:
    return ModelResponse(text=json.dumps(payload, ensure_ascii=False))


def _numeric_tool_result(request: ModelRequest) -> dict:
    for message in reversed(request.messages):
        content = message.get("content")
        if not isinstance(content, str):
            continue
        try:
            payload = json.loads(content)
        except json.JSONDecodeError:
            continue
        runtime_context = payload.get("runtimeContext") if isinstance(payload, dict) else None
        tool_results = (
            runtime_context.get("toolResults")
            if isinstance(runtime_context, dict)
            else None
        )
        if isinstance(tool_results, list) and tool_results:
            result = tool_results[0]
            if result.get("tool") == "resolve_numeric":
                return result
    raise AssertionError("server numeric fallback result missing from second run request")


def install_provider(app, provider: DeterministicLifecycleProvider) -> None:
    card_assist = replace(app.state.card_assist_service, provider=provider)
    card_service = replace(app.state.card_service, fitness_checker=card_assist)
    achievement_service = replace(
        app.state.achievement_service,
        completion_bridge=card_assist._complete_from_sync_context,
    )
    evolution_service = replace(
        app.state.evolution_service,
        completion_bridge=card_assist._complete_from_sync_context,
    )
    settlement_service = replace(
        app.state.table_settlement_service,
        completion_bridge=card_assist._complete_from_sync_context,
        card_service=card_service,
        achievement_service=achievement_service,
        evolution_service=evolution_service,
    )
    app.state.card_assist_service = card_assist
    app.state.card_service = card_service
    app.state.achievement_service = achievement_service
    app.state.evolution_service = evolution_service
    app.state.table_settlement_service = settlement_service
    app.state.table_run_service.completion_bridge = (
        card_assist._complete_from_sync_context
    )
    app.state.floor_runtime.provider = provider
    app.state.floor_runtime.table_settlement_service = settlement_service


def create_u8_app(tmp_path: Path, clock: FixedClock):
    app = create_app(
        Settings(
            _env_file=None,
            model_provider="fake",
            model_response_cache_enabled=False,
            trpg_db_url=f"sqlite:///{tmp_path / 'phase-u8-freeform.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            napcat_access_token="test-token",
            public_base_url="https://trpg.example/base/",
            build_model_context_window_tokens=353_400,
            build_model_request_token_cap=300_000,
            build_model_max_output_tokens=12_000,
        )
    )
    app.state.platform_clock = clock
    app.state.group_whitelist_store.add(GROUP_ID)
    return app


def seal_freeform_world(
    client: TestClient,
    monkeypatch,
    clock: FixedClock,
    *,
    include_casting_secret: bool = False,
) -> SealedFreeformWorld:
    app = client.app
    provision = app.state.account_service.provision(
        AUTHOR_QQ,
        now=clock.advance(minutes=-1),
    )
    assert provision.initial_password is not None
    author = provision.account
    series = app.state.library_service.create_series(
        author.id,
        name="Open Road Chronicle",
        summary="A freeform chronicle proved through the full runtime lifecycle.",
        now=clock.advance(minutes=1),
    )
    app.state.library_service.create_canon_node(
        author.id,
        series.id,
        parent_id=None,
        title="Open Road Mainline",
        anchored_stack=[],
        accumulated_overlays=[],
        openable=True,
        now=clock.advance(minutes=1),
    )
    scenario = app.state.library_service.create_scenario(
        author.id,
        name="Open Road",
        summary="Build the road together without a fixed plot.",
        series_id=series.id,
        evolution_profile="full",
        now=clock.advance(minutes=1),
    )
    workspace = ready_freeform_scenario_workspace()
    if include_casting_secret:
        workspace["draftVersions"][0]["content"]["playerSetup"][
            "castingOptions"
        ] = [
            {
                "id": "open-road-wanderer",
                "label": "The Open Road Wanderer",
                "kind": "self-build",
                "secretObjective": {"goal": CASTING_SECRET},
            }
        ]
        _confirm_all_review_units(workspace)
        _install_current_playability_records(workspace)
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
    workspace["buildWorkspace"]["draftArtifacts"] = {
        "scenario": {
            "draftId": "draft_scn_1",
            "version": 1,
            "title": "Open Road",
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

    response = client.post(
        "/build-workbench/api/seal",
        json={"productType": "scenario", "draftId": "draft_scn_1"},
    )

    assert response.status_code == 200, response.text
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
    return SealedFreeformWorld(
        app=app,
        author=author,
        author_password=provision.initial_password,
        series=series,
        scenario=scenario,
        version=version,
        seal_payload=payload,
    )


def provision(app, qq_user_id: str, clock: FixedClock):
    result = app.state.account_service.provision(
        qq_user_id,
        now=clock.advance(minutes=1),
    )
    assert result.initial_password is not None
    return result.account, result.initial_password


def login(app, qq_user_id: str, password: str) -> TestClient:
    client = TestClient(app, base_url="https://trpg.example")
    response = client.post(
        "/platform/api/auth/login",
        json={"username": qq_user_id, "password": password},
    )
    assert response.status_code == 200
    return client


def group_event(*, message_id: int, user_id: str, text: str) -> dict:
    return {
        "post_type": "message",
        "message_type": "group",
        "group_id": int(GROUP_ID),
        "user_id": int(user_id),
        "message_id": message_id,
        "raw_message": text,
    }
