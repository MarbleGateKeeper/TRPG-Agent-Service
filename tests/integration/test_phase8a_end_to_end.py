import asyncio
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from tests.integration import test_platform_tables_api as platform_tables
from tests.integration.test_phase6_end_to_end import _finish_table
from trpg_service.adapters.napcat.onebot_events import NormalizedNapCatEvent
from trpg_service.ai.providers.base import (
    ModelRequest,
    ModelResponse,
    ModelToolCall,
)
from trpg_service.stage_sessions.author_memory_tools import StageAuthorMemoryTools

BASE_TIME = datetime(2000, 1, 1, tzinfo=UTC)
SERIES_FACT = "PHASE8A_REVEALED_SERIES_FACT"
PRIVATE_CROSS_TABLE = "PHASE8A_PRIVATE_CROSS_TABLE_CANARY"
OLD_TABLE_EVENT = "PHASE8A_OLD_TABLE_EVENT_BEYOND_TAIL"
AUTHOR_VERSION_FACT = "PHASE8A_AUTHOR_VERSION_CANARY"
SAFETY_CANARY = "PHASE8A_SAFETY_SOURCE_CANARY"
RULE_CANARY = "PHASE8A_RULE_TEXT_CANARY"


def _response(payload: dict) -> ModelResponse:
    return ModelResponse(text=json.dumps(payload, ensure_ascii=False))


@dataclass
class Phase8aRunProvider:
    first_run_id: str
    first_private_seat_key: str
    second_run_id: str | None = None
    second_primary_calls: int = 0
    requests: list[ModelRequest] = field(default_factory=list)
    recall_request: ModelRequest | None = None
    recall_result_request: ModelRequest | None = None

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        run_id = request.metadata.get("runId")
        if request.purpose != "run":
            raise AssertionError(f"unexpected provider purpose: {request.purpose}")
        if run_id == self.first_run_id:
            return _response(
                {
                    "deliveries": [
                        {"audience": "public", "text": "The first gate closes."},
                        {
                            "audience": "private",
                            "seatKeys": [self.first_private_seat_key],
                            "text": PRIVATE_CROSS_TABLE,
                        },
                    ]
                }
            )
        if run_id != self.second_run_id:
            raise AssertionError(f"unexpected run id: {run_id}")
        if request.metadata.get("materialToolRound") == 1:
            self.recall_result_request = request
            return _response(
                {
                    "deliveries": [
                        {
                            "audience": "public",
                            "text": "The remembered marks align.",
                        }
                    ]
                }
            )

        turn_index = self.second_primary_calls
        self.second_primary_calls += 1
        if turn_index == 10:
            self.recall_request = request
            return ModelResponse(
                text="",
                tool_calls=[
                    ModelToolCall(
                        id="series_fact",
                        name="recall_series_memory",
                        arguments={"query": SERIES_FACT},
                    ),
                    ModelToolCall(
                        id="series_private_negative",
                        name="recall_series_memory",
                        arguments={"query": PRIVATE_CROSS_TABLE},
                    ),
                    ModelToolCall(
                        id="table_old_event",
                        name="recall_table_memory",
                        arguments={"query": OLD_TABLE_EVENT},
                    ),
                ],
            )
        text = OLD_TABLE_EVENT if turn_index == 0 else f"PHASE8A_FILLER_{turn_index}"
        return _response({"deliveries": [{"audience": "public", "text": text}]})


def _run_go(app, table, host, message_id: str) -> list[dict]:
    return asyncio.run(
        app.state.floor_runtime.process_run_events(
            [
                NormalizedNapCatEvent(
                    kind="message",
                    scope="group",
                    user_id=host.qq_user_id,
                    group_id=table.group_id,
                    message_id=message_id,
                    text="/go",
                    raw={},
                )
            ]
        )
    )


def _runtime_context(request: ModelRequest) -> dict:
    return json.loads(request.messages[1]["content"])["runtimeContext"]


def _ready_second_table(setup, now):
    app = setup["app"]
    app.state.group_whitelist_store.add("81002")
    table = app.state.table_service.open_table(
        setup["host"].id,
        "81002",
        setup["scenario"].share_code,
        now=now,
    )
    app.state.table_service.invite(
        setup["host"].id,
        table.id,
        setup["player"].qq_user_id,
        now=now,
    )
    response = setup["player_client"].post(
        f"/platform/api/tables/{table.id}/respond",
        json={"accept": True},
    )
    assert response.status_code == 200
    for account, name in (
        (setup["host"], "Phase Eight Host"),
        (setup["player"], "Phase Eight Player"),
    ):
        card = app.state.card_service.create_card(
            account.id,
            series_id=setup["series"].id,
            name=name,
            sheet={"name": name, "resolve": 4},
            rule_version_ref=setup["rule_v1"].id,
            now=now,
        )
        app.state.card_service.assign_card(account.id, table.id, card.id, now=now)
        app.state.card_service.set_ready(account.id, table.id, True, now=now)
    return table


def _exercise_phase8a_two_table_recall_author_search_and_negative_canaries(
    monkeypatch,
    tmp_path,
    *,
    before_recall=None,
    hybrid=False,
):
    monkeypatch.setattr(platform_tables, "NOW", BASE_TIME)
    setup = platform_tables._setup(
        tmp_path,
        fake_build_response=json.dumps(
            {
                "hasNaturalEnding": False,
                "options": [{"text": "Close the first gate."}],
            }
        ),
    )
    app = setup["app"]
    first_table = platform_tables._ready_phase4_table(setup)
    first_player_seat = app.state.play_table_seat_store.get_by_player(
        first_table.id,
        setup["player"].id,
    )
    app.state.play_table_seat_store.set_safety_notes(
        first_player_seat.id,
        SAFETY_CANARY,
        now=BASE_TIME,
    )
    app.state.content_entry_service.persist_entry(
        version_ref=first_table.scenario_version_id,
        document="scenario",
        document_key="phase8a-author-version",
        payload={"text": AUTHOR_VERSION_FACT},
        audience=["public"],
        position=20,
        document_role="scenario-lore",
    )
    app.state.content_entry_service.persist_entry(
        version_ref=setup["rule_v1"].id,
        document="rules",
        document_key="phase8a-rule-canary",
        payload={"text": RULE_CANARY},
        audience=["public"],
        position=0,
        document_role="mechanics",
    )
    assert setup["host_client"].post(
        f"/platform/api/tables/{first_table.id}/start"
    ).status_code == 200
    first_link = app.state.play_table_run_store.get_for_play_table(first_table.id)
    first_private_seat_key = (
        app.state.floor_runtime.seat_binding_store.seat_key_for_run_user(
            first_link.table_id,
            first_link.run_id,
            setup["player"].qq_user_id,
        )
    )
    provider = Phase8aRunProvider(
        first_run_id=first_link.run_id,
        first_private_seat_key=first_private_seat_key,
    )
    app.state.floor_runtime.provider = provider

    assert _run_go(app, first_table, setup["host"], "phase8a-first-go")
    settled = _finish_table(setup)
    assert settled["settlement"]["tableId"] == first_table.id

    proposal = app.state.evolution_proposal_store.create(
        table_id=first_table.id,
        series_id=setup["series"].id,
        channel="world",
        payload={"title": SERIES_FACT},
        created_at=BASE_TIME + timedelta(minutes=10),
    )
    adopted = app.state.library_service.create_canon_node(
        setup["author"].id,
        setup["series"].id,
        parent_id=setup["alternate"].id,
        title=SERIES_FACT,
        summary=SERIES_FACT,
        anchored_stack=[],
        accumulated_overlays=[],
        openable=True,
        source_table_id=first_table.id,
        source_proposal_id=proposal.id,
        now=BASE_TIME + timedelta(minutes=11),
    )
    app.state.evolution_proposal_store.decide(
        proposal.id,
        status="adopted",
        adopted_resource_type="canon_node",
        adopted_resource_id=adopted.id,
        decided_by_account_id=setup["author"].id,
        decided_at=BASE_TIME + timedelta(minutes=12),
    )
    app.state.library_service.set_mainline_node(
        setup["author"].id,
        setup["series"].id,
        adopted.id,
        now=BASE_TIME + timedelta(minutes=13),
    )

    second_time = BASE_TIME + timedelta(hours=2)
    app.state.platform_clock = lambda: second_time
    second_table = _ready_second_table(setup, second_time)
    assert second_table.canon_node_id == adopted.id
    assert setup["host_client"].post(
        f"/platform/api/tables/{second_table.id}/start"
    ).status_code == 200
    second_link = app.state.play_table_run_store.get_for_play_table(second_table.id)
    provider.second_run_id = second_link.run_id

    for turn in range(10):
        assert _run_go(
            app,
            second_table,
            setup["host"],
            f"phase8a-second-history-{turn}",
        )
    assert setup["host_client"].post(
        f"/platform/api/tables/{second_table.id}/suspend"
    ).status_code == 200
    assert setup["host_client"].post(
        f"/platform/api/tables/{second_table.id}/resume"
    ).status_code == 200
    if before_recall is not None:
        before_recall(app, setup)
    assert _run_go(app, second_table, setup["host"], "phase8a-second-recall")

    assert provider.recall_request is not None
    assert provider.recall_result_request is not None
    assert [tool.name for tool in provider.recall_request.tools] == [
        "recall_table_memory",
        "recall_series_memory",
    ]
    before_recall = _runtime_context(provider.recall_request)
    after_recall = _runtime_context(provider.recall_result_request)
    assert OLD_TABLE_EVENT not in json.dumps(
        before_recall["recentHistory"],
        ensure_ascii=False,
    )
    assert before_recall.get("historySummary") == after_recall.get("historySummary")
    by_request_id = {
        result["requestId"]: result
        for result in after_recall["toolResults"]
    }
    series_hits = by_request_id["series_fact"]["hits"]
    private_hits = by_request_id["series_private_negative"]["hits"]
    table_hits = by_request_id["table_old_event"]["hits"]
    if hybrid:
        assert series_hits[0]["versionRef"] == adopted.id
        assert PRIVATE_CROSS_TABLE not in {
            hit["snippet"] for hit in private_hits
        }
        assert any(OLD_TABLE_EVENT in hit["snippet"] for hit in table_hits)
    else:
        assert [hit["versionRef"] for hit in series_hits] == [adopted.id]
        assert private_hits == []
        assert OLD_TABLE_EVENT in table_hits[0]["snippet"]
    assert SERIES_FACT in series_hits[0]["snippet"]

    author_recall = StageAuthorMemoryTools(
        engine=app.state.engine,
        artifact_root=app.state.settings.trpg_artifact_root,
    )
    author_workspace = {
        "_runtimeContext": {"userId": setup["author"].qq_user_id}
    }
    author_hits = author_recall.recall_author_memory(
        {"query": AUTHOR_VERSION_FACT},
        author_workspace,
    )
    assert author_hits["ok"] is True
    assert [hit["versionRef"] for hit in author_hits["hits"]] == [
        first_table.scenario_version_id
    ]
    assert author_hits["hits"][0]["entityRef"]["scenarioId"] == setup["scenario"].id
    not_owned = author_recall.recall_author_memory(
        {"query": AUTHOR_VERSION_FACT, "seriesId": "ser_not_owned"},
        author_workspace,
    )
    assert not_owned["ok"] is False and not_owned["code"] == "series_not_found"
    outsider_recall = author_recall.recall_author_memory(
        {"query": AUTHOR_VERSION_FACT},
        {"_runtimeContext": {"userId": setup["outsider"].qq_user_id}},
    )
    assert outsider_recall["ok"] is True
    assert outsider_recall["hits"] == []
    for canary in (SAFETY_CANARY, RULE_CANARY):
        blocked = author_recall.recall_author_memory(
            {"query": canary},
            author_workspace,
        )
        assert blocked["ok"] is True
        assert blocked["hits"] == []

    assert setup["outsider_client"].get(
        f"/platform/api/tables/{first_table.id}/record"
    ).status_code == 404

    return {"app": app, "setup": setup, "provider": provider}


def test_phase8a_two_table_recall_author_search_and_negative_canaries(
    monkeypatch,
    tmp_path,
):
    _exercise_phase8a_two_table_recall_author_search_and_negative_canaries(
        monkeypatch,
        tmp_path,
    )
