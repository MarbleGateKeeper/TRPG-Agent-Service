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
from trpg_service.storage.models import PlayTableRecord


def _settle(setup) -> dict:
    table = setup["table"]
    requested = setup["host_client"].post(
        f"/platform/api/tables/{table.id}/settlement"
    )
    assert requested.status_code == 200
    if requested.json()["kind"] is not None:
        return requested.json()["settlement"]
    confirmed = setup["host_client"].post(
        f"/platform/api/tables/{table.id}/settlement/confirm",
        json={"selection": 1},
    )
    assert confirmed.status_code == 200
    return confirmed.json()["settlement"]


def _record_resource(client, table_id: str, resource_id: str, *, limit: int = 4096):
    return client.get(
        f"/platform/api/tables/{table_id}/record/members/{resource_id}",
        params={"offset": 0, "limit": limit},
    )


def test_table_record_reads_each_resource_with_visibility_and_merges_decision_narrative(
    tmp_path,
):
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
        "SAFETY_SOURCE_CANARY",
        now=NOW,
    )
    app.state.content_entry_service.persist_entry(
        version_ref=table.scenario_version_id,
        document="truth",
        document_key="crossing",
        payload={"text": "REVEAL_ENTRY_CANARY"},
        audience=["reveal-on-settlement"],
        position=0,
        document_role="scenario-truth",
    )
    assert setup["host_client"].post(
        f"/platform/api/tables/{table.id}/start"
    ).status_code == 200
    run_link = app.state.play_table_run_store.get_for_play_table(table.id)
    assert run_link is not None
    seats = app.state.play_table_seat_store.seats_for(table.id)
    seat_keys = {
        seat.player_account_id: app.state.floor_runtime.seat_binding_store.seat_key_for_run_user(
            run_link.table_id,
            run_link.run_id,
            next(
                account.qq_user_id
                for account in (setup["host"], setup["player"])
                if account.id == seat.player_account_id
            ),
        )
        for seat in seats
    }
    assert all(seat_keys.values())
    run_response = "\n".join(
        f"〔私·{seat_key}〕私线记录_PRIVATE_LOG_{account_id}"
        for account_id, seat_key in seat_keys.items()
    )
    app.state.floor_runtime.provider = FakeModelProvider(
        {"run": run_response, "run-world": run_response}
    )
    actions = asyncio.run(
        app.state.floor_runtime.process_run_events(
            [
                NormalizedNapCatEvent(
                    kind="message",
                    scope="private",
                    user_id=setup["player"].qq_user_id,
                    group_id=None,
                    message_id="phase6-private-input",
                    text="PRIVATE_INPUT_CANARY",
                    raw={},
                ),
                NormalizedNapCatEvent(
                    kind="message",
                    scope="group",
                    user_id=setup["host"].qq_user_id,
                    group_id=table.group_id,
                    message_id="phase6-run-trigger",
                    text="/go",
                    raw={},
                ),
            ]
        )
    )
    assert len(actions) == 2

    active_player = setup["player_client"].get(
        f"/platform/api/tables/{table.id}/record"
    )
    assert active_player.status_code == 200
    active_payload = active_player.json()
    assert active_payload["settlement"] is None
    assert {item["kind"] for item in active_payload["resources"]} == {
        "public",
        "private",
    }
    assert {
        item["seatId"]
        for item in active_payload["resources"]
        if item["kind"] == "private"
    } == {player_seat.id}
    assert setup["outsider_client"].get(
        f"/platform/api/tables/{table.id}/record"
    ).status_code == 404

    host_directory = setup["host_client"].get(
        f"/platform/api/tables/{table.id}/record"
    ).json()
    other_private = next(
        item
        for item in host_directory["resources"]
        if item["kind"] == "private" and item["seatId"] != player_seat.id
    )
    assert _record_resource(
        setup["player_client"],
        table.id,
        other_private["resourceId"],
    ).status_code == 404

    _settle(setup)
    decision = app.state.play_table_settlement_decision_store.completed_for_table(
        table.id
    )
    assert decision is not None and decision.narrative
    terminal = setup["player_client"].get(
        f"/platform/api/tables/{table.id}/record"
    )
    assert terminal.status_code == 200
    payload = terminal.json()
    assert payload["settlement"]["tableId"] == table.id
    assert payload["endingNarrative"] == decision.narrative
    assert payload["audits"] == []
    assert len(payload["snapshots"]) == 2
    assert {item["kind"] for item in payload["resources"]} == {
        "public",
        "private",
        "reveal-on-settlement",
    }
    assert {
        item["seatId"]
        for item in payload["resources"]
        if item["kind"] == "private"
    } == {
        seat.id for seat in app.state.play_table_seat_store.seats_for(table.id)
    }

    revealed_other = _record_resource(
        setup["player_client"],
        table.id,
        other_private["resourceId"],
    )
    assert revealed_other.status_code == 200
    multibyte_offset = revealed_other.json()["text"].index("私")
    multibyte_page = setup["player_client"].get(
        f"/platform/api/tables/{table.id}/record/members/{other_private['resourceId']}",
        params={"offset": multibyte_offset, "limit": 1},
    )
    assert multibyte_page.status_code == 200
    assert multibyte_page.json()["text"] == "私"
    assert multibyte_page.json()["nextOffset"] == multibyte_offset + 1
    reveal_ref = next(
        item for item in payload["resources"] if item["kind"] == "reveal-on-settlement"
    )
    reveal_body = _record_resource(
        setup["player_client"],
        table.id,
        reveal_ref["resourceId"],
    )
    assert reveal_body.status_code == 200
    assert "REVEAL_ENTRY_CANARY" in reveal_body.text

    serialized = json.dumps(
        [payload, revealed_other.json(), reveal_body.json()],
        ensure_ascii=False,
    )
    assert "SAFETY_SOURCE_CANARY" not in serialized
    assert setup["outsider_client"].get(
        f"/platform/api/tables/{table.id}/record/members/{reveal_ref['resourceId']}"
    ).status_code == 404


def test_series_personal_author_and_npc_record_views_preserve_ownership_and_audit_scope(
    tmp_path,
):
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
    assert setup["host_client"].post(
        f"/platform/api/tables/{table.id}/start"
    ).status_code == 200
    _settle(setup)

    hidden_canon = app.state.library_service.create_canon_node(
        setup["author"].id,
        setup["series"].id,
        parent_id=setup["alternate"].id,
        title="Author-only branch",
        anchored_stack=[],
        accumulated_overlays=[],
        openable=False,
        now=NOW + timedelta(minutes=2),
    )
    proposal = app.state.evolution_proposal_store.create(
        table_id=table.id,
        series_id=setup["series"].id,
        channel="world",
        payload={"title": "Adopted road"},
        created_at=NOW + timedelta(minutes=3),
    )
    adopted = app.state.library_service.create_canon_node(
        setup["author"].id,
        setup["series"].id,
        parent_id=setup["alternate"].id,
        title="Adopted road",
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

    player_seat = app.state.play_table_seat_store.get_by_player(
        table.id,
        setup["player"].id,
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
        experience=[{"summary": "DIED_NARRATIVE_CANARY"}],
        now=NOW + timedelta(minutes=6),
    )
    hidden_definition = app.state.library_service.create_achievement(
        setup["author"].id,
        scope_type="series",
        scope_id=setup["series"].id,
        name="HIDDEN_AWARD_CANARY",
        condition_text="Only awarded players may read this.",
        hidden=True,
        now=NOW,
    )
    award = AchievementAwardStore(app.state.engine).create(
        definition_id=hidden_definition.id,
        player_account_id=setup["player"].id,
        table_id=table.id,
        seat_id=player_seat.id,
        source="host",
        awarded_by_account_id=setup["host"].id,
        awarded_at=NOW + timedelta(minutes=7),
    )
    assert award.revoked_at is None

    other_series = app.state.library_service.create_series(
        setup["author"].id,
        name="Other continuity",
        now=NOW,
    )
    app.state.card_service.create_card(
        setup["player"].id,
        series_id=other_series.id,
        name="Player Phase Four Outside Series",
        sheet={"background": "CROSS_SERIES_CANARY"},
        rule_version_ref=setup["rule_v1"].id,
        now=NOW,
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

    public_home = setup["outsider_client"].get(
        f"/platform/api/series/{setup['series'].id}/home"
    )
    assert public_home.status_code == 200
    home = public_home.json()
    assert hidden_canon.id not in {item["id"] for item in home["encyclopedia"]}
    adopted_item = next(item for item in home["timeline"] if item["id"] == adopted.id)
    assert adopted_item["adoptedProposal"]["id"] == proposal.id
    assert adopted_item["adoptedProposal"]["adoptedResourceId"] == adopted.id
    memorial = next(item for item in home["hallOfFame"] if item["nodeId"] == died.id)
    assert memorial["kind"] == "died"
    assert "DIED_NARRATIVE_CANARY" in json.dumps(memorial)
    assert home["tables"] == []
    outsider_hidden = next(
        item
        for item in memorial["achievements"]
        if item["definitionId"] == hidden_definition.id
    )
    assert outsider_hidden["name"] == "HIDDEN_AWARD_CANARY"
    assert outsider_hidden["condition"] is None

    author_home = setup["author_client"].get(
        f"/platform/api/series/{setup['series'].id}/home"
    ).json()
    assert hidden_canon.id in {item["id"] for item in author_home["encyclopedia"]}
    author_memorial = next(
        item for item in author_home["hallOfFame"] if item["nodeId"] == died.id
    )
    assert next(
        item
        for item in author_memorial["achievements"]
        if item["definitionId"] == hidden_definition.id
    )["condition"] == "Only awarded players may read this."
    player_home = setup["player_client"].get(
        f"/platform/api/series/{setup['series'].id}/home"
    ).json()
    assert {item["id"] for item in player_home["tables"]} == {table.id}
    player_memorial = next(
        item for item in player_home["hallOfFame"] if item["nodeId"] == died.id
    )
    assert next(
        item
        for item in player_memorial["achievements"]
        if item["definitionId"] == hidden_definition.id
    )["condition"] == "Only awarded players may read this."

    personal = setup["player_client"].get("/platform/api/me/record")
    assert personal.status_code == 200
    personal_payload = personal.json()
    card_payload = next(
        item for item in personal_payload["cards"] if item["id"] == player_card.id
    )
    assert {node["kind"] for node in card_payload["nodes"]} >= {"created", "settled", "died"}
    settled_node = next(node for node in card_payload["nodes"] if node["kind"] == "settled")
    settlement = app.state.play_table_settlement_store.get_for_table(table.id)
    assert settled_node["experience"][0] == settlement.seat_summaries[player_seat.id]
    assert card_payload["experienceChapters"]
    assert card_payload["experienceChapters"][0]["tableId"] == table.id
    assert {item["id"] for item in personal_payload["tables"]} >= {table.id, active.id}
    assert "HIDDEN_AWARD_CANARY" in {
        item["name"] for item in personal_payload["achievements"]
    }
    assert personal_payload["changePasswordHref"] == "/platform"

    author_tables = setup["author_client"].get(
        f"/platform/api/author/scenarios/{setup['scenario'].id}/tables"
    )
    assert author_tables.status_code == 200
    tables = {item["id"]: item for item in author_tables.json()["tables"]}
    assert tables[active.id]["record"] is None
    assert "resources" not in tables[active.id]
    assert tables[table.id]["record"]["audits"]
    assert setup["player_client"].get(
        f"/platform/api/author/scenarios/{setup['scenario'].id}/tables"
    ).status_code == 404
    assert setup["host_client"].get(
        f"/platform/api/tables/{table.id}/record"
    ).json()["audits"] == []

    npc = setup["author_client"].get(
        f"/platform/api/author/series/{setup['series'].id}/cards",
        params={"query": "Player Phase Four"},
    )
    assert npc.status_code == 200
    npc_payload = npc.json()
    assert {item["cardId"] for item in npc_payload["cards"]} == {player_card.id}
    assert npc_payload["cards"][0]["ownerAccountId"] == setup["player"].id
    assert {node["kind"] for node in npc_payload["cards"][0]["chapters"]} >= {
        "settled",
        "died",
    }
    serialized = json.dumps(npc_payload, ensure_ascii=False)
    assert "CROSS_SERIES_CANARY" not in serialized
    assert setup["outsider_client"].get(
        f"/platform/api/author/series/{setup['series'].id}/cards",
        params={"query": "Player"},
    ).status_code == 404

    assert isinstance(app.state.play_table_store.get(active.id), PlayTableRecord)
