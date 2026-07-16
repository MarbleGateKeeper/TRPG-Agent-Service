import json
from dataclasses import dataclass, field
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from tests.unit.test_table_departures import ScriptedCompletionBridge, _active_game
from trpg_service.ai.providers.base import ModelRequest, ModelResponse
from trpg_service.library.content import ContentEntryService
from trpg_service.library.evolution import EvolutionError, EvolutionService
from trpg_service.storage.content_entries import ContentEntryStore
from trpg_service.storage.db import session_scope
from trpg_service.storage.evolution_proposals import EvolutionProposalStore
from trpg_service.storage.models import (
    CanonNodeRecord,
    ContentPackageRecord,
    ContentPackageVersionRecord,
    EvolutionProposalRecord,
    PlayTableRecord,
    PlayTableSettlementRecord,
    ScenarioRecord,
)
from trpg_service.storage.table_audits import PlayTableAuditStore
from trpg_service.tables.settlement_trigger import TableSettlementService

NOW = datetime(2050, 7, 1, tzinfo=UTC)


def _summary_response(game, table):
    return json.dumps(
        {
            "summary": "The gate becomes a market at dawn.",
            "seats": [
                {
                    "seatId": seat.id,
                    "summary": "Carried the news home.",
                    "highlights": ["Opened the gate."],
                    "stateChanges": ["Known beyond the wall."],
                }
                for seat in game.seats.seats_for(table.id)
            ],
        }
    )


def _evolution_response(*, oversized=False):
    suffix = "x" * 5_000 if oversized else ""
    materials = [
        {
            "kind": "npc" if index % 2 == 0 else "event",
            "name": f"Witness {index}{suffix}",
            "description": f"Carries a new gate story {index}.{suffix}",
        }
        for index in range(20 if oversized else 2)
    ]
    materials.append(
        {"kind": "invalid", "name": "Ignore", "description": "Ignore"}
    )
    return json.dumps(
        {
            "overlay": {
                "title": f"Gate Echoes{suffix}",
                "summary": f"Rumors spread beyond the gate.{suffix}",
                "materials": materials,
            },
            "world": {
                "title": f"The Open Gate{suffix}",
                "summary": f"Trade now crosses the old boundary.{suffix}",
                "stateDelta": {
                    "gate": "open",
                    "nested": {"text": suffix or "bounded"},
                },
                "anchoredStack": ["MODEL_FORGED_ANCHOR"],
                "accumulatedOverlays": ["MODEL_FORGED_OVERLAY"],
            },
        }
    )


@dataclass
class RoutingBridge:
    engine: object
    table_id: str
    responses: dict[str, str | Exception]
    requests: list[ModelRequest] = field(default_factory=list)
    observations: list[tuple[str, str, int]] = field(default_factory=list)

    def __call__(self, request: ModelRequest) -> ModelResponse:
        operation = request.metadata["operation"]
        self.requests.append(request)
        with session_scope(self.engine) as session:
            table = session.get(PlayTableRecord, self.table_id)
            proposal_count = len(
                list(
                    session.scalars(
                        select(EvolutionProposalRecord).where(
                            EvolutionProposalRecord.table_id == self.table_id
                        )
                    )
                )
            )
            self.observations.append((operation, table.status, proposal_count))
        response = self.responses[operation]
        if isinstance(response, Exception):
            raise response
        return ModelResponse(text=response)


@dataclass
class FailingEvolutionPersistence:
    delegate: EvolutionService

    def prepare(self, *args, **kwargs):
        return self.delegate.prepare(*args, **kwargs)

    def persist_in_session(self, session, plan, *, now):
        self.delegate.persist_in_session(session, plan, now=now)
        raise RuntimeError("injected_evolution_persistence_failure")


def _services(tmp_path, *, profile="full", evolution_response=None):
    game, table, _, _ = _active_game(tmp_path, ScriptedCompletionBridge([]))
    scenario = game.tables_service.scenario_for_table(table)
    game.library.set_scenario_evolution_profile(
        game.author_id,
        scenario.id,
        profile,
        now=NOW,
    )
    bridge = RoutingBridge(
        game.tables.engine,
        table.id,
        {
            "settlement-summary": _summary_response(game, table),
            "evolution-extraction": (
                _evolution_response()
                if evolution_response is None
                else evolution_response
            ),
        },
    )
    evolution = EvolutionService(
        engine=game.tables.engine,
        completion_bridge=bridge,
        audits=PlayTableAuditStore(game.tables.engine),
        library=game.library,
        content=ContentEntryService(ContentEntryStore(game.tables.engine)),
    )
    settlement = TableSettlementService(
        engine=game.tables.engine,
        artifact_root=tmp_path / "artifacts",
        table_service=game.tables_service,
        completion_bridge=bridge,
        audits=PlayTableAuditStore(game.tables.engine),
        card_service=game.cards_service,
        evolution_service=evolution,
    )
    return game, table, scenario, bridge, evolution, settlement


@pytest.mark.parametrize(
    ("profile", "kind", "expected_channels", "expect_ai"),
    [
        ("card", "settled", [], False),
        ("overlay", "settled", ["overlay"], True),
        ("full", "settled", ["overlay", "world"], True),
        ("full", "aborted", [], False),
    ],
)
def test_settlement_filters_evolution_channels_by_profile_and_abort(
    tmp_path,
    profile,
    kind,
    expected_channels,
    expect_ai,
):
    game, table, _, bridge, _, settlement = _services(
        tmp_path,
        profile=profile,
    )

    settlement.settle(
        game.host_id,
        table.id,
        kind=kind,
        ending_narrative=None,
        now=NOW,
    )

    proposals = EvolutionProposalStore(game.tables.engine).list_for_series(
        game.series_id
    )
    assert sorted(proposal.channel for proposal in proposals) == expected_channels
    operations = [request.metadata["operation"] for request in bridge.requests]
    assert ("evolution-extraction" in operations) is expect_ai
    assert all(
        observation[1:] == ("active", 0)
        for observation in bridge.observations
    )


def test_scenario_without_series_never_generates_evolution_proposals(tmp_path):
    game, table, scenario, bridge, _, settlement = _services(tmp_path, profile="full")
    with session_scope(game.tables.engine) as session:
        session.get(ScenarioRecord, scenario.id).series_id = None

    settlement.settle(
        game.host_id,
        table.id,
        kind="settled",
        ending_narrative=None,
        now=NOW,
    )

    assert EvolutionProposalStore(game.tables.engine).list_for_series(game.series_id) == []
    assert [request.metadata["operation"] for request in bridge.requests] == [
        "settlement-summary"
    ]


def test_evolution_payload_is_bounded_and_model_anchor_fields_are_overwritten(tmp_path):
    game, table, _, _, _, settlement = _services(
        tmp_path,
        profile="full",
        evolution_response=_evolution_response(oversized=True),
    )

    settlement.settle(
        game.host_id,
        table.id,
        kind="settled",
        ending_narrative=None,
        now=NOW,
    )

    proposals = {
        proposal.channel: proposal
        for proposal in EvolutionProposalStore(game.tables.engine).list_for_series(
            game.series_id
        )
    }
    overlay = proposals["overlay"]
    world = proposals["world"]
    assert overlay.channel == "overlay"
    assert len(overlay.payload["title"]) <= 200
    assert len(overlay.payload["summary"]) <= 2_000
    assert len(overlay.payload["materials"]) <= 12
    assert {item["kind"] for item in overlay.payload["materials"]} <= {
        "npc",
        "location",
        "rumor",
        "event",
    }
    assert all(len(item["name"]) <= 200 for item in overlay.payload["materials"])
    assert all(
        len(item["description"]) <= 1_000
        for item in overlay.payload["materials"]
    )
    assert world.channel == "world"
    assert world.payload["anchoredStack"] == [game.rule_v1_id]
    assert world.payload["accumulatedOverlays"] == []
    assert "MODEL_FORGED" not in json.dumps(world.payload)
    assert len(json.dumps(world.payload["stateDelta"])) <= 8_000


def test_evolution_failure_audits_safely_and_does_not_block_settlement(tmp_path):
    game, table, _, _, _, settlement = _services(
        tmp_path,
        profile="full",
        evolution_response=RuntimeError("MODEL_RAW_EXCEPTION_CANARY"),
    )

    result = settlement.settle(
        game.host_id,
        table.id,
        kind="settled",
        ending_narrative=None,
        now=NOW,
    )

    assert result.kind == "settled"
    assert EvolutionProposalStore(game.tables.engine).list_for_series(game.series_id) == []
    [audit] = [
        audit
        for audit in PlayTableAuditStore(game.tables.engine).list_for_table(table.id)
        if audit.kind == "evolution_proposal_generation_failed"
    ]
    assert audit.payload == {
        "reason": "model_or_parse_failure",
        "requestedChannels": ["overlay", "world"],
    }
    assert "MODEL_RAW_EXCEPTION_CANARY" not in json.dumps(audit.payload)


def test_evolution_persistence_failure_rolls_back_all_terminal_facts(tmp_path):
    game, table, _, bridge, evolution, _ = _services(tmp_path, profile="full")
    settlement = TableSettlementService(
        engine=game.tables.engine,
        artifact_root=tmp_path / "artifacts",
        table_service=game.tables_service,
        completion_bridge=bridge,
        audits=PlayTableAuditStore(game.tables.engine),
        card_service=game.cards_service,
        evolution_service=FailingEvolutionPersistence(evolution),
    )

    with pytest.raises(RuntimeError, match="injected_evolution_persistence_failure"):
        settlement.settle(
            game.host_id,
            table.id,
            kind="settled",
            ending_narrative=None,
            now=NOW,
        )

    with session_scope(game.tables.engine) as session:
        assert session.get(PlayTableRecord, table.id).status == "active"
        assert session.scalar(
            select(PlayTableSettlementRecord).where(
                PlayTableSettlementRecord.table_id == table.id
            )
        ) is None
        assert list(
            session.scalars(
                select(EvolutionProposalRecord).where(
                    EvolutionProposalRecord.table_id == table.id
                )
            )
        ) == []


def _pending_proposal(game, table, channel, payload):
    return EvolutionProposalStore(game.tables.engine).create(
        table_id=table.id,
        series_id=game.series_id,
        channel=channel,
        payload=payload,
        created_at=NOW,
    )


def test_author_adopts_overlay_through_versioned_package_and_content_rows(tmp_path):
    game, table, _, _, evolution, _ = _services(tmp_path, profile="card")
    proposal = _pending_proposal(
        game,
        table,
        "overlay",
        {
            "title": "Gate Echoes",
            "summary": "Stories gather at the gate.",
            "materials": [
                {
                    "kind": "rumor",
                    "name": "The Open Way",
                    "description": "Travelers say the boundary is gone.",
                }
            ],
        },
    )

    decided = evolution.adopt(game.author_id, proposal.id, now=NOW)

    version = game.library.content_packages.get_version(decided.adopted_resource_id)
    package = game.library.content_packages.get(version.package_id)
    assert decided.status == "adopted"
    assert decided.adopted_resource_type == "content_package_version"
    assert package.owner_account_id == game.author_id
    assert package.series_id == game.series_id
    assert package.kind == "background"
    assert package.overlay is True
    assert ContentEntryService(
        ContentEntryStore(game.tables.engine)
    ).reassemble(version.id, "evolution")["materials"][0]["kind"] == "rumor"
    with pytest.raises(EvolutionError, match="proposal_already_decided"):
        evolution.adopt(game.author_id, proposal.id, now=NOW)


def test_author_adopts_world_with_table_parent_and_deterministic_anchor_spectrum(tmp_path):
    game, table, _, _, evolution, _ = _services(tmp_path, profile="card")
    overlay_package = game.library.create_content_package(
        game.author_id,
        name="Prior Echoes",
        kind="background",
        overlay=True,
        series_id=game.series_id,
        now=NOW,
    )
    overlay_version = game.library.publish_content_package_version(
        game.author_id,
        overlay_package.id,
        artifact_id=None,
        migration_notes=None,
        now=NOW,
    )
    anchored_parent = game.library.create_canon_node(
        game.author_id,
        game.series_id,
        parent_id=table.canon_node_id,
        title="Prior Branch",
        anchored_stack=[game.rule_v1_id],
        accumulated_overlays=[overlay_version.id],
        now=NOW,
    )
    with session_scope(game.tables.engine) as session:
        session.get(PlayTableRecord, table.id).canon_node_id = anchored_parent.id
    proposal = _pending_proposal(
        game,
        table,
        "world",
        {
            "title": "The Open Gate",
            "summary": "Trade crosses the boundary.",
            "stateDelta": {"gate": "open"},
            "anchoredStack": ["FORGED"],
            "accumulatedOverlays": ["FORGED"],
        },
    )

    decided = evolution.adopt(game.author_id, proposal.id, now=NOW)

    node = game.library.canon_nodes.get(decided.adopted_resource_id)
    assert decided.adopted_resource_type == "canon_node"
    assert node.parent_id == anchored_parent.id
    assert node.source_table_id == table.id
    assert node.anchored_stack == [game.rule_v1_id]
    assert node.accumulated_overlays == [overlay_version.id]
    assert node.state_delta == {"gate": "open"}


def test_world_without_table_anchor_uses_mainline_parent(tmp_path):
    game, table, _, _, evolution, _ = _services(tmp_path, profile="card")
    mainline = game.library.series.get(game.series_id).mainline_node_id
    with session_scope(game.tables.engine) as session:
        session.get(PlayTableRecord, table.id).canon_node_id = None
    proposal = _pending_proposal(
        game,
        table,
        "world",
        {
            "title": "A New Road",
            "summary": "A road crosses the old wall.",
            "stateDelta": {"road": "open"},
            "anchoredStack": [],
            "accumulatedOverlays": [],
        },
    )

    decided = evolution.adopt(game.author_id, proposal.id, now=NOW)

    assert game.library.canon_nodes.get(decided.adopted_resource_id).parent_id == mainline


def test_world_downgrade_creates_overlay_and_archive_is_terminal(tmp_path):
    game, table, _, _, evolution, _ = _services(tmp_path, profile="card")
    world = _pending_proposal(
        game,
        table,
        "world",
        {
            "title": "A Changed Gate",
            "summary": "The gate may have changed.",
            "stateDelta": {"gate": "uncertain"},
            "anchoredStack": [],
            "accumulatedOverlays": [],
        },
    )
    overlay = _pending_proposal(
        game,
        table,
        "overlay",
        {"title": "Archive Me", "summary": "No change.", "materials": []},
    )

    downgraded = evolution.downgrade(game.author_id, world.id, now=NOW)
    archived = evolution.archive(game.author_id, overlay.id, now=NOW)

    version = game.library.content_packages.get_version(
        downgraded.adopted_resource_id
    )
    package = game.library.content_packages.get(version.package_id)
    assert downgraded.status == "downgraded"
    assert downgraded.adopted_resource_type == "content_package_version"
    assert package.overlay is True
    assert archived.status == "archived"
    assert archived.adopted_resource_id is None
    with pytest.raises(EvolutionError, match="proposal_already_decided"):
        evolution.archive(game.author_id, overlay.id, now=NOW)


def test_only_world_proposals_can_be_downgraded_and_non_owner_is_hidden(tmp_path):
    game, table, _, _, evolution, _ = _services(tmp_path, profile="card")
    overlay = _pending_proposal(
        game,
        table,
        "overlay",
        {"title": "Echo", "summary": "Echo.", "materials": []},
    )

    with pytest.raises(EvolutionError, match="proposal_not_downgradable"):
        evolution.downgrade(game.author_id, overlay.id, now=NOW)
    with pytest.raises(EvolutionError, match="not_found"):
        evolution.adopt(game.player_id, overlay.id, now=NOW)
    assert EvolutionProposalStore(game.tables.engine).get(overlay.id).status == "pending"


def test_author_list_filters_owned_proposals_by_series_and_scenario(tmp_path):
    game, table, scenario, _, evolution, _ = _services(tmp_path, profile="card")
    proposal = _pending_proposal(
        game,
        table,
        "overlay",
        {"title": "Echo", "summary": "Echo.", "materials": []},
    )

    by_series = evolution.list_for_owner(
        game.author_id,
        series_id=game.series_id,
    )
    by_scenario = evolution.list_for_owner(
        game.author_id,
        scenario_id=scenario.id,
    )

    assert [record.id for record in by_series] == [proposal.id]
    assert [record.id for record in by_scenario] == [proposal.id]
    with pytest.raises(EvolutionError, match="not_found"):
        evolution.list_for_owner(game.player_id, series_id=game.series_id)
    with pytest.raises(EvolutionError, match="not_found"):
        evolution.list_for_owner(game.author_id, scenario_id="scn_missing")


def test_creator_capability_is_rechecked_when_adopting(tmp_path):
    game, table, _, _, evolution, _ = _services(tmp_path, profile="card")
    proposal = _pending_proposal(
        game,
        table,
        "world",
        {
            "title": "Blocked Change",
            "summary": "Must not be adopted.",
            "stateDelta": {},
            "anchoredStack": [],
            "accumulatedOverlays": [],
        },
    )
    game.accounts.set_flags(game.author_id, can_create=False, now=NOW)

    with pytest.raises(Exception, match="creator_capability_required"):
        evolution.adopt(game.author_id, proposal.id, now=NOW)
    with session_scope(game.tables.engine) as session:
        assert session.get(EvolutionProposalRecord, proposal.id).status == "pending"
        assert session.scalar(
            select(CanonNodeRecord).where(
                CanonNodeRecord.source_table_id == table.id
            )
        ) is None
        assert session.scalar(
            select(ContentPackageVersionRecord).where(
                ContentPackageVersionRecord.created_at == NOW
            )
        ) is None


def test_adopt_retry_after_pre_decision_crash_reuses_products(tmp_path, monkeypatch):
    # 验收 M2:采纳产物先于裁决事务落库;裁决前崩溃的重试必须复用产物,不产重复包/节点。
    game, table, _, _, evolution, _ = _services(tmp_path, profile="card")
    overlay = _pending_proposal(
        game,
        table,
        "overlay",
        {
            "title": "Gate Echoes",
            "summary": "Stories gather at the gate.",
            "materials": [
                {
                    "kind": "rumor",
                    "name": "The Open Way",
                    "description": "Travelers say the boundary is gone.",
                }
            ],
        },
    )
    world = _pending_proposal(
        game,
        table,
        "world",
        {
            "title": "The Open Gate",
            "summary": "Trade crosses the boundary.",
            "stateDelta": {"gate": "open"},
            "anchoredStack": [],
            "accumulatedOverlays": [],
        },
    )
    original_decide = EvolutionService._decide
    crash = {"armed": False}

    def crashing_decide(self, *args, **kwargs):
        if crash["armed"]:
            crash["armed"] = False
            raise RuntimeError("simulated crash before adjudication commit")
        return original_decide(self, *args, **kwargs)

    monkeypatch.setattr(EvolutionService, "_decide", crashing_decide)

    crash["armed"] = True
    with pytest.raises(RuntimeError, match="simulated crash"):
        evolution.adopt(game.author_id, overlay.id, now=NOW)
    decided_overlay = evolution.adopt(game.author_id, overlay.id, now=NOW)

    crash["armed"] = True
    with pytest.raises(RuntimeError, match="simulated crash"):
        evolution.adopt(game.author_id, world.id, now=NOW)
    decided_world = evolution.adopt(game.author_id, world.id, now=NOW)

    with session_scope(game.tables.engine) as session:
        overlay_packages = list(
            session.scalars(
                select(ContentPackageRecord).where(
                    ContentPackageRecord.source_proposal_id == overlay.id
                )
            )
        )
        world_nodes = list(
            session.scalars(
                select(CanonNodeRecord).where(
                    CanonNodeRecord.source_proposal_id == world.id
                )
            )
        )
        versions = list(
            session.scalars(
                select(ContentPackageVersionRecord).where(
                    ContentPackageVersionRecord.package_id == overlay_packages[0].id
                )
            )
        )
        for record in [*overlay_packages, *world_nodes, *versions]:
            session.expunge(record)
    assert len(overlay_packages) == 1
    assert len(versions) == 1
    assert decided_overlay.status == "adopted"
    assert decided_overlay.adopted_resource_id == versions[0].id
    assert len(world_nodes) == 1
    assert decided_world.status == "adopted"
    assert decided_world.adopted_resource_id == world_nodes[0].id
    reassembled = ContentEntryService(
        ContentEntryStore(game.tables.engine)
    ).reassemble(versions[0].id, "evolution")
    assert reassembled["title"] == "Gate Echoes"


def test_world_downgrade_retry_after_crash_reuses_overlay_package(tmp_path, monkeypatch):
    # 验收 M2:降级与采纳同一发布通路,崩溃重试同样按 source_proposal_id 复用。
    game, table, _, _, evolution, _ = _services(tmp_path, profile="card")
    world = _pending_proposal(
        game,
        table,
        "world",
        {
            "title": "A New Road",
            "summary": "A road crosses the old wall.",
            "stateDelta": {"road": "open"},
            "anchoredStack": [],
            "accumulatedOverlays": [],
        },
    )
    original_decide = EvolutionService._decide
    crash = {"armed": True}

    def crashing_decide(self, *args, **kwargs):
        if crash["armed"]:
            crash["armed"] = False
            raise RuntimeError("simulated crash before adjudication commit")
        return original_decide(self, *args, **kwargs)

    monkeypatch.setattr(EvolutionService, "_decide", crashing_decide)

    with pytest.raises(RuntimeError, match="simulated crash"):
        evolution.downgrade(game.author_id, world.id, now=NOW)
    decided = evolution.downgrade(game.author_id, world.id, now=NOW)

    with session_scope(game.tables.engine) as session:
        packages = list(
            session.scalars(
                select(ContentPackageRecord).where(
                    ContentPackageRecord.source_proposal_id == world.id
                )
            )
        )
        for record in packages:
            session.expunge(record)
    assert decided.status == "downgraded"
    assert len(packages) == 1
