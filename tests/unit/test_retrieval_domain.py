import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import event

from trpg_service.retrieval import (
    MemoryCorpusReader,
    RetrievalNotFound,
    RetrievalScopeResolver,
)
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import (
    AccountRecord,
    CanonNodeRecord,
    CardNodeRecord,
    CharacterCardRecord,
    ContentEntryRecord,
    ContentPackageRecord,
    ContentPackageVersionRecord,
    EvolutionProposalRecord,
    PlayTableRecord,
    PlayTableSeatRecord,
    PlayTableSettlementDecisionRecord,
    PlayTableSettlementRecord,
    ScenarioRecord,
    ScenarioVersionRecord,
    SeriesRecord,
    VersionContentEntryRecord,
)

BASE_TIME = datetime(2000, 1, 1, tzinfo=UTC)
SAFETY_CANARY = "RETRIEVAL_SAFETY_SOURCE_CANARY"
RULE_CANARY = "RETRIEVAL_RULE_TEXT_CANARY"
AUDIT_CANARY = "RETRIEVAL_AUDIT_CANARY"
PENDING_CANARY = "RETRIEVAL_PENDING_PROPOSAL_CANARY"
CROSS_SERIES_CANARY = "RETRIEVAL_CROSS_SERIES_CANARY"
WRONG_ADOPTION_CANARY = "RETRIEVAL_WRONG_ADOPTION_CANARY"


def _engine(tmp_path: Path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'retrieval.db'}")
    create_tables(engine)
    _seed(engine)
    return engine


def _seed(engine) -> None:
    owner = AccountRecord(
        id="acct_owner",
        qq_user_id="10001",
        password_hash="hash",
        must_change_password=False,
        created_at=BASE_TIME,
        updated_at=BASE_TIME,
    )
    outsider = AccountRecord(
        id="acct_outsider",
        qq_user_id="10002",
        password_hash="hash",
        must_change_password=False,
        created_at=BASE_TIME,
        updated_at=BASE_TIME,
    )
    player = AccountRecord(
        id="acct_player",
        qq_user_id="10003",
        password_hash="hash",
        must_change_password=False,
        created_at=BASE_TIME,
        updated_at=BASE_TIME,
    )
    series = SeriesRecord(
        id="ser_main",
        owner_account_id=owner.id,
        name="Main Chronicle",
        publish_level="private",
        mainline_node_id="cnn_current",
        created_at=BASE_TIME,
        updated_at=BASE_TIME,
    )
    other_series = SeriesRecord(
        id="ser_other",
        owner_account_id=outsider.id,
        name="Other Chronicle",
        publish_level="private",
        created_at=BASE_TIME,
        updated_at=BASE_TIME,
    )
    scenario = ScenarioRecord(
        id="scn_main",
        owner_account_id=owner.id,
        series_id=series.id,
        name="Main Scenario",
        publish_level="private",
        evolution_profile="full",
        share_code="ABC123",
        created_at=BASE_TIME,
        updated_at=BASE_TIME,
    )
    other_scenario = ScenarioRecord(
        id="scn_other",
        owner_account_id=outsider.id,
        series_id=other_series.id,
        name="Other Scenario",
        publish_level="private",
        evolution_profile="full",
        share_code="XYZ789",
        created_at=BASE_TIME,
        updated_at=BASE_TIME,
    )
    background = ContentPackageRecord(
        id="cpk_background",
        owner_account_id=owner.id,
        series_id=series.id,
        kind="background",
        overlay=False,
        name="Background",
        created_at=BASE_TIME,
        updated_at=BASE_TIME,
    )
    overlay = ContentPackageRecord(
        id="cpk_overlay",
        owner_account_id=owner.id,
        series_id=series.id,
        kind="background",
        overlay=True,
        name="Overlay",
        source_proposal_id="evp_adopted",
        created_at=BASE_TIME,
        updated_at=BASE_TIME,
    )
    rules = ContentPackageRecord(
        id="cpk_rules",
        owner_account_id=owner.id,
        series_id=series.id,
        kind="rule",
        overlay=False,
        name="Rules",
        created_at=BASE_TIME,
        updated_at=BASE_TIME,
    )
    other_background = ContentPackageRecord(
        id="cpk_other",
        owner_account_id=outsider.id,
        series_id=other_series.id,
        kind="background",
        overlay=False,
        name="Other Background",
        created_at=BASE_TIME,
        updated_at=BASE_TIME,
    )
    versions = [
        ScenarioVersionRecord(
            id="scv_main_old",
            scenario_id=scenario.id,
            version=1,
            rule_stack=["cpv_rules"],
            background_stack=["cpv_background_old"],
            created_at=BASE_TIME,
        ),
        ScenarioVersionRecord(
            id="scv_main_latest",
            scenario_id=scenario.id,
            version=2,
            rule_stack=["cpv_rules"],
            background_stack=["cpv_background_latest"],
            created_at=BASE_TIME + timedelta(days=1),
        ),
        ScenarioVersionRecord(
            id="scv_other",
            scenario_id=other_scenario.id,
            version=1,
            rule_stack=[],
            background_stack=["cpv_other"],
            created_at=BASE_TIME,
        ),
        ContentPackageVersionRecord(
            id="cpv_background_old",
            package_id=background.id,
            version=1,
            created_at=BASE_TIME,
        ),
        ContentPackageVersionRecord(
            id="cpv_background_latest",
            package_id=background.id,
            version=2,
            created_at=BASE_TIME + timedelta(days=1),
        ),
        ContentPackageVersionRecord(
            id="cpv_overlay_adopted",
            package_id=overlay.id,
            version=1,
            created_at=BASE_TIME,
        ),
        ContentPackageVersionRecord(
            id="cpv_overlay_wrong_latest",
            package_id=overlay.id,
            version=2,
            created_at=BASE_TIME + timedelta(days=2),
        ),
        ContentPackageVersionRecord(
            id="cpv_rules",
            package_id=rules.id,
            version=1,
            created_at=BASE_TIME,
        ),
        ContentPackageVersionRecord(
            id="cpv_other",
            package_id=other_background.id,
            version=1,
            created_at=BASE_TIME,
        ),
    ]
    entries = [
        _entry("cet_scenario_old", "old scenario lore"),
        _entry("cet_scenario_latest", "latest scenario lore"),
        _entry("cet_background_old", "old background lore"),
        _entry("cet_background_latest", "latest background lore"),
        _entry("cet_overlay_adopted", "exact adopted overlay lore"),
        _entry("cet_overlay_wrong", WRONG_ADOPTION_CANARY),
        _entry("cet_rules", RULE_CANARY),
        _entry("cet_audit", AUDIT_CANARY),
        _entry("cet_other", CROSS_SERIES_CANARY),
    ]
    bindings = [
        _binding("vce_scenario_old", "scv_main_old", "cet_scenario_old"),
        _binding("vce_scenario_latest", "scv_main_latest", "cet_scenario_latest"),
        _binding("vce_background_old", "cpv_background_old", "cet_background_old"),
        _binding(
            "vce_background_latest",
            "cpv_background_latest",
            "cet_background_latest",
        ),
        _binding(
            "vce_overlay_adopted",
            "cpv_overlay_adopted",
            "cet_overlay_adopted",
        ),
        _binding(
            "vce_overlay_wrong",
            "cpv_overlay_wrong_latest",
            "cet_overlay_wrong",
        ),
        _binding("vce_rules", "cpv_rules", "cet_rules"),
        _binding("vce_audit", "scv_main_latest", "cet_audit", audience=["audit"]),
        _binding("vce_other", "cpv_other", "cet_other"),
    ]
    canon = [
        CanonNodeRecord(
            id="cnn_root",
            series_id=series.id,
            title="Root canon",
            summary="root revealed canon",
            state_delta={"root": True},
            openable=True,
            source_table_id="tbl_prior",
            anchored_stack=["cpv_rules", "cpv_background_latest"],
            accumulated_overlays=[],
            created_at=BASE_TIME + timedelta(days=2),
            updated_at=BASE_TIME + timedelta(days=2),
        ),
        CanonNodeRecord(
            id="cnn_current",
            series_id=series.id,
            parent_id="cnn_root",
            title="Current canon",
            summary="current revealed canon",
            state_delta={"current": True},
            openable=True,
            source_table_id="tbl_prior",
            source_proposal_id="evp_adopted",
            anchored_stack=["cpv_rules", "cpv_background_latest"],
            accumulated_overlays=[
                "cpv_overlay_adopted",
                "cpv_overlay_wrong_latest",
            ],
            created_at=BASE_TIME + timedelta(days=3),
            updated_at=BASE_TIME + timedelta(days=3),
        ),
        CanonNodeRecord(
            id="cnn_hidden",
            series_id=series.id,
            title="Hidden canon",
            summary="hidden canon canary",
            state_delta={"hidden": True},
            openable=False,
            anchored_stack=["cpv_background_latest"],
            accumulated_overlays=[],
            created_at=BASE_TIME + timedelta(days=4),
            updated_at=BASE_TIME + timedelta(days=4),
        ),
        CanonNodeRecord(
            id="cnn_other",
            series_id=other_series.id,
            title="Other canon",
            summary=CROSS_SERIES_CANARY,
            state_delta={},
            openable=True,
            anchored_stack=["cpv_other"],
            accumulated_overlays=[],
            created_at=BASE_TIME,
            updated_at=BASE_TIME,
        ),
    ]
    tables = [
        _table(
            "tbl_prior",
            "scv_main_old",
            owner.id,
            status="settled",
            canon_node_id="cnn_root",
            created_at=BASE_TIME + timedelta(days=4),
        ),
        _table(
            "tbl_current",
            "scv_main_latest",
            owner.id,
            status="active",
            canon_node_id="cnn_current",
            suspension_summary="current suspension memory",
            created_at=BASE_TIME + timedelta(days=10),
        ),
        _table(
            "tbl_later",
            "scv_main_latest",
            owner.id,
            status="settled",
            canon_node_id="cnn_current",
            created_at=BASE_TIME + timedelta(days=11),
        ),
        _table(
            "tbl_other",
            "scv_other",
            outsider.id,
            status="settled",
            canon_node_id="cnn_other",
            created_at=BASE_TIME + timedelta(days=2),
        ),
    ]
    seats = [
        PlayTableSeatRecord(
            id="seat_prior",
            table_id="tbl_prior",
            player_account_id=player.id,
            invite_status="accepted",
            safety_notes=SAFETY_CANARY,
            created_at=BASE_TIME + timedelta(days=4),
            updated_at=BASE_TIME + timedelta(days=4),
        ),
        PlayTableSeatRecord(
            id="seat_current",
            table_id="tbl_current",
            player_account_id=player.id,
            invite_status="accepted",
            safety_notes=SAFETY_CANARY,
            departure_kind="departed",
            departure_narrative="current departure memory",
            departed_at=BASE_TIME + timedelta(days=10, hours=1),
            created_at=BASE_TIME + timedelta(days=10),
            updated_at=BASE_TIME + timedelta(days=10, hours=1),
        ),
    ]
    settlements = [
        PlayTableSettlementRecord(
            id="stl_prior",
            table_id="tbl_prior",
            kind="settled",
            summary="prior settlement memory",
            seat_summaries={"seat_prior": {"summary": "prior seat memory"}},
            revealed_at=BASE_TIME + timedelta(days=5),
            settled_at=BASE_TIME + timedelta(days=5),
        ),
        PlayTableSettlementRecord(
            id="stl_later",
            table_id="tbl_later",
            kind="settled",
            summary="later settlement must not drift into current run",
            seat_summaries={},
            revealed_at=BASE_TIME + timedelta(days=12),
            settled_at=BASE_TIME + timedelta(days=12),
        ),
        PlayTableSettlementRecord(
            id="stl_other",
            table_id="tbl_other",
            kind="settled",
            summary=CROSS_SERIES_CANARY,
            seat_summaries={},
            revealed_at=BASE_TIME + timedelta(days=3),
            settled_at=BASE_TIME + timedelta(days=3),
        ),
    ]
    cards = [
        CharacterCardRecord(
            id="card_main",
            owner_account_id=player.id,
            series_id=series.id,
            name="Main Card",
            sheet={"secretNumber": 99},
            created_at=BASE_TIME,
            updated_at=BASE_TIME,
        ),
        CharacterCardRecord(
            id="card_other",
            owner_account_id=outsider.id,
            series_id=other_series.id,
            name="Other Card",
            sheet={"secretNumber": 77},
            created_at=BASE_TIME,
            updated_at=BASE_TIME,
        ),
    ]
    card_nodes = [
        _card_node("cnd_main_root", "card_main", "created", BASE_TIME),
        _card_node(
            "cnd_prior",
            "card_main",
            "settled",
            BASE_TIME + timedelta(days=5),
            parent_id="cnd_main_root",
            source_table_id="tbl_prior",
            experience=[{"summary": "prior card experience"}],
        ),
        _card_node(
            "cnd_later",
            "card_main",
            "settled",
            BASE_TIME + timedelta(days=12),
            parent_id="cnd_prior",
            source_table_id="tbl_later",
            experience=[{"summary": "later card experience"}],
        ),
        _card_node("cnd_other_root", "card_other", "created", BASE_TIME),
        _card_node(
            "cnd_other",
            "card_other",
            "settled",
            BASE_TIME + timedelta(days=3),
            parent_id="cnd_other_root",
            source_table_id="tbl_other",
            experience=[{"summary": CROSS_SERIES_CANARY}],
        ),
    ]
    proposals = [
        EvolutionProposalRecord(
            id="evp_adopted",
            table_id="tbl_prior",
            series_id=series.id,
            channel="overlay",
            payload={"summary": "adopted payload is not indexed directly"},
            status="adopted",
            adopted_resource_type="content_package_version",
            adopted_resource_id="cpv_overlay_adopted",
            decided_by_account_id=owner.id,
            created_at=BASE_TIME + timedelta(days=5),
            decided_at=BASE_TIME + timedelta(days=6),
        ),
        EvolutionProposalRecord(
            id="evp_pending",
            table_id="tbl_prior",
            series_id=series.id,
            channel="world",
            payload={"summary": PENDING_CANARY},
            status="pending",
            created_at=BASE_TIME + timedelta(days=5),
        ),
    ]
    decisions = [
        PlayTableSettlementDecisionRecord(
            id="std_prior",
            table_id="tbl_prior",
            requested_by_account_id=owner.id,
            status="completed",
            options=[],
            selected_kind="settled",
            selected_text="settle",
            narrative="prior ending memory",
            created_at=BASE_TIME + timedelta(days=5),
            expires_at=BASE_TIME + timedelta(days=6),
            completed_at=BASE_TIME + timedelta(days=5, hours=1),
        ),
        PlayTableSettlementDecisionRecord(
            id="std_current",
            table_id="tbl_current",
            requested_by_account_id=owner.id,
            status="completed",
            options=[],
            selected_kind="settled",
            selected_text="settle",
            narrative="current ending memory",
            created_at=BASE_TIME + timedelta(days=10),
            expires_at=BASE_TIME + timedelta(days=11),
            completed_at=BASE_TIME + timedelta(days=10, hours=2),
        ),
    ]
    with session_scope(engine) as session:
        session.add_all([owner, outsider, player])
    with session_scope(engine) as session:
        session.add_all([series, other_series])
    with session_scope(engine) as session:
        session.add_all([scenario, other_scenario])
        session.add_all([background, overlay, rules, other_background])
    with session_scope(engine) as session:
        session.add_all(versions)
        session.add_all(entries)
    with session_scope(engine) as session:
        session.add_all(bindings)
        session.add_all([canon[0], canon[2], canon[3]])
    with session_scope(engine) as session:
        session.add(canon[1])
    with session_scope(engine) as session:
        session.add_all(tables)
        session.add_all(cards)
    with session_scope(engine) as session:
        session.add_all(seats)
        session.add_all(settlements)
        session.add_all([card_nodes[0], card_nodes[3]])
        session.add_all(proposals)
        session.add_all(decisions)
    with session_scope(engine) as session:
        session.add_all([card_nodes[1], card_nodes[4]])
    with session_scope(engine) as session:
        session.add(card_nodes[2])


def test_author_scope_is_owner_only_and_pins_latest_non_rule_versions(tmp_path):
    engine = _engine(tmp_path)
    resolver = RetrievalScopeResolver(engine)

    scope = resolver.for_author("acct_owner", "ser_main")

    assert scope.content_version_refs == frozenset(
        {
            "scv_main_latest",
            "cpv_background_latest",
            "cpv_overlay_wrong_latest",
        }
    )
    assert "scv_main_old" not in scope.content_version_refs
    assert "cpv_rules" in scope.rule_version_refs
    with pytest.raises(RetrievalNotFound):
        resolver.for_author("acct_outsider", "ser_main")


def test_author_corpus_builds_an_authorized_candidate_set_before_search(tmp_path):
    engine = _engine(tmp_path)

    corpus = MemoryCorpusReader(engine).for_author("acct_owner", "ser_main")
    source_ids = {source.source_id for source in corpus.sources}

    assert "content:vce_scenario_latest" in source_ids
    assert "content:vce_background_latest" in source_ids
    assert "content:vce_overlay_wrong" in source_ids
    assert "canon:cnn_hidden" in source_ids
    assert "settlement:stl_prior" in source_ids
    assert "settlement:stl_later" in source_ids
    assert "card-node:cnd_prior" in source_ids
    assert "card-node:cnd_later" in source_ids
    assert "content:vce_scenario_old" not in source_ids
    assert "content:vce_rules" not in source_ids
    assert "content:vce_audit" not in source_ids
    assert "content:vce_other" not in source_ids
    assert "settlement:stl_other" not in source_ids
    assert "card-node:cnd_other" not in source_ids
    _assert_forbidden_canaries_absent(corpus.sources)


def test_run_scope_pins_opened_spectrum_and_prior_revealed_tables(tmp_path):
    engine = _engine(tmp_path)
    resolver = RetrievalScopeResolver(engine)

    scope = resolver.for_run("tbl_current")

    assert scope.table_id == "tbl_current"
    assert scope.series_id == "ser_main"
    assert scope.content_version_refs == frozenset(
        {
            "scv_main_latest",
            "cpv_background_latest",
            "cpv_overlay_adopted",
        }
    )
    assert scope.rule_version_refs == frozenset({"cpv_rules"})
    assert scope.canon_node_ids == ("cnn_root", "cnn_current")
    assert scope.prior_table_ids == frozenset({"tbl_prior"})


def test_run_series_corpus_excludes_unauthorized_rows_before_search(tmp_path):
    engine = _engine(tmp_path)

    corpus = MemoryCorpusReader(engine).for_run_series("tbl_current")
    source_ids = {source.source_id for source in corpus.sources}

    assert "content:vce_scenario_latest" in source_ids
    assert "content:vce_background_latest" in source_ids
    assert "content:vce_overlay_adopted" in source_ids
    assert "canon:cnn_root" in source_ids
    assert "canon:cnn_current" in source_ids
    assert "settlement:stl_prior" in source_ids
    assert "settlement-seat:stl_prior:seat_prior" in source_ids
    assert "card-node:cnd_prior" in source_ids
    assert "ending:std_prior" in source_ids
    assert "content:vce_overlay_wrong" not in source_ids
    assert "content:vce_rules" not in source_ids
    assert "content:vce_audit" not in source_ids
    assert "canon:cnn_hidden" not in source_ids
    assert "settlement:stl_later" not in source_ids
    assert "card-node:cnd_later" not in source_ids
    assert "content:vce_other" not in source_ids
    assert "settlement:stl_other" not in source_ids
    _assert_forbidden_canaries_absent(corpus.sources)


def test_run_table_corpus_uses_gm_trust_domain_without_safety_source(tmp_path):
    engine = _engine(tmp_path)

    corpus = MemoryCorpusReader(engine).for_run_table("tbl_current")
    source_ids = {source.source_id for source in corpus.sources}

    assert source_ids == {
        "departure:seat_current",
        "ending:std_current",
        "suspension:tbl_current",
    }
    assert {source.table_id for source in corpus.sources} == {"tbl_current"}
    assert SAFETY_CANARY not in json.dumps(
        [source.text for source in corpus.sources],
        ensure_ascii=False,
    )


def test_corpus_queries_do_not_read_forbidden_source_columns(tmp_path):
    engine = _engine(tmp_path)
    statements = []

    def capture_statement(_conn, _cursor, statement, _params, _context, _many):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", capture_statement)
    try:
        MemoryCorpusReader(engine).for_author("acct_owner", "ser_main")
        MemoryCorpusReader(engine).for_run_series("tbl_current")
        MemoryCorpusReader(engine).for_run_table("tbl_current")
    finally:
        event.remove(engine, "before_cursor_execute", capture_statement)

    selected_sql = "\n".join(
        statement.casefold()
        for statement in statements
        if statement.lstrip().casefold().startswith("select")
    )
    for forbidden_column in (
        "card_nodes.sheet",
        "character_cards.sheet",
        "content_entries.payload_blob",
        "content_entries.payload_json",
        "content_entries.payload_text",
        "evolution_proposals.payload",
        "play_table_seats.safety_notes",
    ):
        assert forbidden_column not in selected_sql


def _entry(entry_id: str, text: str) -> ContentEntryRecord:
    return ContentEntryRecord(
        id=entry_id,
        content_hash=entry_id,
        payload_kind="text",
        payload_text=text,
        search_text=text,
    )


def _binding(
    binding_id: str,
    version_ref: str,
    entry_id: str,
    *,
    audience: list[str] | None = None,
) -> VersionContentEntryRecord:
    return VersionContentEntryRecord(
        id=binding_id,
        version_ref=version_ref,
        document="memory",
        document_key=binding_id,
        entry_id=entry_id,
        document_role="scenario-memory",
        audience=audience or ["gm"],
        position=0,
    )


def _table(
    table_id: str,
    scenario_version_id: str,
    host_account_id: str,
    *,
    status: str,
    canon_node_id: str,
    created_at: datetime,
    suspension_summary: str | None = None,
) -> PlayTableRecord:
    return PlayTableRecord(
        id=table_id,
        group_id=f"group-{table_id}",
        scenario_version_id=scenario_version_id,
        canon_node_id=canon_node_id,
        host_account_id=host_account_id,
        status=status,
        suspension_summary=suspension_summary,
        deadline_at=created_at + timedelta(days=1),
        hard_deadline_at=created_at + timedelta(days=2),
        created_at=created_at,
        updated_at=created_at,
    )


def _card_node(
    node_id: str,
    card_id: str,
    kind: str,
    created_at: datetime,
    *,
    parent_id: str | None = None,
    source_table_id: str | None = None,
    experience: list | None = None,
) -> CardNodeRecord:
    return CardNodeRecord(
        id=node_id,
        card_id=card_id,
        parent_id=parent_id,
        sheet={},
        kind=kind,
        source_table_id=source_table_id,
        experience=experience or [],
        created_at=created_at,
    )


def _assert_forbidden_canaries_absent(sources) -> None:
    serialized = json.dumps(
        [
            {
                "text": source.text,
                "visibility": source.visibility_state,
                "entity": source.entity_ref,
            }
            for source in sources
        ],
        ensure_ascii=False,
        sort_keys=True,
    )
    for canary in (
        SAFETY_CANARY,
        RULE_CANARY,
        AUDIT_CANARY,
        PENDING_CANARY,
        CROSS_SERIES_CANARY,
    ):
        assert canary not in serialized
