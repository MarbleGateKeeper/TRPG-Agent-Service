import asyncio
import json
from datetime import timedelta

from tests.integration.test_platform_tables_api import (
    NOW,
    _ready_phase4_table,
    _setup,
)
from trpg_service.adapters.napcat.onebot_events import NormalizedNapCatEvent
from trpg_service.ai.providers.fake import FakeModelProvider
from trpg_service.storage.achievement_awards import AchievementAwardStore


def _finish_table(setup) -> dict:
    table = setup["table"]
    requested = setup["host_client"].post(
        f"/platform/api/tables/{table.id}/settlement"
    )
    assert requested.status_code == 200
    if requested.json()["kind"] is not None:
        return requested.json()
    confirmed = setup["host_client"].post(
        f"/platform/api/tables/{table.id}/settlement/confirm",
        json={"selection": 1},
    )
    assert confirmed.status_code == 200
    return confirmed.json()


def _read_resource(client, table_id: str, resource_id: str) -> dict:
    response = client.get(
        f"/platform/api/tables/{table_id}/record/members/{resource_id}",
        params={"offset": 0, "limit": 20_000},
    )
    assert response.status_code == 200
    return response.json()


def test_phase6_records_hall_full_lifecycle_contract(tmp_path):
    setup = _setup(
        tmp_path,
        fake_build_response=json.dumps(
            {
                "hasNaturalEnding": False,
                "options": [{"text": "Close the crossing and leave."}],
            }
        ),
    )
    app = setup["app"]
    table = _ready_phase4_table(setup)
    player_seat = app.state.play_table_seat_store.get_by_player(
        table.id,
        setup["player"].id,
    )
    app.state.play_table_seat_store.set_safety_notes(
        player_seat.id,
        "PHASE6_SAFETY_SOURCE_CANARY",
        now=NOW,
    )
    app.state.content_entry_service.persist_entry(
        version_ref=table.scenario_version_id,
        document="truth",
        document_key="phase6-crossing",
        payload={"text": "PHASE6_REVEAL_CANARY"},
        audience=["reveal-on-settlement"],
        position=0,
        document_role="scenario-truth",
    )
    assert setup["host_client"].post(
        f"/platform/api/tables/{table.id}/start"
    ).status_code == 200
    link = app.state.play_table_run_store.get_for_play_table(table.id)
    assert link is not None
    seats = app.state.play_table_seat_store.seats_for(table.id)
    accounts = {account.id: account for account in (setup["host"], setup["player"])}
    seat_keys = {
        seat.player_account_id: app.state.floor_runtime.seat_binding_store.seat_key_for_run_user(
            link.table_id,
            link.run_id,
            accounts[seat.player_account_id].qq_user_id,
        )
        for seat in seats
    }
    assert all(seat_keys.values())
    response_text = "\n".join(
        ["〔公开〕PHASE6_ARTIFACT_PUBLIC_CANARY"]
        + [
            f"〔私·{seat_key}〕PHASE6_PRIVATE_{account_id}"
            for account_id, seat_key in seat_keys.items()
        ]
    )
    app.state.floor_runtime.provider = FakeModelProvider(
        {"run": response_text, "run-world": response_text}
    )
    actions = asyncio.run(
        app.state.floor_runtime.process_run_events(
            [
                NormalizedNapCatEvent(
                    kind="message",
                    scope="private",
                    user_id=setup["player"].qq_user_id,
                    group_id=None,
                    message_id="phase6-e2e-private",
                    text="PHASE6_PRIVATE_INPUT",
                    raw={},
                ),
                NormalizedNapCatEvent(
                    kind="message",
                    scope="group",
                    user_id=setup["host"].qq_user_id,
                    group_id=table.group_id,
                    message_id="phase6-e2e-go",
                    text="/go",
                    raw={},
                ),
            ]
        )
    )
    assert len(actions) == 3

    active_player = setup["player_client"].get(
        f"/platform/api/tables/{table.id}/record"
    )
    assert active_player.status_code == 200
    assert active_player.json()["settlement"] is None
    assert {
        item["seatId"]
        for item in active_player.json()["resources"]
        if item["kind"] == "private"
    } == {player_seat.id}
    assert setup["outsider_client"].get(
        f"/platform/api/tables/{table.id}/record"
    ).status_code == 404
    host_resources = setup["host_client"].get(
        f"/platform/api/tables/{table.id}/record"
    ).json()["resources"]
    other_private = next(
        item
        for item in host_resources
        if item["kind"] == "private" and item["seatId"] != player_seat.id
    )
    assert setup["player_client"].get(
        f"/platform/api/tables/{table.id}/record/members/{other_private['resourceId']}"
    ).status_code == 404

    finished = _finish_table(setup)
    replayed = setup["host_client"].post(
        f"/platform/api/tables/{table.id}/settlement"
    )
    assert replayed.status_code == 200
    assert replayed.json()["decisionId"] == finished["decisionId"]
    assert replayed.json()["settlement"] == finished["settlement"]
    decision = app.state.play_table_settlement_decision_store.completed_for_table(
        table.id
    )
    assert decision is not None

    hidden_canon = app.state.library_service.create_canon_node(
        setup["author"].id,
        setup["series"].id,
        parent_id=setup["alternate"].id,
        title="PHASE6_HIDDEN_CANON",
        anchored_stack=[],
        accumulated_overlays=[],
        openable=False,
        now=NOW + timedelta(minutes=2),
    )
    proposal = app.state.evolution_proposal_store.create(
        table_id=table.id,
        series_id=setup["series"].id,
        channel="world",
        payload={"title": "PHASE6_ADOPTED_CANON"},
        created_at=NOW + timedelta(minutes=3),
    )
    adopted = app.state.library_service.create_canon_node(
        setup["author"].id,
        setup["series"].id,
        parent_id=setup["alternate"].id,
        title="PHASE6_ADOPTED_CANON",
        anchored_stack=[],
        accumulated_overlays=[],
        openable=True,
        source_table_id=table.id,
        source_proposal_id=proposal.id,
        now=NOW + timedelta(minutes=4),
    )
    app.state.evolution_proposal_store.decide(
        proposal.id,
        status="adopted",
        adopted_resource_type="canon_node",
        adopted_resource_id=adopted.id,
        decided_by_account_id=setup["author"].id,
        decided_at=NOW + timedelta(minutes=5),
    )
    player_card = app.state.character_card_store.get(player_seat.card_id)
    root = next(
        node
        for node in app.state.card_node_store.tree_for_card(player_card.id)
        if node.parent_id is None
    )
    died = app.state.card_node_store.create_child(
        card_id=player_card.id,
        parent_id=root.id,
        sheet=player_card.sheet,
        rule_version_ref=player_card.rule_version_ref,
        kind="died",
        source_table_id=table.id,
        experience=[{"summary": "PHASE6_DIED_CANARY"}],
        now=NOW + timedelta(minutes=6),
    )
    hidden_award = app.state.library_service.create_achievement(
        setup["author"].id,
        scope_type="series",
        scope_id=setup["series"].id,
        name="PHASE6_HIDDEN_AWARD",
        condition_text="Awarded only after settlement.",
        hidden=True,
        now=NOW,
    )
    AchievementAwardStore(app.state.engine).create(
        definition_id=hidden_award.id,
        player_account_id=setup["player"].id,
        table_id=table.id,
        seat_id=player_seat.id,
        source="host",
        awarded_by_account_id=setup["host"].id,
        awarded_at=NOW + timedelta(minutes=7),
    )
    active = app.state.table_service.open_table(
        setup["host"].id,
        "81001",
        setup["scenario"].share_code,
        now=NOW + timedelta(hours=1),
    )
    app.state.table_service.invite(
        setup["host"].id,
        active.id,
        setup["player"].qq_user_id,
        now=NOW + timedelta(hours=1),
    )
    app.state.library_service.set_publish_level(
        setup["author"].id,
        "series",
        setup["series"].id,
        "public",
        now=NOW,
    )

    home = setup["player_client"].get(
        f"/platform/api/series/{setup['series'].id}/home"
    )
    assert home.status_code == 200
    home_payload = home.json()
    assert set(home_payload) == {
        "series",
        "encyclopedia",
        "timeline",
        "tables",
        "hallOfFame",
    }
    assert hidden_canon.id not in {item["id"] for item in home_payload["encyclopedia"]}
    adopted_item = next(item for item in home_payload["timeline"] if item["id"] == adopted.id)
    assert adopted_item["adoptedProposal"]["adoptedResourceId"] == adopted.id
    assert next(item for item in home_payload["hallOfFame"] if item["nodeId"] == died.id)["kind"] == "died"
    assert table.id in {item["id"] for item in home_payload["tables"]}

    record = setup["player_client"].get(
        f"/platform/api/tables/{table.id}/record"
    ).json()
    assert record["endingNarrative"] == decision.narrative
    assert record["audits"] == []
    public_ref = next(item for item in record["resources"] if item["kind"] == "public")
    reveal_ref = next(
        item for item in record["resources"] if item["kind"] == "reveal-on-settlement"
    )
    assert "PHASE6_ARTIFACT_PUBLIC_CANARY" in _read_resource(
        setup["player_client"], table.id, public_ref["resourceId"]
    )["text"]
    assert "PHASE6_REVEAL_CANARY" in _read_resource(
        setup["player_client"], table.id, reveal_ref["resourceId"]
    )["text"]
    assert "PHASE6_PRIVATE_" in _read_resource(
        setup["player_client"], table.id, other_private["resourceId"]
    )["text"]
    assert setup["outsider_client"].get(
        f"/platform/api/tables/{table.id}/record/members/{public_ref['resourceId']}"
    ).status_code == 404

    personal = setup["player_client"].get("/platform/api/me/record").json()
    card = next(item for item in personal["cards"] if item["id"] == player_card.id)
    settled_node = next(item for item in card["nodes"] if item["kind"] == "settled")
    assert settled_node["experience"][0] == finished["settlement"]["seatSummaries"][player_seat.id]
    assert "PHASE6_HIDDEN_AWARD" in {item["name"] for item in personal["achievements"]}

    author = setup["author_client"].get(
        f"/platform/api/author/scenarios/{setup['scenario'].id}/tables"
    )
    assert author.status_code == 200
    author_tables = {item["id"]: item for item in author.json()["tables"]}
    assert author_tables[active.id]["record"] is None
    assert "resources" not in author_tables[active.id]
    assert author_tables[table.id]["record"]["audits"]
    assert setup["player_client"].get(
        f"/platform/api/author/scenarios/{setup['scenario'].id}/tables"
    ).status_code == 404
    npc = setup["author_client"].get(
        f"/platform/api/author/series/{setup['series'].id}/cards",
        params={"query": "Player Phase Four"},
    )
    assert npc.status_code == 200
    npc_card = next(item for item in npc.json()["cards"] if item["cardId"] == player_card.id)
    assert npc_card["ownerAccountId"] == setup["player"].id
    assert npc_card["readOnly"] is True
    assert {item["kind"] for item in npc_card["chapters"]} >= {"settled", "died"}

    serialized = json.dumps(
        [home_payload, record, personal, author.json(), npc.json()],
        ensure_ascii=False,
    )
    assert "PHASE6_SAFETY_SOURCE_CANARY" not in serialized
