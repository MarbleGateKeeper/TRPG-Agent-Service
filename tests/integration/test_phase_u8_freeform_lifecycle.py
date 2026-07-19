from __future__ import annotations

import asyncio
import hashlib
import json
from contextlib import ExitStack, closing
from dataclasses import dataclass
from io import BytesIO
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.support.phase_u8_run_parity import (
    BRIEF,
    CASTING_SECRET,
    GROUP_ID,
    HOST_QQ,
    OUTSIDER_QQ,
    PLAYER_QQ,
    DeterministicLifecycleProvider,
    FixedClock,
    SealedFreeformWorld,
    create_u8_app,
    group_event,
    install_provider,
    login,
    provision,
    seal_freeform_world,
)
from trpg_service.adapters.napcat.onebot_events import NormalizedNapCatEvent
from trpg_service.artifact_packages import ArtifactPackageReader, AudienceContext
from trpg_service.domain.card_growth import normalize_card_growth_proposals
from trpg_service.library.evolution import EvolutionService
from trpg_service.records.service import _resource_id as record_resource_id
from trpg_service.runners import run_turn as run_turn_module
from trpg_service.runners.numeric_fallback import SeedMaterial, resolve_numeric
from trpg_service.runners.run_context import load_run_state
from trpg_service.storage.achievement_awards import AchievementAwardStore
from trpg_service.storage.artifact_paths import DatabaseArtifactPathResolver
from trpg_service.storage.db import session_scope
from trpg_service.storage.evolution_proposals import EvolutionProposalStore
from trpg_service.storage.library import AchievementDefinitionStore
from trpg_service.storage.models import (
    CanonNodeRecord,
    CardNodeRecord,
    CardSnapshotRecord,
    CharacterCardRecord,
    ContentPackageRecord,
    ContentPackageVersionRecord,
    NapCatBindingRecord,
    SeatBindingRecord,
)
from trpg_service.storage.table_run_repository import get_run
from trpg_service.tables.achievements import SYSTEM_FIRST_TABLE_ID

GROUP_RUNTIME_CANARY = "FREEFORM_GROUP_RUNTIME_CANARY"
GM_RUNTIME_CANARY = "FREEFORM_GM_RUNTIME_CANARY"
MAIN_GROUP_SECRET = "FREEFORM_MAIN_GROUP_SECRET_CANARY"
SEAT_SECRET = "FREEFORM_SEAT_SECRET_CANARY"
AUDIT_SECRET = "FREEFORM_AUDIT_SECRET_CANARY"
REVEAL_CANARY = "FREEFORM_REVEAL_CANARY"
PRIVATE_INPUT_CANARY = "FREEFORM_PRIVATE_INPUT_CANARY"


@dataclass(frozen=True)
class LifecycleContext:
    clock: FixedClock
    app: object
    world: SealedFreeformWorld
    provider: DeterministicLifecycleProvider
    client: TestClient
    host: object
    player: object
    outsider: object
    host_client: TestClient
    player_client: TestClient
    outsider_client: TestClient
    author_client: TestClient


@dataclass(frozen=True)
class OpenPrepareResult:
    context: LifecycleContext
    qq_table: object
    table_id: str
    seats_by_account: dict[str, object]
    seats: tuple[object, ...]
    cards: dict[str, dict]
    raw_safety: dict[str, str]
    known_reveal_resource_id: str
    snapshots_before: dict[str, bytes]
    snapshot_hashes_before: dict[str, str]
    link: object
    initial_artifact_id: str


@dataclass(frozen=True)
class RunArtifactResult:
    opened: OpenPrepareResult
    seat_keys: tuple[str, ...]
    hidden_canon: object


@dataclass(frozen=True)
class SettlementResult:
    ran: RunArtifactResult
    visible_definition: object
    hidden_definition: object
    completion: dict
    host_node: CardNodeRecord
    player_node: CardNodeRecord
    audits: tuple[object, ...]
    awards: tuple[object, ...]
    full_proposals: tuple[object, ...]
    world_proposal: object


@dataclass(frozen=True)
class TerminalResult:
    settled: SettlementResult
    terminal_record: dict
    personal: dict
    home: dict
    author_tables: dict
    author_cards: dict


def _current_artifact_id(app, run_id: str) -> str:
    with session_scope(app.state.engine) as session:
        run = get_run(session, run_id)
        assert run is not None
        return run.current_run_artifact_id


def _current_run_state(app, run_id: str) -> dict:
    artifact_id = _current_artifact_id(app, run_id)
    resolved = DatabaseArtifactPathResolver(
        app.state.engine,
        app.state.settings.trpg_artifact_root,
    ).resolve(artifact_id)
    assert resolved is not None
    return load_run_state(resolved.path)


def _current_run_reader(app, run_id: str) -> ArtifactPackageReader:
    artifact_id = _current_artifact_id(app, run_id)
    resolved = DatabaseArtifactPathResolver(
        app.state.engine,
        app.state.settings.trpg_artifact_root,
    ).resolve(artifact_id)
    assert resolved is not None
    return ArtifactPackageReader(resolved.path)


def _canonical_bytes(value) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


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


def _expect_json(response, *, status: int = 200):
    assert response.status_code == status, response.text
    return response.json()


def _normalized_table_surface(payload: dict) -> dict:
    table = payload.get("table", payload)
    table_id = table["id"]
    seat_rows = []
    if isinstance(payload.get("seat"), dict):
        seat_rows.append(payload["seat"])
    seat_rows.extend(payload.get("seats", []))
    seat_ids = {
        seat["id"]: f"<seat:{index}>"
        for index, seat in enumerate(
            sorted(
                seat_rows,
                key=lambda seat: (
                    seat.get("playerAccountId", ""),
                    seat.get("qqUserId", ""),
                ),
            )
        )
    }
    replacements = {table_id: "<table>", **seat_ids}

    def normalize(value):
        if isinstance(value, dict):
            return {key: normalize(item) for key, item in value.items()}
        if isinstance(value, list):
            return [normalize(item) for item in value]
        if isinstance(value, str):
            return replacements.get(value, value)
        return value

    return normalize(payload)


def _read_resource(client, table_id: str, resource_id: str) -> dict:
    response = client.get(
        f"/platform/api/tables/{table_id}/record/members/{resource_id}",
        params={"offset": 0, "limit": 20_000},
    )
    payload = _expect_json(response)
    assert set(payload) == {
        "resourceId",
        "kind",
        "seatId",
        "payloadKind",
        "encoding",
        "text",
        "offset",
        "nextOffset",
        "done",
    }
    return payload


def _settle_profile_table(
    *,
    app,
    world,
    provider,
    host,
    player,
    host_client,
    player_client,
    profile: str,
    clock: FixedClock,
) -> str:
    app.state.library_service.set_scenario_evolution_profile(
        world.author.id,
        world.scenario.id,
        profile,
        now=clock.advance(minutes=1),
    )
    opened = host_client.post(
        "/platform/api/tables/open",
        json={"groupId": GROUP_ID, "shareCode": world.scenario.share_code},
    )
    assert opened.status_code == 200, opened.text
    table_id = opened.json()["id"]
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
        seat.player_account_id: seat for seat in app.state.play_table_seat_store.seats_for(table_id)
    }
    seats = [seats_by_account[host.id], seats_by_account[player.id]]
    provider.configure_table(table_id, [seat.id for seat in seats])
    for account_client, name in (
        (host_client, f"{profile.title()} Guide"),
        (player_client, f"{profile.title()} Wanderer"),
    ):
        created = account_client.post(
            f"/platform/api/tables/{table_id}/cards",
            json={
                "name": name,
                "sheet": {"name": name, "resolve": 4},
                "ruleVersionRef": None,
            },
        )
        assert created.status_code == 201, created.text
        assert (
            account_client.post(
                f"/platform/api/tables/{table_id}/ready",
                json={"ready": True},
            ).status_code
            == 200
        )
    assert host_client.post(f"/platform/api/tables/{table_id}/start").status_code == 200
    proposal = host_client.post(f"/platform/api/tables/{table_id}/settlement")
    assert proposal.status_code == 200, proposal.text
    assert proposal.json()["settlement"] is None
    confirmed = host_client.post(
        f"/platform/api/tables/{table_id}/settlement/confirm",
        json={"selection": 1},
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["kind"] == "settled"
    assert app.state.play_table_store.get(table_id).status == "settled"
    return table_id


def _seed_died_archive_node(
    app,
    *,
    card_id: str,
    table_id: str,
    clock: FixedClock,
) -> CardNodeRecord:
    card = app.state.character_card_store.get(card_id)
    root = next(
        node for node in app.state.card_node_store.tree_for_card(card.id) if node.parent_id is None
    )
    return app.state.card_node_store.create_child(
        card_id=card.id,
        parent_id=root.id,
        sheet=card.sheet,
        rule_version_ref=card.rule_version_ref,
        kind="died",
        source_table_id=table_id,
        experience=[{"summary": "DIED_ARCHIVE_CANARY"}],
        now=clock.advance(minutes=1),
    )


def _phase_open_prepare(
    tmp_path,
    monkeypatch,
    stack: ExitStack,
) -> OpenPrepareResult:
    clock = FixedClock()
    app = create_u8_app(tmp_path, clock)
    client = stack.enter_context(TestClient(app, base_url="https://trpg.example"))
    world = seal_freeform_world(client, monkeypatch, clock)
    provider = DeterministicLifecycleProvider()
    install_provider(app, provider)
    host, host_password = provision(app, HOST_QQ, clock)
    player, player_password = provision(app, PLAYER_QQ, clock)
    outsider, outsider_password = provision(app, OUTSIDER_QQ, clock)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            group_event(
                message_id=1,
                user_id=host.qq_user_id,
                text=f"/开桌 {world.scenario.share_code.lower()}",
            )
        )
        group_action = websocket.receive_json()
        private_action = websocket.receive_json()
    assert group_action["action"] == "send_group_msg"
    assert world.scenario.name in group_action["params"]["message"]
    assert private_action["action"] == "send_private_msg"
    assert private_action["params"]["user_id"] == int(host.qq_user_id)
    assert "/platform/tables/" in private_action["params"]["message"]
    qq_table = app.state.play_table_store.list_by_group(GROUP_ID)[0]
    assert qq_table.scenario_version_id == world.version.id

    host_client = stack.enter_context(closing(login(app, host.qq_user_id, host_password)))
    player_client = stack.enter_context(closing(login(app, player.qq_user_id, player_password)))
    outsider_client = stack.enter_context(
        closing(login(app, outsider.qq_user_id, outsider_password))
    )
    author_client = stack.enter_context(
        closing(login(app, world.author.qq_user_id, world.author_password))
    )
    opened = _expect_json(
        host_client.post(
            "/platform/api/tables/open",
            json={"groupId": GROUP_ID, "shareCode": world.scenario.share_code},
        )
    )
    table_id = opened["id"]
    mine = _expect_json(host_client.get("/platform/api/tables/mine"))
    qq_payload = next(item for item in mine["hostedTables"] if item["id"] == qq_table.id)
    for table_payload in (opened, qq_payload):
        assert table_payload["scenarioVersionId"] == world.version.id
        assert table_payload["status"] == "preparing"
        assert table_payload["ruleStack"] == []
        assert table_payload["backgroundStack"] == []
    assert _normalized_table_surface(opened) == _normalized_table_surface(qq_payload)
    for surface in ("preparation", "console"):
        web_surface = _expect_json(host_client.get(f"/platform/api/tables/{table_id}/{surface}"))
        qq_surface = _expect_json(host_client.get(f"/platform/api/tables/{qq_table.id}/{surface}"))
        for surface_payload in (web_surface, qq_surface):
            assert surface_payload["table"]["scenarioVersionId"] == world.version.id
            assert surface_payload["table"]["status"] == "preparing"
            assert surface_payload["table"]["ruleStack"] == []
            assert surface_payload["table"]["backgroundStack"] == []
        assert _normalized_table_surface(web_surface) == _normalized_table_surface(qq_surface)
        if surface == "preparation":
            assert web_surface["publicSeats"] == qq_surface["publicSeats"]
            assert web_surface["publicSeats"] == [
                {
                    "displayName": host.qq_user_id,
                    "inviteStatus": "accepted",
                    "ready": False,
                }
            ]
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
        seat.player_account_id: seat for seat in app.state.play_table_seat_store.seats_for(table_id)
    }
    seats = [seats_by_account[host.id], seats_by_account[player.id]]
    provider.configure_table(
        table_id,
        [seat.id for seat in seats],
        fitness=[
            {"fit": False, "issues": ["The first draft ignores the open road."]},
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
            ("seat-secret", SEAT_SECRET, [f"seat:{seats[1].id}"]),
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
        for item in app.state.content_entry_service.entries.entries_for_version(world.version.id)
        if item.binding.document == "truth" and item.binding.document_key == "ending"
    )
    known_reveal_resource_id = record_resource_id(
        "entry",
        reveal_binding.entry.id,
        reveal_binding.binding.version_ref,
        reveal_binding.binding.document,
        reveal_binding.binding.document_key,
    )
    lobby = _expect_json(player_client.get(f"/platform/api/tables/{table_id}/lobby"))
    qq_lobby = _expect_json(host_client.get(f"/platform/api/tables/{qq_table.id}/lobby"))
    assert lobby["contentMode"] == qq_lobby["contentMode"] == "freeform"
    assert lobby["contentEntries"] == qq_lobby["contentEntries"]
    assert lobby.get("castingOptions", []) == qq_lobby.get("castingOptions", [])
    lobby_entries = {
        (entry["document"], entry["documentKey"]): entry["payload"]
        for entry in lobby["contentEntries"]
    }
    assert lobby_entries[("lobby", "briefSpoilerFree")] == BRIEF
    assert lobby_entries.get(("lobby", "castingOptions"), []) == []
    assert lobby.get("castingOptions", []) == []
    lobby_serialized = json.dumps(lobby, ensure_ascii=False)
    for canary in (
        MAIN_GROUP_SECRET,
        GM_RUNTIME_CANARY,
        SEAT_SECRET,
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
            json={
                "name": name,
                "sheet": sheet,
                "ruleVersionRef": None,
            },
        )
        assert created.status_code == 201, created.text
        cards[account.id] = created.json()["card"]

    blocked = player_client.post(
        f"/platform/api/tables/{table_id}/ready",
        json={"ready": True},
    )
    assert blocked.status_code == 400
    assert blocked.json()["detail"]["reason"] == "card_unfit"
    assert blocked.json()["detail"]["issues"] == ["The first draft ignores the open road."]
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
        if request.purpose == "card-assist" and request.metadata.get("tableId") == table_id
    ]
    assert len(fitness_requests) == 3
    for request in fitness_requests:
        serialized = json.dumps(request.messages, ensure_ascii=False)
        assert BRIEF in serialized
        for canary in (
            MAIN_GROUP_SECRET,
            GM_RUNTIME_CANARY,
            SEAT_SECRET,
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
        item["cardId"]: _canonical_bytes(item["sheet"]) for item in started.json()["snapshots"]
    }
    snapshot_hashes_before = {
        card_id: hashlib.sha256(value).hexdigest() for card_id, value in snapshots_before.items()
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
    initial_state = _current_run_state(app, link.run_id)
    assert initial_state["meta"]["campaignId"] == table_id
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


def _phase_run_empty_stack_artifact(
    opened: OpenPrepareResult,
    monkeypatch,
) -> RunArtifactResult:
    context = opened.context
    app = context.app
    world = context.world
    provider = context.provider
    clock = context.clock
    host = context.host
    player = context.player
    host_client = context.host_client
    player_client = context.player_client
    outsider_client = context.outsider_client
    author_client = context.author_client
    qq_table = opened.qq_table
    table_id = opened.table_id
    seats_by_account = opened.seats_by_account
    seats = opened.seats
    cards = opened.cards
    raw_safety = opened.raw_safety
    known_reveal_resource_id = opened.known_reveal_resource_id
    snapshots_before = opened.snapshots_before
    snapshot_hashes_before = opened.snapshot_hashes_before
    link = opened.link
    initial_artifact_id = opened.initial_artifact_id

    seat_keys = [
        app.state.floor_runtime.seat_binding_store.seat_key_for_run_user(
            link.table_id,
            link.run_id,
            account.qq_user_id,
        )
        for account in (host, player)
    ]
    assert all(seat_keys)
    provider.configure_run(link.run_id, table_id, seat_keys)
    routing_calls = []
    production_rule_routing = run_turn_module.rule_routing_decision

    def capture_rule_routing(*, patch, rule_abis, tool_results):
        decision = production_rule_routing(
            patch=patch,
            rule_abis=rule_abis,
            tool_results=tool_results,
        )
        routing_calls.append(
            {
                "patch": json.loads(json.dumps(patch)),
                "ruleAbis": tuple(rule_abis),
                "toolResults": tuple(dict(result) for result in tool_results),
                "decision": decision,
            }
        )
        return decision

    monkeypatch.setattr(
        run_turn_module,
        "rule_routing_decision",
        capture_rule_routing,
    )
    actions = asyncio.run(
        app.state.floor_runtime.process_run_events(
            [
                NormalizedNapCatEvent(
                    kind="message",
                    scope="private",
                    user_id=player.qq_user_id,
                    group_id=None,
                    message_id="u8-private",
                    text=PRIVATE_INPUT_CANARY,
                    raw={},
                ),
                NormalizedNapCatEvent(
                    kind="message",
                    scope="group",
                    user_id=host.qq_user_id,
                    group_id=GROUP_ID,
                    message_id="u8-go",
                    text="/go",
                    raw={},
                ),
            ]
        )
    )
    public_action = next(
        action for action in actions if action["params"]["message"] == "FREEFORM_PUBLIC_RUN_CANARY"
    )
    private_actions = [
        action
        for action in actions
        if action["params"]["message"].startswith("FREEFORM_PRIVATE_RUN_CANARY_")
    ]
    assert public_action["action"] == "send_group_msg"
    assert public_action["params"]["group_id"] == int(GROUP_ID)
    assert {action["action"] for action in private_actions} == {"send_private_msg"}
    assert {action["params"]["user_id"] for action in private_actions} == {
        int(host.qq_user_id),
        int(player.qq_user_id),
    }

    run_requests = [
        request
        for request in provider.requests
        if request.purpose == "run" and request.metadata.get("runId") == link.run_id
    ]
    assert len(run_requests) == 2
    first_turn = json.loads(run_requests[0].messages[1]["content"])
    runtime_context = first_turn["runtimeContext"]
    public_context = json.dumps(
        runtime_context["inlineMembers"]["playTable.public"],
        ensure_ascii=False,
    )
    gm_context = json.dumps(
        runtime_context["inlineMembers"]["playTable.gm"],
        ensure_ascii=False,
    )
    serialized_context = json.dumps(runtime_context, ensure_ascii=False)
    assert GROUP_RUNTIME_CANARY in public_context
    assert GM_RUNTIME_CANARY not in public_context
    assert GM_RUNTIME_CANARY in gm_context
    assert PRIVATE_INPUT_CANARY in json.dumps(first_turn, ensure_ascii=False)
    assert f'"seat":"{seat_keys[1]}"' in json.dumps(
        first_turn,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    for account in (host, player):
        assert account.id not in serialized_context
        assert account.qq_user_id not in serialized_context
    for seat in seats:
        assert seat.id not in serialized_context
    for source in raw_safety.values():
        assert source not in serialized_context
    assert runtime_context["tableState"]["safety"] == {
        "items": [
            "Fade: mirrors",
            "No storms",
            "Veil: falling",
        ]
    }
    safety_context = json.dumps(
        runtime_context["tableState"]["safety"],
        ensure_ascii=False,
    )
    assert "safety_notes" not in safety_context
    assert all(account.id not in safety_context for account in (host, player))
    assert all(account.qq_user_id not in safety_context for account in (host, player))
    assert all(seat.id not in safety_context for seat in seats)
    assert {member["sheet"]["name"] for member in runtime_context["tableState"]["party"]} == {
        "Open Road Guide",
        "Open Road Wanderer",
    }
    assert {
        member["name"]: _canonical_bytes(member["sheet"])
        for member in runtime_context["tableState"]["party"]
    } == {
        cards[host.id]["name"]: snapshots_before[cards[host.id]["id"]],
        cards[player.id]["name"]: snapshots_before[cards[player.id]["id"]],
    }

    second_turn = json.loads(run_requests[1].messages[1]["content"])
    [numeric_result] = second_turn["runtimeContext"]["toolResults"]
    expected_numeric = resolve_numeric(
        "2d6+1",
        SeedMaterial(
            run_id=link.run_id,
            turn_seq=1,
            edit_path="party[0].sheet.resolve",
            nonce_index=0,
        ),
    )
    repeated_numeric = resolve_numeric(
        "2d6+1",
        SeedMaterial(
            run_id=link.run_id,
            turn_seq=1,
            edit_path="party[0].sheet.resolve",
            nonce_index=0,
        ),
    )
    expected_numeric_result = {
        "requestId": "numeric-u8-1",
        "tool": "resolve_numeric",
        "status": expected_numeric.status,
        "editPath": expected_numeric.edit_path,
        "expression": expected_numeric.expression,
        "result": expected_numeric.result,
        "rolls": list(expected_numeric.rolls),
    }
    assert numeric_result == expected_numeric_result
    assert expected_numeric.to_trace() == repeated_numeric.to_trace()
    assert runtime_context["ruleContext"]["pinnedStack"] == {
        "scenarioVersionId": world.version.id,
        "ruleVersionIds": [],
        "backgroundVersionIds": [],
    }
    assert len(routing_calls) == 1
    [routing_call] = routing_calls
    assert routing_call["patch"] == {
        "edits": [
            {
                "op": "set",
                "path": "party[0].sheet.resolve",
                "value": expected_numeric.result,
            }
        ]
    }
    assert routing_call["ruleAbis"] == ()
    assert routing_call["toolResults"] == (expected_numeric_result,)
    assert routing_call["decision"].required is False
    assert routing_call["decision"].reason is None
    assert routing_call["decision"].controlled_paths == ()
    assert routing_call["decision"].missing_paths == ()

    persisted_artifact_id = _current_artifact_id(app, link.run_id)
    assert persisted_artifact_id != initial_artifact_id
    persisted_state = _current_run_state(app, link.run_id)
    assert persisted_state["party"][0]["sheet"]["resolve"] == expected_numeric.result
    assert "FREEFORM_PUBLIC_RUN_CANARY" in json.dumps(
        persisted_state["sessionLog"],
        ensure_ascii=False,
    )
    assert "MODEL_FORGED_NUMERIC_TRACE" not in json.dumps(
        persisted_state,
        ensure_ascii=False,
    )
    run_reader = _current_run_reader(app, link.run_id)
    gm_audience = AudienceContext(roles=frozenset({"gm"}))
    numeric_trace = run_reader.read_member(
        "audit.numeric-fallback",
        gm_audience,
    ).json
    assert numeric_trace == [expected_numeric.to_trace()]
    patch_trace = run_reader.read_member("audit.patch-trace", gm_audience).json
    assert patch_trace == [
        {
            "status": "accepted",
            "acceptedEditCount": 1,
            "reasons": [],
            "acceptedEdits": [
                {
                    "op": "set",
                    "path": "party[0].sheet.resolve",
                }
            ],
            "safeVisibleOutputAllowed": True,
        }
    ]
    assert run_reader.read_member("audit.rule-trace", gm_audience).json == []
    persisted_run_package = json.dumps(
        {
            "state": persisted_state,
            "numericTrace": numeric_trace,
            "patchTrace": patch_trace,
            "publicLog": run_reader.read_member(
                "session-log.public",
                AudienceContext(
                    group_id=GROUP_ID,
                    roles=frozenset({"group"}),
                ),
            ).json,
            "privateLogs": [
                run_reader.read_member(
                    f"run.private-seat-{seat_key}.log",
                    AudienceContext(
                        seat_id=seat_key,
                        roles=frozenset({"seat"}),
                    ),
                ).json
                for seat_key in seat_keys
            ],
        },
        ensure_ascii=False,
    )
    assert "MODEL_FORGED_NUMERIC_TRACE" not in persisted_run_package

    active_record = player_client.get(f"/platform/api/tables/{table_id}/record")
    assert active_record.status_code == 200
    assert active_record.json()["settlement"] is None
    assert not any(
        item["kind"] == "reveal-on-settlement" for item in active_record.json()["resources"]
    )
    assert {
        item["seatId"] for item in active_record.json()["resources"] if item["kind"] == "private"
    } == {seats_by_account[player.id].id}
    assert outsider_client.get(f"/platform/api/tables/{table_id}/record").status_code == 404
    host_resources = _expect_json(host_client.get(f"/platform/api/tables/{table_id}/record"))[
        "resources"
    ]
    host_private = next(
        item
        for item in host_resources
        if item["kind"] == "private" and item["seatId"] == seats_by_account[host.id].id
    )
    assert (
        player_client.get(
            f"/platform/api/tables/{table_id}/record/members/{host_private['resourceId']}"
        ).status_code
        == 404
    )
    assert (
        player_client.get(
            f"/platform/api/tables/{table_id}/record/members/{known_reveal_resource_id}"
        ).status_code
        == 404
    )

    hidden_canon = app.state.library_service.create_canon_node(
        world.author.id,
        world.series.id,
        parent_id=app.state.library_service.series.get(world.series.id).mainline_node_id,
        title="The Road Beneath the Road",
        summary="HIDDEN_CANON_CANARY",
        anchored_stack=[],
        accumulated_overlays=[],
        openable=False,
        now=clock.advance(minutes=1),
    )
    active_player_home = _expect_json(
        player_client.get(f"/platform/api/series/{world.series.id}/home")
    )
    active_host_home = _expect_json(host_client.get(f"/platform/api/series/{world.series.id}/home"))
    active_author_home = _expect_json(
        author_client.get(f"/platform/api/series/{world.series.id}/home")
    )
    active_outsider_home = _expect_json(
        outsider_client.get(f"/platform/api/series/{world.series.id}/home")
    )
    assert {item["id"]: item["status"] for item in active_player_home["tables"]} == {
        table_id: "active"
    }
    assert {item["id"]: item["status"] for item in active_host_home["tables"]} == {
        qq_table.id: "preparing",
        table_id: "active",
    }
    assert {item["id"]: item["status"] for item in active_author_home["tables"]} == {
        qq_table.id: "preparing",
        table_id: "active",
    }
    assert active_outsider_home["tables"] == []
    assert hidden_canon.id in {item["id"] for item in active_author_home["encyclopedia"]}
    for public_home in (
        active_player_home,
        active_host_home,
        active_outsider_home,
    ):
        assert hidden_canon.id not in {item["id"] for item in public_home["encyclopedia"]}
        assert hidden_canon.id not in {item["id"] for item in public_home["timeline"]}

    with session_scope(app.state.engine) as session:
        snapshot_hashes_after = {
            row.card_id: hashlib.sha256(_canonical_bytes(row.sheet)).hexdigest()
            for row in session.scalars(
                select(CardSnapshotRecord).where(CardSnapshotRecord.table_id == table_id)
            )
        }
    assert snapshot_hashes_after == snapshot_hashes_before

    return RunArtifactResult(
        opened=opened,
        seat_keys=tuple(seat_keys),
        hidden_canon=hidden_canon,
    )


def _phase_settle_growth_awards(
    ran: RunArtifactResult,
) -> SettlementResult:
    opened = ran.opened
    context = opened.context
    app = context.app
    world = context.world
    provider = context.provider
    clock = context.clock
    host = context.host
    player = context.player
    host_client = context.host_client
    player_client = context.player_client
    table_id = opened.table_id
    seats_by_account = opened.seats_by_account
    seats = opened.seats
    cards = opened.cards
    raw_safety = opened.raw_safety
    snapshots_before = opened.snapshots_before
    snapshot_hashes_before = opened.snapshot_hashes_before

    definitions = AchievementDefinitionStore(app.state.engine)
    visible_definition = definitions.create(
        scope_type="series",
        scope_id=world.series.id,
        name="Road Namer",
        condition_text="Name a shared road during play.",
        hidden=False,
        now=clock.advance(minutes=1),
    )
    hidden_definition = definitions.create(
        scope_type="scenario",
        scope_id=world.scenario.id,
        name="The Unwritten Mile",
        condition_text="HIDDEN_CONDITION_CANARY",
        hidden=True,
        now=clock.advance(minutes=1),
    )
    active_console = _expect_json(host_client.get(f"/platform/api/tables/{table_id}/console"))
    assert [definition["id"] for definition in active_console["achievementDefinitions"]] == [
        visible_definition.id
    ]
    assert "HIDDEN_CONDITION_CANARY" not in json.dumps(
        active_console,
        ensure_ascii=False,
    )
    provider.awards_by_table[table_id] = (
        (visible_definition.id, seats_by_account[host.id].id),
        (hidden_definition.id, seats_by_account[player.id].id),
    )
    provider.growth_tables.add(table_id)

    requested = host_client.post(f"/platform/api/tables/{table_id}/settlement")
    assert requested.status_code == 200, requested.text
    proposal = requested.json()
    assert proposal["settlement"] is None
    assert proposal["decisionId"] is not None
    assert [option["kind"] for option in proposal["options"]] == [
        "settled",
        "aborted",
    ]
    assert 2 <= len(proposal["options"]) <= 4
    assert set(proposal["cardGrowthProposals"]) == {
        seats_by_account[host.id].id,
        seats_by_account[player.id].id,
    }
    expected_growth_preview = {
        seats_by_account[host.id].id: {
            "chapter": "The guide learns the road's true name.",
            "sheetDelta": {
                "set": {"resolve": 7, "roadName": "Silver Mile"},
                "remove": ["temporary"],
            },
        },
        seats_by_account[player.id].id: {
            "chapter": ("The wanderer keeps a dangerous lesson as experience only."),
            "sheetDelta": {
                "set": {"resolve": 8},
                "remove": [],
            },
        },
    }
    assert proposal["cardGrowthProposals"] == expected_growth_preview
    replayed_request = host_client.post(f"/platform/api/tables/{table_id}/settlement")
    assert replayed_request.status_code == 200
    assert replayed_request.json()["decisionId"] == proposal["decisionId"]
    assert (
        sum(
            request.metadata.get("operation") == "ending-evaluation"
            and request.metadata.get("tableId") == table_id
            for request in provider.requests
        )
        == 1
    )
    pending = app.state.play_table_settlement_decision_store.get(proposal["decisionId"])
    stored_growth = pending.options[0]["_cardGrowthProposals"]
    assert stored_growth == {
        seats_by_account[host.id].id: {
            **expected_growth_preview[seats_by_account[host.id].id],
            "_invalid": False,
        },
        seats_by_account[player.id].id: {
            **expected_growth_preview[seats_by_account[player.id].id],
            "_invalid": True,
        },
    }
    renormalized = normalize_card_growth_proposals(
        stored_growth,
        {seat.id for seat in seats},
    )
    assert renormalized[seats_by_account[player.id].id]["_invalid"] is True
    assert (
        player_client.post(
            f"/platform/api/tables/{table_id}/settlement/confirm",
            json={"selection": 1},
        ).status_code
        == 404
    )
    assert _terminal_nodes(app, table_id) == []

    confirmed = host_client.post(
        f"/platform/api/tables/{table_id}/settlement/confirm",
        json={"selection": 1},
    )
    assert confirmed.status_code == 200, confirmed.text
    completion = confirmed.json()
    assert completion["decisionId"] == proposal["decisionId"]
    assert completion["kind"] == "settled"
    assert completion["narrative"] == "FREEFORM_ENDING_NARRATIVE_CANARY"
    assert completion["cardGrowthProposals"] == expected_growth_preview
    assert app.state.play_table_store.get(table_id).status == "settled"

    terminal_nodes = _terminal_nodes(app, table_id)
    assert len(terminal_nodes) == 2
    assert {node.kind for node in terminal_nodes} == {"settled"}
    node_by_card = {node.card_id: node for node in terminal_nodes}
    host_node = node_by_card[cards[host.id]["id"]]
    player_node = node_by_card[cards[player.id]["id"]]
    assert host_node.sheet == {
        "name": "Open Road Guide",
        "resolve": 7,
        "roadName": "Silver Mile",
    }
    assert player_node.sheet == {
        "name": "Open Road Wanderer",
        "resolve": 5,
    }
    assert all(node.sheet["resolve"] != 99 for node in terminal_nodes)
    assert "UNCONFIRMED_SUMMARY_GROWTH_CANARY" not in json.dumps(
        [node.sheet for node in terminal_nodes],
        ensure_ascii=False,
    )

    with session_scope(app.state.engine) as session:
        snapshot_hashes_after_settlement = {
            row.card_id: hashlib.sha256(_canonical_bytes(row.sheet)).hexdigest()
            for row in session.scalars(
                select(CardSnapshotRecord).where(CardSnapshotRecord.table_id == table_id)
            )
        }
        persisted_cards = {
            card.id: {
                "chapters": list(card.experience_chapters),
                "sheet": dict(card.sheet),
            }
            for card in session.scalars(
                select(CharacterCardRecord).where(CharacterCardRecord.id.in_(snapshots_before))
            )
        }
    assert snapshot_hashes_after_settlement == snapshot_hashes_before
    for card_id, card in persisted_cards.items():
        assert len(card["chapters"]) == 1
        [chapter] = card["chapters"]
        assert chapter["tableId"] == table_id
        assert chapter["nodeId"] == node_by_card[card_id].id
    assert persisted_cards[cards[host.id]["id"]]["chapters"][0]["summary"] == (
        "The guide learns the road's true name."
    )
    assert persisted_cards[cards[player.id]["id"]]["chapters"][0]["summary"] == (
        "The wanderer keeps a dangerous lesson as experience only."
    )

    audits = app.state.play_table_audit_store.list_for_table(table_id)
    growth_audits = [audit for audit in audits if audit.kind == "card_growth_proposal_failed"]
    assert len(growth_audits) == 1
    assert growth_audits[0].seat_id == seats_by_account[player.id].id
    audit_serialized = json.dumps([audit.payload for audit in audits], ensure_ascii=False)
    assert all(source not in audit_serialized for source in raw_safety.values())
    assert "HIDDEN_CONDITION_CANARY" not in audit_serialized

    awards = AchievementAwardStore(app.state.engine).list_for_table(table_id)
    assert {award.definition_id for award in awards} == {
        visible_definition.id,
        hidden_definition.id,
        SYSTEM_FIRST_TABLE_ID,
    }
    assert sum(award.definition_id == SYSTEM_FIRST_TABLE_ID for award in awards) == 2
    full_proposals = [
        item
        for item in EvolutionProposalStore(app.state.engine).list_for_series(world.series.id)
        if item.table_id == table_id
    ]
    assert {item.channel for item in full_proposals} == {"overlay", "world"}
    world_proposal = next(item for item in full_proposals if item.channel == "world")
    assert world_proposal.payload["anchoredStack"] == []
    assert world_proposal.payload["accumulatedOverlays"] == []
    assert "MODEL_FORGED" not in json.dumps(world_proposal.payload)

    provider_request_count = len(provider.requests)
    replayed_settlement = host_client.post(f"/platform/api/tables/{table_id}/settlement")
    assert replayed_settlement.status_code == 200
    assert replayed_settlement.json()["decisionId"] == proposal["decisionId"]
    assert len(provider.requests) == provider_request_count
    assert len(_terminal_nodes(app, table_id)) == 2
    assert len(AchievementAwardStore(app.state.engine).list_for_table(table_id)) == len(awards)
    with session_scope(app.state.engine) as session:
        assert all(
            len(card.experience_chapters) == 1
            for card in session.scalars(
                select(CharacterCardRecord).where(CharacterCardRecord.id.in_(snapshots_before))
            )
        )

    return SettlementResult(
        ran=ran,
        visible_definition=visible_definition,
        hidden_definition=hidden_definition,
        completion=completion,
        host_node=host_node,
        player_node=player_node,
        audits=tuple(audits),
        awards=tuple(awards),
        full_proposals=tuple(full_proposals),
        world_proposal=world_proposal,
    )


def _phase_terminal_surfaces_archive_adoption(
    settled: SettlementResult,
    monkeypatch,
) -> TerminalResult:
    ran = settled.ran
    opened = ran.opened
    context = opened.context
    app = context.app
    world = context.world
    clock = context.clock
    host = context.host
    player = context.player
    host_client = context.host_client
    player_client = context.player_client
    outsider_client = context.outsider_client
    author_client = context.author_client
    qq_table = opened.qq_table
    table_id = opened.table_id
    seats_by_account = opened.seats_by_account
    cards = opened.cards
    raw_safety = opened.raw_safety
    known_reveal_resource_id = opened.known_reveal_resource_id
    hidden_canon = ran.hidden_canon
    visible_definition = settled.visible_definition
    hidden_definition = settled.hidden_definition
    completion = settled.completion
    player_node = settled.player_node
    audits = settled.audits
    full_proposals = settled.full_proposals
    world_proposal = settled.world_proposal

    settled_console = _expect_json(host_client.get(f"/platform/api/tables/{table_id}/console"))
    assert {
        (definition["id"], definition["hidden"])
        for definition in settled_console["achievementDefinitions"]
    } == {
        (visible_definition.id, False),
        (hidden_definition.id, True),
    }
    terminal_record_response = player_client.get(f"/platform/api/tables/{table_id}/record")
    assert terminal_record_response.status_code == 200
    terminal_record = terminal_record_response.json()
    assert set(terminal_record) == {
        "table",
        "settlement",
        "endingNarrative",
        "resources",
        "snapshots",
        "achievements",
        "audits",
        "reopenHref",
    }
    assert terminal_record["table"]["status"] == "settled"
    assert terminal_record["endingNarrative"] == "FREEFORM_ENDING_NARRATIVE_CANARY"
    assert terminal_record["audits"] == []
    public_ref = next(item for item in terminal_record["resources"] if item["kind"] == "public")
    reveal_ref = next(
        item for item in terminal_record["resources"] if item["kind"] == "reveal-on-settlement"
    )
    assert reveal_ref["resourceId"] == known_reveal_resource_id
    player_private_ref = next(
        item
        for item in terminal_record["resources"]
        if item["kind"] == "private" and item["seatId"] == seats_by_account[player.id].id
    )
    host_private_ref = next(
        item
        for item in terminal_record["resources"]
        if item["kind"] == "private" and item["seatId"] == seats_by_account[host.id].id
    )
    assert (
        "FREEFORM_PUBLIC_RUN_CANARY"
        in _read_resource(
            player_client,
            table_id,
            public_ref["resourceId"],
        )["text"]
    )
    assert (
        REVEAL_CANARY
        in _read_resource(
            player_client,
            table_id,
            known_reveal_resource_id,
        )["text"]
    )
    assert (
        "FREEFORM_PRIVATE_RUN_CANARY_1"
        in _read_resource(
            player_client,
            table_id,
            host_private_ref["resourceId"],
        )["text"]
    )
    assert (
        "FREEFORM_PRIVATE_RUN_CANARY_2"
        in _read_resource(
            player_client,
            table_id,
            player_private_ref["resourceId"],
        )["text"]
    )
    for resource in (public_ref, reveal_ref):
        assert (
            outsider_client.get(
                f"/platform/api/tables/{table_id}/record/members/{resource['resourceId']}"
            ).status_code
            == 404
        )
    assert outsider_client.get(f"/platform/api/tables/{table_id}/record").status_code == 404
    assert outsider_client.get(f"/platform/api/tables/{table_id}/settlement").status_code == 404

    personal_response = player_client.get("/platform/api/me/record")
    assert personal_response.status_code == 200
    personal = personal_response.json()
    assert set(personal) == {
        "accountId",
        "cards",
        "tables",
        "achievements",
        "changePasswordHref",
    }
    player_card = next(card for card in personal["cards"] if card["id"] == cards[player.id]["id"])
    settled_node = next(node for node in player_card["nodes"] if node["kind"] == "settled")
    assert (
        settled_node["experience"][0]
        == completion["settlement"]["seatSummaries"][seats_by_account[player.id].id]
    )
    assert SYSTEM_FIRST_TABLE_ID in {item["definitionId"] for item in personal["achievements"]}

    died_node = _seed_died_archive_node(
        app,
        card_id=cards[player.id]["id"],
        table_id=table_id,
        clock=clock,
    )

    home_response = player_client.get(f"/platform/api/series/{world.series.id}/home")
    assert home_response.status_code == 200
    home = home_response.json()
    assert set(home) == {
        "series",
        "encyclopedia",
        "timeline",
        "tables",
        "hallOfFame",
    }
    assert {item["id"]: item["status"] for item in home["tables"]} == {table_id: "settled"}
    terminal_host_home = _expect_json(
        host_client.get(f"/platform/api/series/{world.series.id}/home")
    )
    terminal_author_home = _expect_json(
        author_client.get(f"/platform/api/series/{world.series.id}/home")
    )
    terminal_outsider_home = _expect_json(
        outsider_client.get(f"/platform/api/series/{world.series.id}/home")
    )
    assert {item["id"]: item["status"] for item in terminal_host_home["tables"]} == {
        qq_table.id: "preparing",
        table_id: "settled",
    }
    assert {item["id"]: item["status"] for item in terminal_author_home["tables"]} == {
        qq_table.id: "preparing",
        table_id: "settled",
    }
    assert terminal_outsider_home["tables"] == []
    assert hidden_canon.id in {item["id"] for item in terminal_author_home["encyclopedia"]}
    for public_home in (home, terminal_host_home, terminal_outsider_home):
        assert hidden_canon.id not in {item["id"] for item in public_home["encyclopedia"]}

    def hidden_condition(home_payload):
        memorial = next(
            item for item in home_payload["hallOfFame"] if item["nodeId"] == player_node.id
        )
        return next(
            item["condition"]
            for item in memorial["achievements"]
            if item["definitionId"] == hidden_definition.id
        )

    assert hidden_condition(home) == "HIDDEN_CONDITION_CANARY"
    assert hidden_condition(terminal_author_home) == "HIDDEN_CONDITION_CANARY"
    assert hidden_condition(terminal_host_home) is None
    assert hidden_condition(terminal_outsider_home) is None
    died_memorial = next(item for item in home["hallOfFame"] if item["nodeId"] == died_node.id)
    assert died_memorial["kind"] == "died"
    assert died_memorial["summary"] == "DIED_ARCHIVE_CANARY"

    author_tables_response = author_client.get(
        f"/platform/api/author/scenarios/{world.scenario.id}/tables"
    )
    assert author_tables_response.status_code == 200
    author_tables = author_tables_response.json()
    assert set(author_tables) == {"scenario", "tables", "proposalQueueHref"}
    author_by_id = {item["id"]: item for item in author_tables["tables"]}
    assert author_by_id[qq_table.id]["record"] is None
    assert "resources" not in author_by_id[qq_table.id]
    assert author_by_id[table_id]["record"]["audits"]
    assert (
        player_client.get(f"/platform/api/author/scenarios/{world.scenario.id}/tables").status_code
        == 404
    )

    author_cards_response = author_client.get(
        f"/platform/api/author/series/{world.series.id}/cards",
        params={"query": "Open Road Wanderer"},
    )
    assert author_cards_response.status_code == 200
    author_cards = author_cards_response.json()
    assert set(author_cards) == {"seriesId", "query", "cards"}
    archived_card = next(
        card for card in author_cards["cards"] if card["cardId"] == cards[player.id]["id"]
    )
    assert archived_card["ownerAccountId"] == player.id
    assert archived_card["readOnly"] is True
    assert {chapter["kind"] for chapter in archived_card["chapters"]} == {
        "settled",
        "died",
    }
    assert {chapter["nodeId"] for chapter in archived_card["chapters"]} == {
        player_node.id,
        died_node.id,
    }
    assert (
        player_client.get(f"/platform/api/author/series/{world.series.id}/cards").status_code == 404
    )

    overlay_proposal = next(item for item in full_proposals if item.channel == "overlay")
    production_decide = EvolutionService._decide
    adoption_crash = {"armed": False}

    def crash_once_before_decision(self, *args, **kwargs):
        if adoption_crash["armed"]:
            adoption_crash["armed"] = False
            raise RuntimeError("U8_PRE_DECISION_CRASH")
        return production_decide(self, *args, **kwargs)

    monkeypatch.setattr(
        EvolutionService,
        "_decide",
        crash_once_before_decision,
    )
    adoption_crash["armed"] = True
    with pytest.raises(RuntimeError, match="U8_PRE_DECISION_CRASH"):
        author_client.post(f"/platform/api/author/proposals/{overlay_proposal.id}/adopt")
    assert EvolutionProposalStore(app.state.engine).get(overlay_proposal.id).status == "pending"
    overlay_adopted = _expect_json(
        author_client.post(f"/platform/api/author/proposals/{overlay_proposal.id}/adopt")
    )
    world_adopted = _expect_json(
        author_client.post(f"/platform/api/author/proposals/{world_proposal.id}/adopt")
    )
    with session_scope(app.state.engine) as session:
        overlay_package_rows = list(
            session.scalars(
                select(ContentPackageRecord).where(
                    ContentPackageRecord.source_proposal_id == overlay_proposal.id
                )
            )
        )
        assert len(overlay_package_rows) == 1
        overlay_packages = [
            {
                "id": package.id,
                "sourceProposalId": package.source_proposal_id,
            }
            for package in overlay_package_rows
        ]
        overlay_version_rows = list(
            session.scalars(
                select(ContentPackageVersionRecord).where(
                    ContentPackageVersionRecord.package_id == overlay_packages[0]["id"]
                )
            )
        )
        overlay_versions = [version.id for version in overlay_version_rows]
        world_node_rows = list(
            session.scalars(
                select(CanonNodeRecord).where(
                    CanonNodeRecord.source_proposal_id == world_proposal.id
                )
            )
        )
        world_nodes = [
            {
                "id": node.id,
                "sourceProposalId": node.source_proposal_id,
            }
            for node in world_node_rows
        ]
    assert len(overlay_versions) == 1
    assert len(world_nodes) == 1
    assert overlay_packages[0]["sourceProposalId"] == overlay_proposal.id
    assert world_nodes[0]["sourceProposalId"] == world_proposal.id
    assert overlay_adopted["status"] == "adopted"
    assert overlay_adopted["adoptedResourceType"] == ("content_package_version")
    assert overlay_adopted["adoptedResourceId"] == overlay_versions[0]
    assert world_adopted["status"] == "adopted"
    assert world_adopted["adoptedResourceType"] == "canon_node"
    assert world_adopted["adoptedResourceId"] == world_nodes[0]["id"]
    assert (
        app.state.content_entry_service.reassemble(
            overlay_versions[0],
            "evolution",
        )
        == overlay_proposal.payload
    )

    serialized_surfaces = json.dumps(
        [
            completion,
            terminal_record,
            personal,
            home,
            author_tables,
            author_cards,
            [audit.payload for audit in audits],
        ],
        ensure_ascii=False,
    )
    for source in raw_safety.values():
        assert source not in serialized_surfaces
    for account in (host, player):
        assert account.qq_user_id not in serialized_surfaces
    assert "FREEFORM_SEAT_SECRET_CANARY" not in serialized_surfaces
    assert "FREEFORM_AUDIT_SECRET_CANARY" not in serialized_surfaces

    return TerminalResult(
        settled=settled,
        terminal_record=terminal_record,
        personal=personal,
        home=home,
        author_tables=author_tables,
        author_cards=author_cards,
    )


def _phase_evolution_profiles_post_settlement_projection(
    terminal: TerminalResult,
) -> None:
    settled = terminal.settled
    ran = settled.ran
    opened = ran.opened
    context = opened.context
    app = context.app
    world = context.world
    provider = context.provider
    clock = context.clock
    host = context.host
    player = context.player
    host_client = context.host_client
    player_client = context.player_client
    table_id = opened.table_id
    raw_safety = opened.raw_safety
    completion = settled.completion
    awards = settled.awards
    full_proposals = settled.full_proposals
    audits = settled.audits
    terminal_record = terminal.terminal_record
    personal = terminal.personal
    home = terminal.home
    author_tables = terminal.author_tables
    author_cards = terminal.author_cards

    card_table_id = _settle_profile_table(
        app=app,
        world=world,
        provider=provider,
        host=host,
        player=player,
        host_client=host_client,
        player_client=player_client,
        profile="card",
        clock=clock,
    )
    assert [
        item
        for item in EvolutionProposalStore(app.state.engine).list_for_series(world.series.id)
        if item.table_id == card_table_id
    ] == []
    assert not any(
        request.metadata.get("operation") == "evolution-extraction"
        and request.metadata.get("tableId") == card_table_id
        for request in provider.requests
    )

    overlay_table_id = _settle_profile_table(
        app=app,
        world=world,
        provider=provider,
        host=host,
        player=player,
        host_client=host_client,
        player_client=player_client,
        profile="overlay",
        clock=clock,
    )
    overlay_proposals = [
        item
        for item in EvolutionProposalStore(app.state.engine).list_for_series(world.series.id)
        if item.table_id == overlay_table_id
    ]
    assert [item.channel for item in overlay_proposals] == ["overlay"]

    serialized_sensitive_sinks = json.dumps(
        {
            "provider": [
                {
                    "purpose": request.purpose,
                    "metadata": request.metadata,
                    "messages": request.messages,
                }
                for request in provider.requests
            ],
            "settlement": completion,
            "records": [terminal_record, personal, home, author_tables, author_cards],
            "achievements": [
                {
                    "definitionId": award.definition_id,
                    "source": award.source,
                    "reason": award.reason,
                }
                for award in awards
            ],
            "evolution": [item.payload for item in full_proposals],
            "audits": [audit.payload for audit in audits],
        },
        ensure_ascii=False,
    )
    for source in raw_safety.values():
        assert source not in serialized_sensitive_sinks
    assert SEAT_SECRET not in serialized_sensitive_sinks
    assert AUDIT_SECRET not in serialized_sensitive_sinks

    app.state.content_entry_service.persist_entry(
        version_ref=world.version.id,
        document="player-setup",
        document_key="castingOptions",
        payload=[
            {
                "id": "late-wanderer",
                "label": "Late Wanderer",
                "kind": "self-build",
                "secretObjective": {"goal": CASTING_SECRET},
            }
        ],
        audience=["group"],
        position=100,
    )
    stripped_lobby = _expect_json(player_client.get(f"/platform/api/tables/{table_id}/lobby"))
    assert CASTING_SECRET not in json.dumps(stripped_lobby, ensure_ascii=False)
    assert stripped_lobby["castingOptions"] == [
        {
            "id": "late-wanderer",
            "label": "Late Wanderer",
            "kind": "self-build",
        }
    ]
    projected_player_setup = next(
        entry
        for entry in stripped_lobby["contentEntries"]
        if entry["document"] == "player-setup" and entry["documentKey"] == "castingOptions"
    )
    assert CASTING_SECRET not in json.dumps(
        projected_player_setup,
        ensure_ascii=False,
    )


def test_freeform_empty_rule_full_lifecycle_parity(tmp_path, monkeypatch):
    with ExitStack() as stack:
        opened = _phase_open_prepare(tmp_path, monkeypatch, stack)
        ran = _phase_run_empty_stack_artifact(opened, monkeypatch)
        settled = _phase_settle_growth_awards(ran)
        terminal = _phase_terminal_surfaces_archive_adoption(settled, monkeypatch)
        _phase_evolution_profiles_post_settlement_projection(terminal)


def test_freeform_seal_row_native_and_lobby_api_strip_casting_secret(
    tmp_path,
    monkeypatch,
):
    clock = FixedClock()
    app = create_u8_app(tmp_path, clock)
    with ExitStack() as stack:
        client = stack.enter_context(TestClient(app, base_url="https://trpg.example"))
        world = seal_freeform_world(
            client,
            monkeypatch,
            clock,
            include_casting_secret=True,
        )
        artifact_id = world.seal_payload["scenarioBundle"]["artifactId"]
        download = client.get(f"/build-workbench/api/artifacts/{artifact_id}/download")
        assert download.status_code == 200
        with ZipFile(BytesIO(download.content), "r") as archive:
            sealed_scenario = json.loads(archive.read("content/scenario.json").decode("utf-8"))
            sealed_lobby = json.loads(archive.read("content/lobby.json").decode("utf-8"))
            sealed_player_setup = json.loads(
                archive.read("content/player-setup.json").decode("utf-8")
            )

        public_casting = {
            "id": "open-road-wanderer",
            "label": "The Open Road Wanderer",
            "kind": "self-build",
        }
        assert sealed_scenario["playerSetup"]["castingOptions"] == [
            {
                **public_casting,
                "secretObjective": {"goal": CASTING_SECRET},
            }
        ]
        row_lobby = app.state.content_entry_service.reassemble(
            world.version.id,
            "lobby",
        )
        row_player_setup = app.state.content_entry_service.reassemble(
            world.version.id,
            "player-setup",
        )
        for projection in (
            sealed_lobby,
            sealed_player_setup,
            row_lobby,
            row_player_setup,
        ):
            assert CASTING_SECRET not in json.dumps(projection, ensure_ascii=False)
        assert sealed_lobby["castingOptions"] == [public_casting]
        assert sealed_player_setup["playerSetup"]["castingOptions"] == [public_casting]
        assert row_lobby["castingOptions"] == [public_casting]
        assert row_player_setup["playerSetup"]["castingOptions"] == [public_casting]

        host, host_password = provision(app, HOST_QQ, clock)
        with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
            websocket.send_json(
                group_event(
                    message_id=88,
                    user_id=host.qq_user_id,
                    text=f"/开桌 {world.scenario.share_code.lower()}",
                )
            )
            assert websocket.receive_json()["action"] == "send_group_msg"
            assert websocket.receive_json()["action"] == "send_private_msg"
        [qq_table] = app.state.play_table_store.list_by_group(GROUP_ID)
        host_client = stack.enter_context(closing(login(app, host.qq_user_id, host_password)))
        api_lobby = _expect_json(host_client.get(f"/platform/api/tables/{qq_table.id}/lobby"))
        assert api_lobby["castingOptions"] == [public_casting]
        assert CASTING_SECRET not in json.dumps(api_lobby, ensure_ascii=False)
