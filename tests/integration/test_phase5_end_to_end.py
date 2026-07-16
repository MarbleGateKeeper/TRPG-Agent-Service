import asyncio
import json
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.integration.test_phase4_end_to_end import (
    FakeClock,
    _app,
    _open_table,
    _prepare_table,
    _provision,
    _publish_world,
)
from trpg_service.adapters.napcat.broker import NapCatActionBroker
from trpg_service.adapters.napcat.dispatcher import NapCatActionDispatcher
from trpg_service.adapters.napcat.onebot_events import NormalizedNapCatEvent
from trpg_service.ai.providers.base import ModelRequest, ModelResponse
from trpg_service.storage.achievement_awards import AchievementAwardStore
from trpg_service.storage.db import session_scope
from trpg_service.storage.evolution_proposals import EvolutionProposalStore
from trpg_service.storage.library import AchievementDefinitionStore
from trpg_service.storage.models import (
    CardNodeRecord,
    NapCatBindingRecord,
    SeatBindingRecord,
)
from trpg_service.storage.settlements import PlayTableSettlementStore
from trpg_service.tables.achievements import SYSTEM_FIRST_TABLE_ID

GROUP_ID = "91001"


@dataclass
class PhaseFiveProvider:
    requests: list[ModelRequest] = field(default_factory=list)
    seat_ids_by_table: dict[str, tuple[str, ...]] = field(default_factory=dict)
    awards_by_table: dict[str, tuple[tuple[str, str], ...]] = field(
        default_factory=dict
    )
    private_run_seat_key: str | None = None
    unhandled: list[tuple[str, str | None]] = field(default_factory=list)

    def configure_table(
        self,
        table_id: str,
        seat_ids: list[str],
        *,
        awards: list[tuple[str, str]] | None = None,
    ) -> None:
        self.seat_ids_by_table[table_id] = tuple(seat_ids)
        self.awards_by_table[table_id] = tuple(awards or ())

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        operation = request.metadata.get("operation")
        table_id = request.metadata.get("tableId")
        if request.purpose == "card-assist":
            return _response({"fit": True, "issues": []})
        if request.purpose == "run":
            deliveries = [
                {
                    "audience": "public",
                    "text": "PHASE5_PUBLIC_TURN_CANARY",
                }
            ]
            if self.private_run_seat_key is not None:
                deliveries.append(
                    {
                        "audience": "private",
                        "seatKeys": [self.private_run_seat_key],
                        "text": "PHASE5_PRIVATE_DELIVERY_CANARY",
                    }
                )
            return _response(
                {
                    "deliveries": deliveries
                }
            )
        if request.purpose == "table-narrative" and operation == "suspend":
            return _response(
                {
                    "narrative": "PHASE5_SUSPEND_NARRATIVE",
                    "summary": "PHASE5_SUSPEND_SUMMARY",
                }
            )
        if request.purpose == "table-narrative" and operation == "resume":
            return _response({"narrative": "PHASE5_RESUME_NARRATIVE"})
        if request.purpose == "table-narrative" and operation == "ending-evaluation":
            return _response(
                {
                    "hasNaturalEnding": False,
                    "options": [{"text": "Seal the lantern gate and return home."}],
                }
            )
        if request.purpose == "table-narrative" and operation == "ending-narrative":
            return ModelResponse(text="PHASE5_ENDING_NARRATIVE")
        if request.purpose == "table-narrative" and operation == "settlement-summary":
            seat_ids = self.seat_ids_by_table[table_id]
            return _response(
                {
                    "summary": f"Settlement summary for {table_id}.",
                    "seats": [
                        {
                            "seatId": seat_id,
                            "summary": f"Experience slice for {seat_id}.",
                            "highlights": ["Held the lantern gate."],
                            "stateChanges": ["Carries a silver gate mark."],
                        }
                        for seat_id in seat_ids
                    ],
                }
            )
        if (
            request.purpose == "table-narrative"
            and operation == "achievement-adjudication"
        ):
            return _response(
                {
                    "awards": [
                        {
                            "definitionId": definition_id,
                            "seatId": seat_id,
                            "reason": "The table satisfied the authored condition.",
                        }
                        for definition_id, seat_id in self.awards_by_table.get(
                            table_id,
                            (),
                        )
                    ]
                }
            )
        if request.purpose == "table-narrative" and operation == "evolution-extraction":
            return _response(
                {
                    "overlay": {
                        "title": "Lantern Gate Echoes",
                        "summary": "Travelers repeat what happened at the gate.",
                        "materials": [
                            {
                                "kind": "rumor",
                                "name": "The Silver Mark",
                                "description": "Gatekeepers recognize the returning company.",
                            }
                        ],
                    },
                    "world": {
                        "title": "The Open Lantern Road",
                        "summary": "Trade now crosses the old boundary.",
                        "stateDelta": {"lanternGate": "open"},
                        "anchoredStack": ["MODEL_FORGED_ANCHOR"],
                        "accumulatedOverlays": ["MODEL_FORGED_OVERLAY"],
                    },
                }
            )
        self.unhandled.append((request.purpose, operation))
        raise AssertionError(f"unhandled model request: {request.purpose}/{operation}")


def _response(payload: dict) -> ModelResponse:
    return ModelResponse(text=json.dumps(payload))


def _install_provider(app, provider: PhaseFiveProvider) -> None:
    dispatcher = NapCatActionDispatcher()
    app.state.napcat_dispatcher = dispatcher
    app.state.napcat_broker = NapCatActionBroker(dispatcher)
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


def _group_event(*, message_id: int, user_id: str, text: str) -> dict:
    return {
        "post_type": "message",
        "message_type": "group",
        "group_id": int(GROUP_ID),
        "user_id": int(user_id),
        "message_id": message_id,
        "raw_message": text,
    }


def _login(client: TestClient, qq_user_id: str, password: str) -> None:
    client.cookies.clear()
    response = client.post(
        "/platform/api/auth/login",
        json={"username": qq_user_id, "password": password},
    )
    assert response.status_code == 200


def _accepted_seat_ids(app, table_id: str) -> list[str]:
    return [
        seat.id
        for seat in app.state.play_table_seat_store.seats_for(table_id)
        if seat.invite_status == "accepted"
    ]


def _terminal_nodes(app, table_id: str) -> list[CardNodeRecord]:
    with session_scope(app.state.engine) as session:
        nodes = list(
            session.scalars(
                select(CardNodeRecord)
                .where(CardNodeRecord.source_table_id == table_id)
                .order_by(CardNodeRecord.created_at, CardNodeRecord.id)
            )
        )
        for node in nodes:
            session.expunge(node)
        return nodes


def _prepare_active_table(
    app,
    *,
    host,
    players,
    scenario_code: str,
    series_id: str,
    rule_version_id: str,
    clock: FakeClock,
    label: str,
):
    table = _open_table(app, host.id, scenario_code, clock)
    cards = _prepare_table(
        app,
        table=table,
        host=host,
        players=players,
        series_id=series_id,
        rule_version_id=rule_version_id,
        clock=clock,
        label=label,
    )
    return table, cards


def _qq_settle(
    client: TestClient,
    *,
    host_qq: str,
    selection: int,
    message_id: int,
) -> tuple[dict, dict, dict]:
    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            _group_event(
                message_id=message_id,
                user_id=host_qq,
                text="/结团",
            )
        )
        options = websocket.receive_json()
        websocket.send_json(
            _group_event(
                message_id=message_id + 1,
                user_id=host_qq,
                text=f"/选 {selection}",
            )
        )
        narrative = websocket.receive_json()
        announcement = websocket.receive_json()
    return options, narrative, announcement


def test_phase5_settlement_evolution_reopen_abort_and_suspended_end_to_end(
    tmp_path: Path,
):
    clock = FakeClock()
    app = _app(tmp_path, clock)
    author, author_password = _provision(app, "93001", clock)
    host, host_password = _provision(app, "93002", clock)
    player_one, player_one_password = _provision(app, "93003", clock)
    player_two, player_two_password = _provision(app, "93004", clock)
    outsider, outsider_password = _provision(app, "93005", clock)
    series, rule_version, scenario, scenario_version = _publish_world(
        app,
        author.id,
        clock,
    )
    app.state.library_service.set_scenario_evolution_profile(
        author.id,
        scenario.id,
        "full",
        now=clock.advance(minutes=1),
    )
    app.state.content_entry_service.persist_document(
        scenario_version.id,
        "phase5-reveal",
        {"truth": {"text": "PHASE5_REVEAL_TRUTH_CANARY"}},
        audience_by_key={"truth": ["reveal-on-settlement"]},
        document_role="settlement-reveal",
    )
    definitions = AchievementDefinitionStore(app.state.engine)
    visible_definition = definitions.create(
        scope_type="series",
        scope_id=series.id,
        name="Lantern Witness",
        condition_text="Hold the lantern gate.",
        hidden=False,
        now=clock.advance(minutes=1),
    )
    hidden_definition = definitions.create(
        scope_type="scenario",
        scope_id=scenario.id,
        name="The Silver Name",
        condition_text="Learn the gate's hidden name.",
        hidden=True,
        now=clock.advance(minutes=1),
    )
    correction_definition = definitions.create(
        scope_type="scenario",
        scope_id=scenario.id,
        name="Host Correction",
        condition_text="Added by the host during the correction window.",
        hidden=False,
        now=clock.advance(minutes=1),
    )

    with TestClient(app, base_url="https://trpg.example") as client:
        provider = PhaseFiveProvider()
        _install_provider(app, provider)
        app.state.table_run_service.validation_bridge = SimpleNamespace(
            validate=lambda _path, schema=None: SimpleNamespace(ok=True, returncode=0)
        )
        _login(client, host.qq_user_id, host_password)

        main_table, main_cards = _prepare_active_table(
            app,
            host=host,
            players=(player_one, player_two),
            scenario_code=scenario.share_code,
            series_id=series.id,
            rule_version_id=rule_version.id,
            clock=clock,
            label="Phase Five Main",
        )
        main_seats = app.state.play_table_seat_store.seats_for(main_table.id)
        main_seats_by_account = {
            seat.player_account_id: seat for seat in main_seats
        }
        provider.configure_table(
            main_table.id,
            _accepted_seat_ids(app, main_table.id),
            awards=[
                (visible_definition.id, main_seats_by_account[host.id].id),
                (hidden_definition.id, main_seats_by_account[player_one.id].id),
            ],
        )
        safety_sources = {
            host.id: "PHASE5_HOST_SAFETY_SOURCE",
            player_one.id: "PHASE5_PLAYER_ONE_SAFETY_SOURCE",
            player_two.id: "PHASE5_PLAYER_TWO_SAFETY_SOURCE",
        }
        for account_id, source in safety_sources.items():
            app.state.table_service.set_safety_notes(
                account_id,
                main_table.id,
                source,
                now=clock.advance(minutes=1),
            )
        identities = (host.id, player_one.id, player_two.id, author.id, outsider.id)
        for account_id in identities:
            assert not app.state.settlement_visibility_service.readable(
                account_id,
                main_table.id,
                "safety-source",
                subject_seat_id=main_seats_by_account[player_one.id].id,
            )

        started = client.post(f"/platform/api/tables/{main_table.id}/start")
        assert started.status_code == 200
        assert started.json()["status"] == "active"
        main_link = app.state.play_table_run_store.get_for_play_table(main_table.id)
        assert main_link is not None
        provider.private_run_seat_key = (
            app.state.floor_runtime.seat_binding_store.seat_key_for_run_user(
                main_link.table_id,
                main_link.run_id,
                player_two.qq_user_id,
            )
        )
        assert provider.private_run_seat_key is not None
        run_actions = asyncio.run(
            app.state.floor_runtime.process_run_events(
                [
                    NormalizedNapCatEvent(
                        kind="message",
                        scope="private",
                        user_id=player_one.qq_user_id,
                        group_id=None,
                        message_id="phase5-private",
                        text="PHASE5_PRIVATE_LINE_CANARY",
                        raw={},
                    ),
                    NormalizedNapCatEvent(
                        kind="message",
                        scope="private",
                        user_id=player_two.qq_user_id,
                        group_id=None,
                        message_id="phase5-private-other",
                        text="PHASE5_OTHER_PRIVATE_LINE_CANARY",
                        raw={},
                    ),
                    NormalizedNapCatEvent(
                        kind="message",
                        scope="group",
                        user_id=host.qq_user_id,
                        group_id=GROUP_ID,
                        message_id="phase5-go",
                        text="/go",
                        raw={},
                    ),
                ]
            )
        )
        assert {action["params"]["message"] for action in run_actions} == {
            "PHASE5_PUBLIC_TURN_CANARY",
            "PHASE5_PRIVATE_DELIVERY_CANARY",
        }
        private_action = next(
            action
            for action in run_actions
            if action["params"]["message"] == "PHASE5_PRIVATE_DELIVERY_CANARY"
        )
        assert private_action["action"] == "send_private_msg"
        assert private_action["params"]["user_id"] == int(player_two.qq_user_id)
        for action in run_actions:
            assert app.state.floor_runtime.outbox.mark_receipt(
                action["echo"],
                {
                    "status": "ok",
                    "retcode": 0,
                    "echo": action["echo"],
                },
            )

        options, ending, announcement = _qq_settle(
            client,
            host_qq=host.qq_user_id,
            selection=1,
            message_id=100,
        )
        assert "/选 1" in options["params"]["message"]
        assert "/自定义 " in options["params"]["message"]
        assert ending["params"]["message"] == "PHASE5_ENDING_NARRATIVE"
        assert "已结团" in announcement["params"]["message"]
        assert app.state.play_table_store.get(main_table.id).status == "settled"

        host_settlement_response = client.get(
            f"/platform/api/tables/{main_table.id}/settlement"
        )
        assert host_settlement_response.status_code == 200
        host_settlement = host_settlement_response.json()
        assert host_settlement["summary"] == (
            f"Settlement summary for {main_table.id}."
        )
        assert set(host_settlement["seatSummaries"]) == {
            seat.id for seat in main_seats
        }
        assert host_settlement["publicLog"]["memberId"] is not None
        assert any(
            entry["document"] == "phase5-reveal"
            and entry["payloadKind"] == "json"
            for entry in host_settlement["revealEntries"]
        )
        serialized_host_settlement = json.dumps(host_settlement)
        assert all(
            source not in serialized_host_settlement
            for source in safety_sources.values()
        )

        settlement_record = PlayTableSettlementStore(app.state.engine).get_for_table(
            main_table.id
        )
        assert settlement_record is not None
        main_nodes = _terminal_nodes(app, main_table.id)
        assert len(main_nodes) == 3
        assert {node.kind for node in main_nodes} == {"settled"}
        main_seat_by_card = {seat.card_id: seat for seat in main_seats}
        for node in main_nodes:
            seat = main_seat_by_card[node.card_id]
            assert node.experience == [host_settlement["seatSummaries"][seat.id]]
        assert {node.card_id for node in main_nodes} == {
            card.id for card in main_cards.values()
        }

        active_achievements = host_settlement["achievements"]
        assert {item["source"] for item in active_achievements} == {
            "ai",
            "milestone",
        }
        assert sum(
            item["definitionId"] == SYSTEM_FIRST_TABLE_ID
            for item in active_achievements
        ) == 3
        hidden_award = next(
            item
            for item in active_achievements
            if item["definitionId"] == hidden_definition.id
        )
        assert hidden_award["hidden"] is True
        assert hidden_award["source"] == "ai"

        correction = client.post(
            f"/platform/api/tables/{main_table.id}/achievements",
            json={
                "seatId": main_seats_by_account[player_two.id].id,
                "definitionId": correction_definition.id,
            },
        )
        assert correction.status_code == 201
        assert correction.json()["source"] == "host"
        revoked = client.post(
            f"/platform/api/tables/{main_table.id}/achievements/"
            f"{correction.json()['id']}/revoke"
        )
        assert revoked.status_code == 200
        assert revoked.json()["revokedAt"] is not None
        assert correction.json()["id"] not in {
            item["id"]
            for item in client.get(
                f"/platform/api/tables/{main_table.id}/settlement"
            ).json()["achievements"]
        }

        _login(client, player_one.qq_user_id, player_one_password)
        player_settlement_response = client.get(
            f"/platform/api/tables/{main_table.id}/settlement"
        )
        assert player_settlement_response.status_code == 200
        player_settlement = player_settlement_response.json()
        other_private_line = next(
            item
            for item in player_settlement["privateLines"]
            if item["playerAccountId"] == player_two.id
        )
        assert other_private_line["runtimeSeatKey"] is not None
        assert other_private_line["memberId"] is not None
        assert player_settlement["audits"] == []

        _login(client, outsider.qq_user_id, outsider_password)
        assert (
            client.get(f"/platform/api/tables/{main_table.id}/settlement").status_code
            == 404
        )
        _login(client, author.qq_user_id, author_password)
        author_settlement_response = client.get(
            f"/platform/api/tables/{main_table.id}/settlement"
        )
        assert author_settlement_response.status_code == 200
        assert author_settlement_response.json()["audits"]
        for account_id in identities:
            assert not app.state.settlement_visibility_service.readable(
                account_id,
                main_table.id,
                "safety-source",
                subject_seat_id=main_seats_by_account[player_one.id].id,
            )

        proposal_store = EvolutionProposalStore(app.state.engine)
        generated_proposals = [
            proposal
            for proposal in proposal_store.list_for_series(series.id)
            if proposal.table_id == main_table.id
        ]
        assert {proposal.channel for proposal in generated_proposals} == {
            "overlay",
            "world",
        }
        world_proposal = next(
            proposal
            for proposal in generated_proposals
            if proposal.channel == "world"
        )
        overlay_proposal = next(
            proposal
            for proposal in generated_proposals
            if proposal.channel == "overlay"
        )
        downgrade_table = app.state.table_service.open_table(
            host.id,
            GROUP_ID,
            scenario.share_code,
            now=clock.advance(minutes=1),
        )
        downgrade_candidate = proposal_store.create(
            table_id=downgrade_table.id,
            series_id=series.id,
            channel="world",
            payload={
                "title": "A Smaller Lantern Echo",
                "summary": "This world change should become an overlay.",
                "stateDelta": {"lanternRumor": "widespread"},
                "anchoredStack": ["MODEL_FORGED_ANCHOR"],
                "accumulatedOverlays": ["MODEL_FORGED_OVERLAY"],
            },
            created_at=clock.advance(minutes=1),
        )
        listed = client.get(
            "/platform/api/author/proposals",
            params={"seriesId": series.id},
        )
        assert listed.status_code == 200
        assert {item["id"] for item in listed.json()["proposals"]} == {
            overlay_proposal.id,
            world_proposal.id,
            downgrade_candidate.id,
        }
        adopted = client.post(
            f"/platform/api/author/proposals/{world_proposal.id}/adopt"
        )
        downgraded = client.post(
            f"/platform/api/author/proposals/{downgrade_candidate.id}/downgrade"
        )
        assert adopted.status_code == 200
        assert adopted.json()["status"] == "adopted"
        assert adopted.json()["adoptedResourceType"] == "canon_node"
        adopted_node = app.state.library_service.canon_nodes.get(
            adopted.json()["adoptedResourceId"]
        )
        current_series = app.state.library_service.series.get(series.id)
        assert adopted_node.source_table_id == main_table.id
        assert adopted_node.parent_id == (
            main_table.canon_node_id or current_series.mainline_node_id
        )
        assert adopted_node.anchored_stack == [rule_version.id]
        assert adopted_node.accumulated_overlays == []
        assert downgraded.status_code == 200
        assert downgraded.json()["status"] == "downgraded"
        assert downgraded.json()["adoptedResourceType"] == (
            "content_package_version"
        )
        downgraded_version = app.state.library_service.content_packages.get_version(
            downgraded.json()["adoptedResourceId"]
        )
        downgraded_package = app.state.library_service.content_packages.get(
            downgraded_version.package_id
        )
        assert downgraded_package.series_id == series.id
        assert downgraded_package.kind == "background"
        assert downgraded_package.overlay is True

        _login(client, host.qq_user_id, host_password)
        with client.websocket_connect(
            "/ws/napcat?access_token=test-token"
        ) as websocket:
            websocket.send_json(
                _group_event(
                    message_id=200,
                    user_id=host.qq_user_id,
                    text=f"/重开 {main_table.id}",
                )
            )
            reopen_actions = [websocket.receive_json() for _ in range(4)]
        replay_id = app.state.play_table_store.get(main_table.id).reopened_as
        assert replay_id is not None
        assert sum(
            action["action"] == "send_private_msg" for action in reopen_actions
        ) == 3
        assert any(
            action["action"] == "send_group_msg"
            and main_table.id in action["params"]["message"]
            and replay_id in action["params"]["message"]
            for action in reopen_actions
        )
        player_one_current = next(
            node
            for node in main_nodes
            if node.card_id == main_cards[player_one.id].id
        )
        host_choice = client.post(
            f"/platform/api/tables/{replay_id}/respond",
            json={"accept": True, "cardChoice": "snapshot"},
        )
        _login(client, player_one.qq_user_id, player_one_password)
        player_one_choice = client.post(
            f"/platform/api/tables/{replay_id}/respond",
            json={
                "accept": True,
                "cardChoice": "current",
                "nodeId": player_one_current.id,
            },
        )
        _login(client, player_two.qq_user_id, player_two_password)
        player_two_choice = client.post(
            f"/platform/api/tables/{replay_id}/respond",
            json={"accept": True, "cardChoice": "snapshot"},
        )
        assert host_choice.status_code == 200
        assert host_choice.json()["seat"]["ready"] is True
        assert player_one_choice.status_code == 200
        assert player_one_choice.json()["seat"]["sourceNodeId"] == (
            player_one_current.id
        )
        assert player_one_choice.json()["seat"]["ready"] is True
        assert player_two_choice.status_code == 200
        assert player_two_choice.json()["seat"]["ready"] is True
        assert app.state.play_table_store.get(replay_id).status == "ready"

        _login(client, host.qq_user_id, host_password)
        aborted_table, aborted_cards = _prepare_active_table(
            app,
            host=host,
            players=(player_one, player_two),
            scenario_code=scenario.share_code,
            series_id=series.id,
            rule_version_id=rule_version.id,
            clock=clock,
            label="Phase Five Aborted",
        )
        provider.configure_table(
            aborted_table.id,
            _accepted_seat_ids(app, aborted_table.id),
        )
        assert (
            client.post(f"/platform/api/tables/{aborted_table.id}/start").status_code
            == 200
        )
        aborted_options, _, aborted_announcement = _qq_settle(
            client,
            host_qq=host.qq_user_id,
            selection=2,
            message_id=300,
        )
        assert "/选 1" in aborted_options["params"]["message"]
        assert "2." in aborted_options["params"]["message"]
        assert "已中止" in aborted_announcement["params"]["message"]
        aborted_settlement = PlayTableSettlementStore(
            app.state.engine
        ).get_for_table(aborted_table.id)
        assert aborted_settlement is not None
        assert aborted_settlement.kind == "aborted"
        aborted_nodes = _terminal_nodes(app, aborted_table.id)
        assert len(aborted_nodes) == 3
        assert {node.kind for node in aborted_nodes} == {"aborted"}
        assert {node.card_id for node in aborted_nodes} == {
            card.id for card in aborted_cards.values()
        }
        assert [
            proposal
            for proposal in proposal_store.list_for_series(series.id)
            if proposal.table_id == aborted_table.id
        ] == []
        assert AchievementAwardStore(app.state.engine).list_for_table(
            aborted_table.id
        ) == []

        suspended_table, _ = _prepare_active_table(
            app,
            host=host,
            players=(player_one, player_two),
            scenario_code=scenario.share_code,
            series_id=series.id,
            rule_version_id=rule_version.id,
            clock=clock,
            label="Phase Five Suspended",
        )
        provider.configure_table(
            suspended_table.id,
            _accepted_seat_ids(app, suspended_table.id),
        )
        assert (
            client.post(f"/platform/api/tables/{suspended_table.id}/start").status_code
            == 200
        )
        with client.websocket_connect(
            "/ws/napcat?access_token=test-token"
        ) as websocket:
            websocket.send_json(
                _group_event(
                    message_id=400,
                    user_id=host.qq_user_id,
                    text="/挂桌",
                )
            )
            suspended_message = websocket.receive_json()
        assert suspended_message["params"]["message"] == (
            "PHASE5_SUSPEND_NARRATIVE"
        )
        assert app.state.play_table_store.get(suspended_table.id).status == (
            "suspended"
        )
        _qq_settle(
            client,
            host_qq=host.qq_user_id,
            selection=1,
            message_id=410,
        )
        assert app.state.play_table_store.get(suspended_table.id).status == "settled"
        suspended_operations = [
            request.metadata.get("operation")
            for request in provider.requests
            if request.metadata.get("tableId") == suspended_table.id
        ]
        assert "suspend" in suspended_operations
        assert "ending-evaluation" in suspended_operations
        assert "settlement-summary" in suspended_operations
        assert "resume" not in suspended_operations
        assert {node.kind for node in _terminal_nodes(app, suspended_table.id)} == {
            "settled"
        }
        with session_scope(app.state.engine) as session:
            assert session.scalar(
                select(NapCatBindingRecord).where(
                    NapCatBindingRecord.group_id == GROUP_ID
                )
            ) is None
            assert {
                binding.status
                for binding in session.scalars(select(SeatBindingRecord))
            } == {"inactive"}
        assert provider.unhandled == []
