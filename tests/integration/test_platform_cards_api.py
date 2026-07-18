from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

from trpg_service.config import Settings
from trpg_service.main import create_app
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import CharacterCardRecord

NOW = datetime(2036, 7, 1, tzinfo=UTC)


def _app(tmp_path: Path):
    app = create_app(
        settings=Settings(
            _env_file=None,
            model_provider="fake",
            trpg_db_url=f"sqlite:///{tmp_path / 'platform-cards.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            public_base_url="http://localhost:8000",
        )
    )
    app.state.platform_clock = lambda: NOW
    app.state.group_whitelist_store.add("93001")
    return app


def _provision(app, qq_user_id: str):
    result = app.state.account_service.provision(
        qq_user_id,
        now=NOW - timedelta(minutes=1),
    )
    assert result.initial_password is not None
    return result.account, result.initial_password


def _client(app, qq_user_id: str, password: str) -> TestClient:
    client = TestClient(app)
    response = client.post(
        "/platform/api/auth/login",
        json={"username": qq_user_id, "password": password},
    )
    assert response.status_code == 200
    return client


def _publish_target(app, author_id: str):
    series = app.state.library_service.create_series(
        author_id,
        name="Target Chronicle",
        now=NOW,
    )
    rules = app.state.library_service.create_content_package(
        author_id,
        name="Target Rules",
        kind="rule",
        overlay=False,
        series_id=series.id,
        now=NOW,
    )
    rule_v1 = app.state.library_service.publish_content_package_version(
        author_id,
        rules.id,
        artifact_id=None,
        migration_notes=None,
        now=NOW,
    )
    rule_v2 = app.state.library_service.publish_content_package_version(
        author_id,
        rules.id,
        artifact_id=None,
        migration_notes="A later rule version.",
        now=NOW + timedelta(minutes=1),
    )
    scenario = app.state.library_service.create_scenario(
        author_id,
        name="Visible Target",
        series_id=series.id,
        now=NOW,
    )
    scenario_v1 = app.state.library_service.publish_scenario_version(
        author_id,
        scenario.id,
        rule_stack=[rule_v1.id],
        background_stack=[],
        min_players=1,
        max_players=4,
        artifact_id=None,
        migration_notes=None,
        now=NOW,
    )
    scenario_v2 = app.state.library_service.publish_scenario_version(
        author_id,
        scenario.id,
        rule_stack=[rule_v2.id],
        background_stack=[],
        min_players=1,
        max_players=4,
        artifact_id=None,
        migration_notes="A later scenario version.",
        now=NOW + timedelta(minutes=2),
    )
    app.state.library_service.set_publish_level(
        author_id,
        "scenario",
        scenario.id,
        "public",
        now=NOW,
    )
    app.state.library_service.create_canon_node(
        author_id,
        series.id,
        parent_id=None,
        title="Openable Root",
        anchored_stack=[],
        accumulated_overlays=[],
        openable=True,
        now=NOW,
    )

    ruleless = app.state.library_service.create_scenario(
        author_id,
        name="Ruleless Target",
        series_id=series.id,
        now=NOW,
    )
    ruleless_version = app.state.library_service.publish_scenario_version(
        author_id,
        ruleless.id,
        rule_stack=[],
        background_stack=[],
        min_players=1,
        max_players=4,
        artifact_id=None,
        migration_notes=None,
        now=NOW,
    )
    app.state.library_service.set_publish_level(
        author_id,
        "scenario",
        ruleless.id,
        "public",
        now=NOW,
    )
    return {
        "series": series,
        "scenario": scenario,
        "scenario_v1": scenario_v1,
        "scenario_v2": scenario_v2,
        "rule_v1": rule_v1,
        "rule_v2": rule_v2,
        "ruleless": ruleless,
        "ruleless_version": ruleless_version,
    }


def _setup(tmp_path: Path):
    app = _app(tmp_path)
    author, _ = _provision(app, "94001")
    owner, owner_password = _provision(app, "94002")
    foreign, foreign_password = _provision(app, "94003")
    private_author, _ = _provision(app, "94004")
    target = _publish_target(app, author.id)

    invisible = app.state.library_service.create_scenario(
        private_author.id,
        name="Invisible Target",
        series_id=None,
        now=NOW,
    )
    invisible_version = app.state.library_service.publish_scenario_version(
        private_author.id,
        invisible.id,
        rule_stack=[],
        background_stack=[],
        min_players=1,
        max_players=4,
        artifact_id=None,
        migration_notes=None,
        now=NOW,
    )

    source = app.state.card_service.create_card(
        owner.id,
        series_id=None,
        name="Original Hero",
        sheet={"resolve": 3, "history": ["kept"]},
        rule_version_ref=None,
        source_scenario_version_id=None,
        now=NOW,
    )
    foreign_source = app.state.card_service.create_card(
        foreign.id,
        series_id=None,
        name="Foreign Hero",
        sheet={"resolve": 9},
        rule_version_ref=None,
        source_scenario_version_id=None,
        now=NOW,
    )
    table = app.state.table_service.open_table(
        owner.id,
        "93001",
        target["scenario"].share_code,
        now=NOW + timedelta(minutes=3),
    )
    source_root = app.state.card_node_store.tree_for_card(source.id)[0]
    app.state.card_node_store.create_child(
        card_id=source.id,
        parent_id=source_root.id,
        sheet={"resolve": 4, "history": ["kept", "chapter"]},
        rule_version_ref=None,
        kind="settled",
        source_table_id=table.id,
        experience=[{"summary": "Source history"}],
        now=NOW + timedelta(minutes=4),
    )
    snapshot = app.state.card_snapshot_store.create(
        card_id=source.id,
        table_id=table.id,
        sheet={"resolve": 4, "history": ["kept", "chapter"]},
        now=NOW + timedelta(minutes=5),
    )
    return {
        "app": app,
        "owner": owner,
        "owner_client": _client(app, owner.qq_user_id, owner_password),
        "foreign": foreign,
        "foreign_client": _client(app, foreign.qq_user_id, foreign_password),
        "source": source,
        "foreign_source": foreign_source,
        "table": table,
        "snapshot": snapshot,
        "invisible_version": invisible_version,
        **target,
    }


def _fork_payload(
    scenario_version_id: str,
    rule_version_ref: str | None,
    *,
    name: str = "Forked Hero",
    sheet: dict | None = None,
) -> dict:
    return {
        "targetScenarioVersionId": scenario_version_id,
        "targetRuleVersionRef": rule_version_ref,
        "name": name,
        "sheet": {"resolve": 5} if sheet is None else sheet,
    }


def _card_state(card) -> dict:
    return {
        "id": card.id,
        "owner_account_id": card.owner_account_id,
        "series_id": card.series_id,
        "name": card.name,
        "sheet": deepcopy(card.sheet),
        "rule_version_ref": card.rule_version_ref,
        "forked_from": card.forked_from,
        "experience_chapters": deepcopy(card.experience_chapters),
        "retired": card.retired,
        "created_at": card.created_at,
        "updated_at": card.updated_at,
    }


def _tree_state(nodes) -> list[dict]:
    return [
        {
            "id": node.id,
            "card_id": node.card_id,
            "parent_id": node.parent_id,
            "sheet": deepcopy(node.sheet),
            "rule_version_ref": node.rule_version_ref,
            "scenario_version_id": node.scenario_version_id,
            "kind": node.kind,
            "source_table_id": node.source_table_id,
            "experience": deepcopy(node.experience),
            "created_at": node.created_at,
        }
        for node in nodes
    ]


def test_list_returns_only_owner_cards_including_retired_lineage(tmp_path):
    setup = _setup(tmp_path)
    app = setup["app"]
    source = setup["source"]
    lineage = app.state.character_card_store.create(
        owner_account_id=setup["owner"].id,
        series_id=setup["series"].id,
        name="Existing Fork",
        sheet={"resolve": 4},
        rule_version_ref=setup["rule_v1"].id,
        forked_from=source.id,
        source_scenario_version_id=setup["scenario_v1"].id,
        now=NOW + timedelta(minutes=6),
    )
    with session_scope(app.state.engine) as session:
        session.execute(
            update(CharacterCardRecord)
            .where(CharacterCardRecord.id == source.id)
            .values(retired=True)
        )

    response = setup["owner_client"].get("/platform/api/cards")

    assert response.status_code == 200
    payload = response.json()
    assert [card["id"] for card in payload["cards"]] == [source.id, lineage.id]
    assert payload["cards"][0] == {
        "id": source.id,
        "name": "Original Hero",
        "sheet": {"resolve": 3, "history": ["kept"]},
        "seriesId": None,
        "ruleVersionRef": None,
        "forkedFrom": None,
        "retired": True,
    }
    assert payload["cards"][1]["forkedFrom"] == source.id
    assert setup["foreign_source"].id not in {card["id"] for card in payload["cards"]}


def test_owner_can_rename_and_retire_card_without_mutating_history(tmp_path):
    setup = _setup(tmp_path)
    app = setup["app"]
    source = setup["source"]
    tree_before = _tree_state(app.state.card_node_store.tree_for_card(source.id))
    snapshot_before = app.state.card_snapshot_store.get(setup["snapshot"].id)
    assert snapshot_before is not None
    snapshot_before = {
        "card_id": snapshot_before.card_id,
        "table_id": snapshot_before.table_id,
        "sheet": deepcopy(snapshot_before.sheet),
        "taken_at": snapshot_before.taken_at,
    }

    renamed = setup["owner_client"].patch(
        f"/platform/api/cards/{source.id}",
        json={"name": "  Renamed Hero  "},
    )
    assert renamed.status_code == 200
    assert renamed.json()["card"]["name"] == "Renamed Hero"

    retired = setup["owner_client"].patch(
        f"/platform/api/cards/{source.id}",
        json={"retired": True},
    )
    assert retired.status_code == 200
    assert retired.json()["card"]["retired"] is True
    assert source.id not in {card.id for card in app.state.card_service.usable_cards(setup["owner"].id, setup["table"].id)}
    assert source.id not in {item.card.id for item in app.state.card_service.usable_nodes(setup["owner"].id, setup["table"].id)}

    tree_after = _tree_state(app.state.card_node_store.tree_for_card(source.id))
    snapshot_after_record = app.state.card_snapshot_store.get(setup["snapshot"].id)
    assert snapshot_after_record is not None
    snapshot_after = {
        "card_id": snapshot_after_record.card_id,
        "table_id": snapshot_after_record.table_id,
        "sheet": deepcopy(snapshot_after_record.sheet),
        "taken_at": snapshot_after_record.taken_at,
    }
    assert tree_after == tree_before
    assert snapshot_after == snapshot_before

    restored = setup["owner_client"].patch(
        f"/platform/api/cards/{source.id}",
        json={"retired": False},
    )
    assert restored.status_code == 200
    assert restored.json()["card"]["retired"] is False


def test_card_metadata_update_hides_foreign_cards_and_rejects_unknown_fields(tmp_path):
    setup = _setup(tmp_path)

    foreign = setup["foreign_client"].patch(
        f"/platform/api/cards/{setup['source'].id}",
        json={"name": "Stolen"},
    )
    assert foreign.status_code == 404
    assert foreign.json() == {"detail": "not_found"}

    unknown = setup["owner_client"].patch(
        f"/platform/api/cards/{setup['source'].id}",
        json={"sheet": {"resolve": 99}},
    )
    assert unknown.status_code == 422


def test_card_detail_returns_read_only_sheet_lineage_and_experience(tmp_path):
    setup = _setup(tmp_path)
    app = setup["app"]
    source = setup["source"]
    root = app.state.card_node_store.tree_for_card(source.id)[0]
    child = app.state.card_node_store.create_child(
        card_id=source.id,
        parent_id=root.id,
        sheet={"resolve": 8, "trpgProvenance": {"kind": "created", "source": "pregen"}},
        rule_version_ref=None,
        kind="settled",
        source_table_id=setup["table"].id,
        experience=[{"summary": "The crossing changed them."}],
        now=NOW + timedelta(minutes=7),
    )
    with session_scope(app.state.engine) as session:
        session.execute(
            update(CharacterCardRecord)
            .where(CharacterCardRecord.id == source.id)
            .values(experience_chapters=[{"summary": "A remembered chapter", "tableId": setup["table"].id}])
        )

    response = setup["owner_client"].get(f"/platform/api/cards/{source.id}")

    assert response.status_code == 200
    payload = response.json()
    assert payload["card"]["id"] == source.id
    assert payload["card"]["sheet"] == source.sheet
    assert payload["experienceChapters"] == [{"summary": "A remembered chapter", "tableId": setup["table"].id}]
    node_ids = [node["id"] for node in payload["nodes"]]
    assert node_ids[0] == root.id
    assert child.id in node_ids
    detail_node = next(node for node in payload["nodes"] if node["id"] == child.id)
    assert detail_node == {
        "id": child.id,
        "cardId": source.id,
        "parentId": root.id,
        "kind": "settled",
        "sheet": child.sheet,
        "ruleVersionRef": None,
        "scenarioVersionId": None,
        "sourceTableId": setup["table"].id,
        "experience": child.experience,
        "childIds": [],
    }


def test_card_detail_hides_foreign_and_missing_cards(tmp_path):
    setup = _setup(tmp_path)

    assert setup["foreign_client"].get(f"/platform/api/cards/{setup['source'].id}").status_code == 404
    assert setup["owner_client"].get("/platform/api/cards/card_missing").status_code == 404


def test_card_library_requires_authentication(tmp_path):
    setup = _setup(tmp_path)
    client = TestClient(setup["app"])

    assert client.get("/platform/api/cards").status_code == 401
    response = client.post(
        f"/platform/api/cards/{setup['source'].id}/fork",
        json=_fork_payload(setup["scenario_v1"].id, setup["rule_v1"].id),
    )
    assert response.status_code == 401


def test_fork_uses_exact_visible_target_and_preserves_source_state(tmp_path):
    setup = _setup(tmp_path)
    app = setup["app"]
    source_id = setup["source"].id
    source_before = _card_state(app.state.character_card_store.get(source_id))
    tree_before = _tree_state(app.state.card_node_store.tree_for_card(source_id))
    snapshot_before = app.state.card_snapshot_store.get(setup["snapshot"].id)

    response = setup["owner_client"].post(
        f"/platform/api/cards/{source_id}/fork",
        json=_fork_payload(
            setup["scenario_v1"].id,
            setup["rule_v1"].id,
            name="  Forked Hero  ",
            sheet={"resolve": 5},
        ),
    )

    assert response.status_code == 201
    payload = response.json()
    assert payload["forkedFrom"] == source_id
    assert payload["card"] == {
        "id": payload["card"]["id"],
        "name": "Forked Hero",
        "sheet": {"resolve": 5},
        "seriesId": setup["series"].id,
        "ruleVersionRef": setup["rule_v1"].id,
        "forkedFrom": source_id,
        "retired": False,
    }
    fork = app.state.character_card_store.get(payload["card"]["id"])
    assert fork is not None
    assert fork.owner_account_id == setup["owner"].id
    assert fork.series_id == setup["scenario"].series_id
    assert fork.rule_version_ref == setup["rule_v1"].id
    fork_tree = app.state.card_node_store.tree_for_card(fork.id)
    assert len(fork_tree) == 1
    assert fork_tree[0].scenario_version_id == setup["scenario_v1"].id
    assert fork_tree[0].scenario_version_id != setup["scenario_v2"].id
    assert fork_tree[0].rule_version_ref == setup["rule_v1"].id
    assert fork_tree[0].sheet == {"resolve": 5}

    assert _card_state(app.state.character_card_store.get(source_id)) == source_before
    assert _tree_state(app.state.card_node_store.tree_for_card(source_id)) == tree_before
    snapshot_after = app.state.card_snapshot_store.get(setup["snapshot"].id)
    assert snapshot_after is not None and snapshot_before is not None
    assert snapshot_after.card_id == snapshot_before.card_id
    assert snapshot_after.table_id == snapshot_before.table_id
    assert snapshot_after.sheet == snapshot_before.sheet
    assert snapshot_after.taken_at == snapshot_before.taken_at


@pytest.mark.parametrize("source_key", ["missing", "foreign"])
def test_fork_hides_missing_and_foreign_sources(tmp_path, source_key):
    setup = _setup(tmp_path)
    source_id = (
        "card_missing"
        if source_key == "missing"
        else setup["foreign_source"].id
    )

    response = setup["owner_client"].post(
        f"/platform/api/cards/{source_id}/fork",
        json=_fork_payload(setup["scenario_v1"].id, setup["rule_v1"].id),
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "not_found"}


@pytest.mark.parametrize("target_key", ["missing", "invisible"])
def test_fork_hides_missing_and_invisible_target_versions(tmp_path, target_key):
    setup = _setup(tmp_path)
    target_version_id = (
        "scv_missing"
        if target_key == "missing"
        else setup["invisible_version"].id
    )

    response = setup["owner_client"].post(
        f"/platform/api/cards/{setup['source'].id}/fork",
        json=_fork_payload(target_version_id, None),
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "not_found"}


@pytest.mark.parametrize(
    ("target_key", "rule_key"),
    [
        ("scenario_v1", "rule_v2"),
        ("scenario_v1", None),
        ("ruleless_version", "rule_v1"),
    ],
)
def test_fork_rejects_rules_outside_the_exact_target_stack(
    tmp_path,
    target_key,
    rule_key,
):
    setup = _setup(tmp_path)
    rule_version_ref = setup[rule_key].id if rule_key is not None else None

    response = setup["owner_client"].post(
        f"/platform/api/cards/{setup['source'].id}/fork",
        json=_fork_payload(setup[target_key].id, rule_version_ref),
    )

    assert response.status_code == 400
    assert response.json() == {"detail": "card_fork_target_invalid"}


def test_fork_accepts_null_rule_for_an_exact_ruleless_version(tmp_path):
    setup = _setup(tmp_path)

    response = setup["owner_client"].post(
        f"/platform/api/cards/{setup['source'].id}/fork",
        json=_fork_payload(setup["ruleless_version"].id, None),
    )

    assert response.status_code == 201
    card = response.json()["card"]
    assert card["seriesId"] == setup["ruleless"].series_id
    assert card["ruleVersionRef"] is None
    root = setup["app"].state.card_node_store.tree_for_card(card["id"])[0]
    assert root.scenario_version_id == setup["ruleless_version"].id


def test_fork_rejects_client_supplied_series_context(tmp_path):
    setup = _setup(tmp_path)
    payload = _fork_payload(setup["scenario_v1"].id, setup["rule_v1"].id)
    payload["seriesId"] = None

    response = setup["owner_client"].post(
        f"/platform/api/cards/{setup['source'].id}/fork",
        json=payload,
    )

    assert response.status_code == 422


@pytest.mark.parametrize(
    ("alias", "snake_case"),
    [
        ("targetScenarioVersionId", "target_scenario_version_id"),
        ("targetRuleVersionRef", "target_rule_version_ref"),
    ],
)
def test_fork_rejects_snake_case_request_field_names(tmp_path, alias, snake_case):
    setup = _setup(tmp_path)
    payload = _fork_payload(setup["scenario_v1"].id, setup["rule_v1"].id)
    payload[snake_case] = payload.pop(alias)

    response = setup["owner_client"].post(
        f"/platform/api/cards/{setup['source'].id}/fork",
        json=payload,
    )

    assert response.status_code == 422
