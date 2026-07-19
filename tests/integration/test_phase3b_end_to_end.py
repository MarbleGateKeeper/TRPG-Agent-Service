import json
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from tests.support.library_versions import persist_rule_package_fixture
from tests.support.providers import FailingProvider, SequentialProvider
from trpg_service.adapters.napcat.dispatcher import DispatchResult
from trpg_service.ai.providers.base import ModelResponse, ModelToolCall
from trpg_service.config import Settings
from trpg_service.main import create_app

NOW = datetime(2049, 7, 15, 8, 0, tzinfo=UTC)
GROUP_ONE = "94001"
GROUP_TWO = "94002"


@dataclass
class FakeClock:
    now: datetime = NOW

    def __call__(self) -> datetime:
        return self.now


@dataclass
class FakeDispatcher:
    actions: list[dict] = field(default_factory=list)

    async def send_action(self, action: dict) -> DispatchResult:
        self.actions.append(action)
        return DispatchResult(True)


def _app(tmp_path: Path):
    app = create_app(
        Settings(
            _env_file=None,
            model_provider="fake",
            model_response_cache_enabled=False,
            trpg_db_url=f"sqlite:///{tmp_path / 'phase3b-e2e.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            public_base_url="http://localhost:8000/",
        )
    )
    clock = FakeClock()
    app.state.platform_clock = clock
    app.state.napcat_dispatcher = FakeDispatcher()
    app.state.table_run_service.validation_bridge = SimpleNamespace(
        validate=lambda _path, schema=None: SimpleNamespace(ok=True, returncode=0)
    )
    for group_id in (GROUP_ONE, GROUP_TWO):
        app.state.group_whitelist_store.add(group_id)
    return app, clock


def _provision_and_login(app, qq_user_id: str):
    provisioned = app.state.account_service.provision(
        qq_user_id,
        now=NOW - timedelta(minutes=1),
    )
    client = TestClient(app)
    response = client.post(
        "/platform/api/auth/login",
        json={"username": qq_user_id, "password": provisioned.initial_password},
    )
    assert response.status_code == 200
    return provisioned.account, client


def _publish_package(
    library,
    author_id: str,
    *,
    series_id: str,
    name: str,
    kind: str,
    overlay: bool,
    now: datetime,
    migration_notes: str | None = None,
    major_upgrade: bool = False,
    preserve_previous: bool = False,
):
    package = library.create_content_package(
        author_id,
        name=name,
        kind=kind,
        overlay=overlay,
        series_id=series_id,
        now=now,
    )
    version = library.publish_content_package_version(
        author_id,
        package.id,
        artifact_id=None,
        migration_notes=migration_notes,
        major_upgrade=major_upgrade,
        preserve_previous=preserve_previous,
        now=now,
    )
    return package, version


def _publish_base_world(app, author_id: str, *, min_players: int = 1):
    library = app.state.library_service
    series = library.create_series(author_id, name="Branching Chronicle", now=NOW)
    rules, rule_v1 = _publish_package(
        library,
        author_id,
        series_id=series.id,
        name="Branch Rules",
        kind="rule",
        overlay=False,
        now=NOW,
    )
    persist_rule_package_fixture(
        app.state.content_entry_service,
        rule_v1.id,
        package_id=rules.id,
        title=rules.name,
    )
    scenario = library.create_scenario(
        author_id,
        name="The Forked Road",
        series_id=series.id,
        now=NOW,
    )
    scenario_v1 = library.publish_scenario_version(
        author_id,
        scenario.id,
        rule_stack=[rule_v1.id],
        background_stack=[],
        min_players=min_players,
        max_players=4,
        artifact_id=None,
        migration_notes=None,
        now=NOW,
    )
    app.state.content_entry_service.persist_document(
        scenario_v1.id,
        "scenario",
        {"meta": {"scenarioId": scenario.id, "title": scenario.name}},
        audience_by_key={"meta": ["public"]},
    )
    library.create_canon_node(
        author_id,
        series.id,
        parent_id=None,
        title="Chronicle Root",
        anchored_stack=[],
        accumulated_overlays=[],
        openable=True,
        now=NOW,
    )
    library.set_publish_level(author_id, "scenario", scenario.id, "public", now=NOW)
    return {
        "series": series,
        "rules": rules,
        "rule_v1": rule_v1,
        "scenario": scenario,
        "scenario_v1": scenario_v1,
    }


def _open_and_accept(
    app,
    *,
    host,
    host_client: TestClient,
    player,
    player_client: TestClient,
    scenario,
    group_id: str,
):
    table = app.state.table_service.open_table(
        host.id,
        group_id,
        scenario.share_code,
        now=app.state.platform_clock(),
    )
    invited = host_client.post(
        f"/platform/api/tables/{table.id}/invite",
        json={"qqUserId": player.qq_user_id},
    )
    assert invited.status_code == 201
    accepted = player_client.post(
        f"/platform/api/tables/{table.id}/respond",
        json={"accept": True},
    )
    assert accepted.status_code == 200
    return table


def _create_assigned_card(
    client: TestClient,
    table_id: str,
    *,
    name: str,
    sheet: dict,
    rule_version_ref: str | None,
) -> dict:
    response = client.post(
        f"/platform/api/tables/{table_id}/cards",
        json={
            "name": name,
            "sheet": sheet,
            "ruleVersionRef": rule_version_ref,
        },
    )
    assert response.status_code == 201
    return response.json()


def _persist_document(
    app,
    version_id: str,
    document: str,
    payload,
    *,
    audience: str = "service",
    document_role: str | None = None,
) -> None:
    audience_by_key = (
        {key: [audience] for key in payload}
        if isinstance(payload, dict)
        else {"$": [audience]}
    )
    app.state.content_entry_service.persist_document(
        version_id,
        document,
        payload,
        audience_by_key=audience_by_key,
        document_role=document_role,
    )


def _install_card_provider(app, provider) -> None:
    assist = replace(app.state.card_assist_service, provider=provider)
    app.state.card_assist_service = assist
    app.state.card_service = replace(app.state.card_service, fitness_checker=assist)


def _assert_anonymous_safety(payload: dict, *identifiers: str) -> None:
    assert set(payload) == {"items", "entries"}
    assert payload["items"] == payload["entries"]
    forbidden_key_parts = ("seat", "account", "player", "qq", "user")
    assert all(
        not any(part in key.casefold() for part in forbidden_key_parts)
        for key in payload
    )
    encoded = json.dumps(payload, ensure_ascii=False)
    assert all(identifier not in encoded for identifier in identifiers)


def test_phase3b_safety_assist_fitness_branching_and_snapshot_isolation(tmp_path: Path):
    app, clock = _app(tmp_path)
    author, _ = _provision_and_login(app, "95001")
    host, host_client = _provision_and_login(app, "95002")
    player, player_client = _provision_and_login(app, "95003")
    world = _publish_base_world(app, author.id)
    table = _open_and_accept(
        app,
        host=host,
        host_client=host_client,
        player=player,
        player_client=player_client,
        scenario=world["scenario"],
        group_id=GROUP_ONE,
    )
    host_seat = app.state.play_table_seat_store.get_by_player(table.id, host.id)
    player_seat = app.state.play_table_seat_store.get_by_player(table.id, player.id)

    host_notes = "No eye injuries\nFade torture"
    player_notes = "Fade torture\nNo spiders"
    assert host_client.post(
        f"/platform/api/tables/{table.id}/safety",
        json={"text": host_notes},
    ).status_code == 200
    assert player_client.post(
        f"/platform/api/tables/{table.id}/safety",
        json={"text": player_notes},
    ).status_code == 200
    assert host_client.get(f"/platform/api/tables/{table.id}/safety").json()["text"] == host_notes
    assert (
        player_client.get(f"/platform/api/tables/{table.id}/safety").json()["text"]
        == player_notes
    )
    console_text = host_client.get(f"/platform/api/tables/{table.id}/console").text
    assert host_notes not in console_text
    assert player_notes not in console_text
    merged = host_client.get(f"/platform/api/tables/{table.id}/safety-merged")
    assert merged.status_code == 200
    assert merged.json()["items"] == ["Fade torture", "No eye injuries", "No spiders"]
    _assert_anonymous_safety(
        merged.json(),
        host.id,
        player.id,
        host.qq_user_id,
        player.qq_user_id,
        host_seat.id,
        player_seat.id,
    )

    _persist_document(
        app,
        table.scenario_version_id,
        "scenario/public.json",
        {
            "lore": "PUBLIC_LORE_CANARY " + "ordinary public lore " * 500,
            "hardConstraints": ["HARD_CONSTRAINT_CANARY"],
            "playerSetup": {"prompt": "PLAYER_SETUP_CANARY"},
        },
        audience="public",
    )
    _persist_document(
        app,
        table.scenario_version_id,
        "scenario/gm.json",
        {"secret": "GM_ONLY_CANARY"},
        audience="gm",
    )
    draft = {"name": "Mara", "resolve": 4, "motive": "Protect the crossing"}
    provider = SequentialProvider(
        responses_by_purpose={
            "card-assist": [
                "Start with a duty that can be tested.",
                ModelResponse(
                    text="Draft saved.",
                    tool_calls=[
                        ModelToolCall(
                            id="save-draft",
                            name="save_card_draft",
                            arguments={"sheet": draft},
                        )
                    ],
                ),
                json.dumps({"fit": False, "issues": ["Conflicts with the public gate."]}),
                json.dumps({"fit": False, "issues": ["Revision still conflicts."]}),
                json.dumps({"fit": True, "issues": []}),
            ]
        }
    )
    _install_card_provider(app, provider)

    first_assist = player_client.post(
        f"/platform/api/tables/{table.id}/card-assist",
        json={"text": "Help me choose a motive."},
    )
    second_assist = player_client.post(
        f"/platform/api/tables/{table.id}/card-assist",
        json={"text": "Save a complete grounded draft."},
    )
    assert first_assist.status_code == 200
    assert first_assist.json()["text"] == "Start with a duty that can be tested."
    assert second_assist.status_code == 200
    assert second_assist.json()["cardDraft"] == draft
    history = player_client.get(f"/platform/api/tables/{table.id}/card-assist").json()
    assert [message["role"] for message in history["messages"]] == [
        "user",
        "assistant",
        "user",
        "assistant",
    ]
    assert [message["text"] for message in history["messages"]] == [
        "Help me choose a motive.",
        "Start with a duty that can be tested.",
        "Save a complete grounded draft.",
        "Draft saved.",
    ]
    assert history["cardDraft"] == draft
    assert [request.purpose for request in provider.requests[:2]] == [
        "card-assist",
        "card-assist",
    ]
    for request in provider.requests[:2]:
        encoded_request = json.dumps(request.messages)
        assert "PUBLIC_LORE_CANARY" in encoded_request
        assert "GM_ONLY_CANARY" not in encoded_request

    created = _create_assigned_card(
        player_client,
        table.id,
        name="Mara",
        sheet=history["cardDraft"],
        rule_version_ref=world["rule_v1"].id,
    )
    player_card_id = created["card"]["id"]
    root = app.state.card_node_store.tree_for_card(player_card_id)[0]
    assert root.kind == "created"
    assert root.parent_id is None
    assert root.experience == []
    assert len(app.state.card_node_store.tree_for_card(player_card_id)) == 1

    blocked = player_client.post(
        f"/platform/api/tables/{table.id}/ready",
        json={"ready": True},
    )
    assert blocked.status_code == 400
    assert blocked.json()["detail"] == {
        "reason": "card_unfit",
        "issues": ["Conflicts with the public gate."],
    }
    assert [request.purpose for request in provider.requests] == [
        "card-assist",
        "card-assist",
        "card-assist",
    ]
    fitness_request = provider.requests[2]
    assert fitness_request.response_format == {"type": "json_object"}
    encoded_fitness_request = json.dumps(fitness_request.messages)
    assert "HARD_CONSTRAINT_CANARY" in encoded_fitness_request
    assert "PLAYER_SETUP_CANARY" in encoded_fitness_request
    assert "GM_ONLY_CANARY" not in encoded_fitness_request
    current_seat = app.state.play_table_seat_store.get_by_player(table.id, player.id)
    first_revision = current_seat.working_revision
    assert host_client.post(
        f"/platform/api/tables/{table.id}/override-fitness",
        json={"seatId": current_seat.id, "expectedRevision": first_revision},
    ).status_code == 200
    assert player_client.post(
        f"/platform/api/tables/{table.id}/ready",
        json={"ready": True},
    ).status_code == 200
    assert player_client.post(
        f"/platform/api/tables/{table.id}/ready",
        json={"ready": False},
    ).status_code == 200
    assert len(app.state.card_node_store.tree_for_card(player_card_id)) == 1

    edited_sheet = {**draft, "resolve": 5}
    edited = player_client.post(
        f"/platform/api/tables/{table.id}/working-copy",
        json={"sheet": edited_sheet, "expectedRevision": first_revision},
    )
    assert edited.status_code == 200
    second_revision = edited.json()["workingCopy"]["revision"]
    assert second_revision == first_revision + 1
    assert len(app.state.card_node_store.tree_for_card(player_card_id)) == 1
    blocked_again = player_client.post(
        f"/platform/api/tables/{table.id}/ready",
        json={"ready": True},
    )
    assert blocked_again.status_code == 400
    assert blocked_again.json()["detail"]["issues"] == ["Revision still conflicts."]
    assert host_client.post(
        f"/platform/api/tables/{table.id}/override-fitness",
        json={"seatId": current_seat.id, "expectedRevision": second_revision},
    ).status_code == 200
    assert player_client.post(
        f"/platform/api/tables/{table.id}/ready",
        json={"ready": True},
    ).status_code == 200

    _create_assigned_card(
        host_client,
        table.id,
        name="Guide",
        sheet={"resolve": 3},
        rule_version_ref=world["rule_v1"].id,
    )
    assert host_client.post(
        f"/platform/api/tables/{table.id}/ready",
        json={"ready": True},
    ).status_code == 200
    started = host_client.post(f"/platform/api/tables/{table.id}/start")
    assert started.status_code == 200
    assert started.json()["status"] == "active"
    first_snapshots = deepcopy(started.json()["snapshots"])
    player_snapshot = next(
        item for item in first_snapshots if item["cardId"] == player_card_id
    )
    assert player_snapshot["sheet"] == edited_sheet

    first_running_seat = app.state.play_table_seat_store.get_by_player(table.id, player.id)
    first_terminal = app.state.card_service.settle_card_node(
        first_running_seat,
        "settled",
        [{"summary": "Closed the first crossing."}],
        now=clock.now + timedelta(minutes=1),
    )
    assert first_terminal.parent_id == root.id
    assert first_terminal.kind == "settled"
    assert first_terminal.experience == [{"summary": "Closed the first crossing."}]

    clock.now += timedelta(hours=1)
    second_table = _open_and_accept(
        app,
        host=host,
        host_client=host_client,
        player=player,
        player_client=player_client,
        scenario=world["scenario"],
        group_id=GROUP_TWO,
    )
    configured = host_client.post(
        f"/platform/api/tables/{second_table.id}/config",
        json={"hostPlays": False},
    )
    assert configured.status_code == 200
    usable = player_client.get(
        f"/platform/api/tables/{second_table.id}/usable-nodes"
    )
    assert usable.status_code == 200
    root_payload = next(node for node in usable.json()["nodes"] if node["id"] == root.id)
    assert root_payload["isLeaf"] is False
    entered = player_client.post(
        f"/platform/api/tables/{second_table.id}/enter-with-node",
        json={"nodeId": root.id},
    )
    assert entered.status_code == 200
    assert entered.json()["workingCopy"]["sourceNodeId"] == root.id
    branch_sheet = {**draft, "resolve": 7}
    branch_edit = player_client.post(
        f"/platform/api/tables/{second_table.id}/working-copy",
        json={
            "sheet": branch_sheet,
            "expectedRevision": entered.json()["workingCopy"]["revision"],
        },
    )
    assert branch_edit.status_code == 200
    assert [node.id for node in app.state.card_node_store.tree_for_card(player_card_id)] == [
        root.id,
        first_terminal.id,
    ]

    failing_provider = FailingProvider(RuntimeError("offline"))
    _install_card_provider(app, failing_provider)
    fail_open = player_client.post(
        f"/platform/api/tables/{second_table.id}/ready",
        json={"ready": True},
    )
    assert fail_open.status_code == 200
    failure_audits = [
        audit
        for audit in app.state.play_table_audit_store.list_for_table(second_table.id)
        if audit.kind == "card_fitness_check_failed"
    ]
    assert len(failure_audits) == 1
    assert failure_audits[0].payload == {
        "reason": "provider_failure",
        "workingRevision": branch_edit.json()["workingCopy"]["revision"],
    }
    second_started = host_client.post(f"/platform/api/tables/{second_table.id}/start")
    assert second_started.status_code == 200
    assert second_started.json()["snapshots"][0]["sheet"] == branch_sheet
    assert host_client.post(f"/platform/api/tables/{second_table.id}/start").status_code == 409
    stored_first_snapshots = [
        {
            "id": snapshot.id,
            "cardId": snapshot.card_id,
            "tableId": snapshot.table_id,
            "sheet": snapshot.sheet,
            "takenAt": snapshot.taken_at.isoformat(),
        }
        for snapshot in app.state.card_snapshot_store.list_for_table(table.id)
    ]
    assert sorted(stored_first_snapshots, key=lambda item: item["id"]) == sorted(
        first_snapshots,
        key=lambda item: item["id"],
    )

    second_running_seat = app.state.play_table_seat_store.get_by_player(
        second_table.id,
        player.id,
    )
    second_terminal = app.state.card_service.settle_card_node(
        second_running_seat,
        "departed",
        [{"summary": "Chose the other road."}],
        now=clock.now + timedelta(minutes=1),
    )
    assert second_terminal.parent_id == root.id
    assert second_terminal.kind == "departed"
    assert second_terminal.experience == [{"summary": "Chose the other road."}]
    assert [node.id for node in app.state.card_node_store.children_of(root.id)] == [
        first_terminal.id,
        second_terminal.id,
    ]


def _card_state(card) -> dict:
    return {
        "id": card.id,
        "name": card.name,
        "sheet": deepcopy(card.sheet),
        "seriesId": card.series_id,
        "ruleVersionRef": card.rule_version_ref,
        "forkedFrom": card.forked_from,
        "retired": card.retired,
    }


def _node_state(node) -> dict:
    return {
        "id": node.id,
        "cardId": node.card_id,
        "parentId": node.parent_id,
        "sheet": deepcopy(node.sheet),
        "ruleVersionRef": node.rule_version_ref,
        "scenarioVersionId": node.scenario_version_id,
        "kind": node.kind,
        "sourceTableId": node.source_table_id,
        "experience": deepcopy(node.experience),
    }


def _package_spectrum(version, package) -> dict:
    return {
        "id": version.id,
        "packageId": package.id,
        "name": package.name,
        "version": version.version,
        "majorUpgrade": version.major_upgrade,
        "preservePrevious": version.preserve_previous,
    }


def _assert_complete_spectrum(actual: dict, expected: dict) -> None:
    assert actual == expected
    assert [
        (
            item["id"],
            item["name"],
            item["version"],
            item["majorUpgrade"],
            item["preservePrevious"],
        )
        for item in actual["ruleStack"]
    ] == [
        (
            item["id"],
            item["name"],
            item["version"],
            item["majorUpgrade"],
            item["preservePrevious"],
        )
        for item in expected["ruleStack"]
    ]
    assert [
        (
            item["id"],
            item["name"],
            item["version"],
            item["majorUpgrade"],
            item["preservePrevious"],
        )
        for item in actual["backgroundStack"]
    ] == [
        (
            item["id"],
            item["name"],
            item["version"],
            item["majorUpgrade"],
            item["preservePrevious"],
        )
        for item in expected["backgroundStack"]
    ]


def test_phase3b_migration_cas_major_fork_lineage_and_version_spectrum(tmp_path: Path):
    app, clock = _app(tmp_path)
    author, author_client = _provision_and_login(app, "95101")
    host, host_client = _provision_and_login(app, "95102")
    world = _publish_base_world(app, author.id, min_players=1)
    source_table = app.state.table_service.open_table(
        host.id,
        GROUP_ONE,
        world["scenario"].share_code,
        now=clock.now,
    )
    created = _create_assigned_card(
        host_client,
        source_table.id,
        name="Versioned Hero",
        sheet={"resolve": 2, "edition": "v1"},
        rule_version_ref=world["rule_v1"].id,
    )
    card_id = created["card"]["id"]
    original_root = app.state.card_node_store.tree_for_card(card_id)[0]
    assert original_root.scenario_version_id == world["scenario_v1"].id

    library = app.state.library_service
    clock.now += timedelta(minutes=1)
    rule_v2 = library.publish_content_package_version(
        author.id,
        world["rules"].id,
        artifact_id=None,
        migration_notes="Rebuild defenses for v2.",
        major_upgrade=True,
        preserve_previous=True,
        now=clock.now,
    )
    clock.now += timedelta(minutes=1)
    rule_v3 = library.publish_content_package_version(
        author.id,
        world["rules"].id,
        artifact_id=None,
        migration_notes="Rename resolve to focus for v3.",
        now=clock.now,
    )
    for rule_version in (rule_v2, rule_v3):
        persist_rule_package_fixture(
            app.state.content_entry_service,
            rule_version.id,
            package_id=world["rules"].id,
            title=world["rules"].name,
        )
    base_background, base_background_v1 = _publish_package(
        library,
        author.id,
        series_id=world["series"].id,
        name="Harbor Base",
        kind="background",
        overlay=False,
        now=clock.now,
    )
    storm_overlay, storm_overlay_v1 = _publish_package(
        library,
        author.id,
        series_id=world["series"].id,
        name="Storm Overlay",
        kind="background",
        overlay=True,
        now=clock.now,
        migration_notes="Keep the storm scars.",
        major_upgrade=True,
        preserve_previous=False,
    )
    clock.now += timedelta(minutes=1)
    scenario_v2 = library.publish_scenario_version(
        author.id,
        world["scenario"].id,
        rule_stack=[rule_v2.id, rule_v3.id],
        background_stack=[storm_overlay_v1.id, base_background_v1.id],
        min_players=1,
        max_players=4,
        artifact_id=None,
        migration_notes="Adopt the v2-v3 rules spectrum.",
        major_upgrade=True,
        preserve_previous=True,
        now=clock.now,
    )
    app.state.content_entry_service.persist_document(
        scenario_v2.id,
        "scenario",
        {"meta": {"scenarioId": world["scenario"].id, "title": world["scenario"].name}},
        audience_by_key={"meta": ["public"]},
    )
    upgraded_table = app.state.table_service.open_table(
        host.id,
        GROUP_TWO,
        world["scenario"].share_code,
        now=clock.now + timedelta(minutes=1),
    )
    expected_v1_spectrum = {
        "scenarioVersion": {
            "id": world["scenario_v1"].id,
            "version": world["scenario_v1"].version,
            "migrationNotes": None,
            "majorUpgrade": False,
            "preservePrevious": False,
        },
        "ruleStack": [_package_spectrum(world["rule_v1"], world["rules"])],
        "backgroundStack": [],
    }
    expected_spectrum = {
        "scenarioVersion": {
            "id": scenario_v2.id,
            "version": scenario_v2.version,
            "migrationNotes": "Adopt the v2-v3 rules spectrum.",
            "majorUpgrade": True,
            "preservePrevious": True,
        },
        "ruleStack": [
            _package_spectrum(rule_v2, world["rules"]),
            _package_spectrum(rule_v3, world["rules"]),
        ],
        "backgroundStack": [
            _package_spectrum(storm_overlay_v1, storm_overlay),
            _package_spectrum(base_background_v1, base_background),
        ],
    }
    preparation = host_client.get(
        f"/platform/api/tables/{upgraded_table.id}/preparation"
    )
    assert preparation.status_code == 200
    assert preparation.json()["usableCards"] == []
    usable_root = next(
        node
        for node in preparation.json()["usableNodes"]
        if node["id"] == original_root.id
    )
    assert usable_root["needsAdaptation"] is True
    assert usable_root["scenarioVersionId"] == world["scenario_v1"].id
    _assert_complete_spectrum(usable_root["versionSpectrum"], expected_v1_spectrum)
    assert usable_root["versionSpectrum"] != preparation.json()["table"]["versionSpectrum"]
    assert usable_root["ruleVersion"] == _package_spectrum(
        world["rule_v1"],
        world["rules"],
    )
    entered = host_client.post(
        f"/platform/api/tables/{upgraded_table.id}/enter-with-node",
        json={"nodeId": original_root.id},
    )
    assert entered.status_code == 200
    revision = entered.json()["workingCopy"]["revision"]

    options = host_client.get(
        f"/platform/api/tables/{upgraded_table.id}/upgrade-options",
        params={"targetVersionId": rule_v3.id},
    )
    assert options.status_code == 200
    assert options.json()["migrationChain"] == {
        "crossPackage": False,
        "steps": [
            {"version": 2, "migrationNotes": "Rebuild defenses for v2."},
            {"version": 3, "migrationNotes": "Rename resolve to focus for v3."},
        ],
    }
    assert [
        option["targetVersion"]["id"] for option in options.json()["options"]
    ] == [rule_v2.id, rule_v3.id]

    missing_revision_requests = [
        (
            "working-copy",
            {"sheet": {"resolve": 3}},
        ),
        (
            "adapt",
            {"sheet": {"resolve": 3}, "targetVersionId": rule_v2.id},
        ),
        (
            "upgrade-card",
            {
                "cardId": card_id,
                "sheet": {"resolve": 3},
                "targetVersionId": rule_v2.id,
            },
        ),
    ]
    for endpoint, payload in missing_revision_requests:
        response = host_client.post(
            f"/platform/api/tables/{upgraded_table.id}/{endpoint}",
            json=payload,
        )
        assert response.status_code == 422
    stale_working_copy = host_client.post(
        f"/platform/api/tables/{upgraded_table.id}/working-copy",
        json={"sheet": {"resolve": 3}, "expectedRevision": revision - 1},
    )
    assert stale_working_copy.status_code == 400
    assert stale_working_copy.json() == {"detail": "card_working_copy_context_changed"}

    other_card = app.state.card_service.create_card(
        host.id,
        series_id=world["series"].id,
        name="Wrong Identity",
        sheet={"resolve": 9},
        rule_version_ref=world["rule_v1"].id,
        now=clock.now,
    )
    wrong_identity = host_client.post(
        f"/platform/api/tables/{upgraded_table.id}/upgrade-card",
        json={
            "cardId": other_card.id,
            "sheet": {"resolve": 4},
            "targetVersionId": rule_v2.id,
            "expectedRevision": revision,
        },
    )
    assert wrong_identity.status_code == 400
    assert wrong_identity.json() == {"detail": "card_not_usable"}

    unpinned_v4 = library.publish_content_package_version(
        author.id,
        world["rules"].id,
        artifact_id=None,
        migration_notes="Not pinned to this table.",
        now=clock.now + timedelta(minutes=2),
    )
    unpinned = host_client.post(
        f"/platform/api/tables/{upgraded_table.id}/adapt",
        json={
            "sheet": {"resolve": 4},
            "targetVersionId": unpinned_v4.id,
            "expectedRevision": revision,
        },
    )
    assert unpinned.status_code == 400
    assert unpinned.json() == {"detail": "card_upgrade_target_invalid"}

    v2_options = host_client.get(
        f"/platform/api/tables/{upgraded_table.id}/upgrade-options",
        params={"targetVersionId": rule_v2.id},
    )
    assert v2_options.status_code == 200
    assert v2_options.json()["targetVersion"] == _package_spectrum(
        rule_v2,
        world["rules"],
    )
    assert v2_options.json()["migrationChain"] == {
        "crossPackage": False,
        "steps": [
            {"version": 2, "migrationNotes": "Rebuild defenses for v2."},
        ],
    }
    proposed_v2_sheet = {
        "resolve": 4,
        "edition": "v2",
        "proposal": "assistant",
    }
    adaptation_provider = SequentialProvider(
        responses_by_purpose={
            "card-assist": [
                ModelResponse(
                    text="The v2 migration draft is ready.",
                    tool_calls=[
                        ModelToolCall(
                            id="save-v2-adaptation",
                            name="save_card_draft",
                            arguments={"sheet": proposed_v2_sheet},
                        )
                    ],
                )
            ]
        }
    )
    _install_card_provider(app, adaptation_provider)
    proposed = host_client.post(
        f"/platform/api/tables/{upgraded_table.id}/card-assist",
        json={
            "text": "Propose the pinned v2 migration.",
            "targetVersionId": rule_v2.id,
            "expectedRevision": revision,
        },
    )
    assert proposed.status_code == 200
    assert proposed.json()["text"] == "The v2 migration draft is ready."
    assert proposed.json()["cardDraft"] == proposed_v2_sheet
    [adaptation_request] = adaptation_provider.requests
    assert adaptation_request.purpose == "card-assist"
    assert adaptation_request.metadata["tableId"] == upgraded_table.id
    assert adaptation_request.metadata["targetVersionId"] == rule_v2.id
    assert adaptation_request.metadata["expectedRevision"] == revision
    system_context = adaptation_request.messages[0]["content"]
    targeted_context = system_context.split(
        "Targeted adaptation context (server-derived):\n",
        1,
    )[1]
    assert f"Target version ID: {rule_v2.id}" in targeted_context
    assert f"Target package ID: {world['rules'].id}" in targeted_context
    assert "Target package name: Branch Rules" in targeted_context
    assert "Target package version: 2" in targeted_context
    assert "Migration steps (current, target]:" in targeted_context
    assert "- v2: Rebuild defenses for v2." in targeted_context
    assert "- v1:" not in targeted_context
    assert "Rename resolve to focus for v3." not in targeted_context
    proposed_working_copy = host_client.get(
        f"/platform/api/tables/{upgraded_table.id}/working-copy"
    )
    assert proposed_working_copy.status_code == 200
    assert proposed_working_copy.json()["workingCopy"]["sheet"] == proposed_v2_sheet
    proposal_revision = proposed_working_copy.json()["workingCopy"]["revision"]
    assert proposal_revision == revision + 1

    source_card_before = _card_state(app.state.character_card_store.get(card_id))
    source_root_before = _node_state(app.state.card_node_store.get(original_root.id))
    major_adapt = host_client.post(
        f"/platform/api/tables/{upgraded_table.id}/adapt",
        json={
            "sheet": proposed.json()["cardDraft"],
            "targetVersionId": rule_v2.id,
            "expectedRevision": proposal_revision,
        },
    )
    assert major_adapt.status_code == 200, major_adapt.json()
    major_working_copy = major_adapt.json()["workingCopy"]
    assert major_working_copy["ruleVersionRef"] == rule_v2.id
    assert major_working_copy["sourceNode"]["kind"] == "major-fork"
    assert major_working_copy["sourceNode"]["scenarioVersionId"] == scenario_v2.id
    _assert_complete_spectrum(
        major_working_copy["sourceNode"]["versionSpectrum"],
        expected_spectrum,
    )
    assert major_working_copy["sourceNode"]["ruleVersion"] == _package_spectrum(
        rule_v2,
        world["rules"],
    )
    major_node = app.state.card_node_store.get(major_working_copy["sourceNodeId"])
    assert major_node.parent_id == original_root.id
    assert major_node.kind == "major-fork"
    assert major_node.scenario_version_id == scenario_v2.id
    assert major_node.experience == []
    assert _node_state(app.state.card_node_store.get(original_root.id)) == source_root_before
    assert _card_state(app.state.character_card_store.get(card_id)) == source_card_before
    assert [node.id for node in app.state.card_node_store.tree_for_card(card_id)] == [
        original_root.id,
        major_node.id,
    ]

    stale_adapt = host_client.post(
        f"/platform/api/tables/{upgraded_table.id}/adapt",
        json={
            "sheet": {"focus": 5, "edition": "v3"},
            "targetVersionId": rule_v3.id,
            "expectedRevision": revision,
        },
    )
    assert stale_adapt.status_code == 400
    assert stale_adapt.json() == {"detail": "card_adaptation_context_changed"}
    upgraded = host_client.post(
        f"/platform/api/tables/{upgraded_table.id}/upgrade-card",
        json={
            "cardId": card_id,
            "sheet": {"focus": 5, "edition": "v3"},
            "targetVersionId": rule_v3.id,
            "expectedRevision": major_working_copy["revision"],
        },
    )
    assert upgraded.status_code == 200
    assert upgraded.json()["workingCopy"]["ruleVersionRef"] == rule_v3.id
    assert upgraded.json()["workingCopy"]["sourceNodeId"] == major_node.id
    assert upgraded.json()["workingCopy"]["sourceNode"]["ruleVersion"] == _package_spectrum(
        rule_v2,
        world["rules"],
    )
    assert upgraded.json()["migrationChain"] == {
        "crossPackage": False,
        "steps": [
            {"version": 3, "migrationNotes": "Rename resolve to focus for v3."},
        ],
    }
    assert len(app.state.card_node_store.tree_for_card(card_id)) == 2

    fitness_provider = SequentialProvider(
        responses_by_purpose={
            "card-assist": [json.dumps({"fit": True, "issues": []})],
        }
    )
    _install_card_provider(app, fitness_provider)
    ready_after_upgrade = host_client.post(
        f"/platform/api/tables/{upgraded_table.id}/ready",
        json={"ready": True},
    )
    assert ready_after_upgrade.status_code == 200
    assert [request.purpose for request in fitness_provider.requests] == ["card-assist"]
    assert fitness_provider.requests[0].response_format == {"type": "json_object"}

    target_series = library.create_series(
        author.id,
        name="Parallel Chronicle",
        now=clock.now + timedelta(minutes=3),
    )
    source_before_fork = _card_state(app.state.character_card_store.get(card_id))
    source_tree_before_fork = [
        _node_state(node) for node in app.state.card_node_store.tree_for_card(card_id)
    ]
    forked = host_client.post(
        f"/platform/api/tables/{upgraded_table.id}/fork-card",
        json={
            "sourceCardId": card_id,
            "seriesId": target_series.id,
            "ruleVersionRef": rule_v3.id,
            "name": "Versioned Hero Recast",
            "sheet": {"focus": 6, "edition": "fork"},
        },
    )
    assert forked.status_code == 201
    forked_card = forked.json()["card"]
    assert forked.json()["forkedFrom"] == card_id
    assert forked_card["forkedFrom"] == card_id
    assert forked_card["seriesId"] == target_series.id
    assert _card_state(app.state.character_card_store.get(card_id)) == source_before_fork
    assert [
        _node_state(node) for node in app.state.card_node_store.tree_for_card(card_id)
    ] == source_tree_before_fork
    fork_tree = app.state.card_node_store.tree_for_card(forked_card["id"])
    assert len(fork_tree) == 1
    assert fork_tree[0].kind == "created"
    assert fork_tree[0].sheet == {"focus": 6, "edition": "fork"}
    assert fork_tree[0].scenario_version_id == scenario_v2.id
    refreshed_preparation = host_client.get(
        f"/platform/api/tables/{upgraded_table.id}/preparation"
    )
    console = host_client.get(f"/platform/api/tables/{upgraded_table.id}/console")
    public_library = host_client.get(
        f"/platform/api/library/scenarios/{world['scenario'].id}"
    )
    assert refreshed_preparation.status_code == 200
    assert console.status_code == 200
    assert public_library.status_code == 200
    _assert_complete_spectrum(
        refreshed_preparation.json()["table"]["versionSpectrum"],
        expected_spectrum,
    )
    _assert_complete_spectrum(
        console.json()["table"]["versionSpectrum"],
        expected_spectrum,
    )
    public_scenario_version = next(
        item
        for item in public_library.json()["versions"]
        if item["id"] == scenario_v2.id
    )
    _assert_complete_spectrum(
        public_scenario_version["versionSpectrum"],
        expected_spectrum,
    )
    works = author_client.get("/platform/api/author/works")
    assert works.status_code == 200
    scenario_work = next(
        item for item in works.json()["scenarios"] if item["id"] == world["scenario"].id
    )
    scenario_version = next(
        item for item in scenario_work["versions"] if item["id"] == scenario_v2.id
    )
    assert scenario_version["ruleStack"] == [rule_v2.id, rule_v3.id]
    assert scenario_version["backgroundStack"] == [
        storm_overlay_v1.id,
        base_background_v1.id,
    ]
    _assert_complete_spectrum(scenario_version["versionSpectrum"], expected_spectrum)
    for package_item in [
        *scenario_version["versionSpectrum"]["ruleStack"],
        *scenario_version["versionSpectrum"]["backgroundStack"],
    ]:
        assert set(package_item) == {
            "id",
            "packageId",
            "name",
            "version",
            "majorUpgrade",
            "preservePrevious",
        }

    started_after_upgrade = host_client.post(
        f"/platform/api/tables/{upgraded_table.id}/start"
    )
    assert started_after_upgrade.status_code == 200
    assert started_after_upgrade.json()["status"] == "active"
    [upgraded_snapshot] = started_after_upgrade.json()["snapshots"]
    assert upgraded_snapshot["cardId"] == card_id
    assert upgraded_snapshot["tableId"] == upgraded_table.id
    assert upgraded_snapshot["sheet"] == {"focus": 5, "edition": "v3"}


def _persist_registry(app, version_id: str, *, shape: dict) -> None:
    _persist_document(
        app,
        version_id,
        "rules/rule-package.json",
        {"meta": {"id": version_id}, "contentSchema": "content-schema.json"},
        document_role="rule-package-manifest",
    )
    _persist_document(
        app,
        version_id,
        "rules/content-schema.json",
        {
            "types": {
                "career": {
                    "shape": shape,
                }
            }
        },
    )


def test_phase3b_mechanics_stack_order_controls_precedence_and_unknown_types(tmp_path: Path):
    app, clock = _app(tmp_path)
    author, _ = _provision_and_login(app, "95201")
    host, host_client = _provision_and_login(app, "95202")
    world = _publish_base_world(app, author.id, min_players=1)
    library = app.state.library_service
    rules_a, rules_a_v1 = _publish_package(
        library,
        author.id,
        series_id=world["series"].id,
        name="Rules A",
        kind="rule",
        overlay=False,
        now=clock.now,
    )
    rules_b, rules_b_v1 = _publish_package(
        library,
        author.id,
        series_id=world["series"].id,
        name="Rules B",
        kind="rule",
        overlay=False,
        now=clock.now,
    )
    shared_careers = [
        {"id": "career.safe", "type": "career", "rank": 2},
        {"id": "career.edge", "type": "career", "rank": 10},
    ]
    for version_id in (rules_a_v1.id, rules_b_v1.id):
        _persist_document(
            app,
            version_id,
            "content/careers.json",
            shared_careers,
        )
    _persist_registry(
        app,
        rules_a_v1.id,
        shape={"fields": {"rank": {"type": "integer", "min": 1}}},
    )
    _persist_registry(
        app,
        rules_b_v1.id,
        shape={"fields": {"rank": {"type": "integer", "max": 5}}},
    )

    clock.now += timedelta(minutes=1)
    scenario_ab = library.publish_scenario_version(
        author.id,
        world["scenario"].id,
        rule_stack=[rules_a_v1.id, rules_b_v1.id],
        background_stack=[],
        min_players=1,
        max_players=4,
        artifact_id=None,
        migration_notes="A precedes B.",
        now=clock.now,
    )
    table_ab = app.state.table_service.open_table(
        host.id,
        GROUP_ONE,
        world["scenario"].share_code,
        now=clock.now,
    )
    assert table_ab.scenario_version_id == scenario_ab.id
    shared_sheet = {
        "mechanics": [
            {"contentRef": "career.safe", "params": {}},
            {"contentRef": "career.edge", "params": {}},
        ],
    }
    accepted = _create_assigned_card(
        host_client,
        table_ab.id,
        name="Ordered Hero A",
        sheet=shared_sheet,
        rule_version_ref=rules_a_v1.id,
    )
    assert accepted["card"]["sheet"] == shared_sheet
    accepted_ready = host_client.post(
        f"/platform/api/tables/{table_ab.id}/ready",
        json={"ready": True},
    )
    assert accepted_ready.status_code == 200

    clock.now += timedelta(minutes=1)
    scenario_ba = library.publish_scenario_version(
        author.id,
        world["scenario"].id,
        rule_stack=[rules_b_v1.id, rules_a_v1.id],
        background_stack=[],
        min_players=1,
        max_players=4,
        artifact_id=None,
        migration_notes="B precedes A.",
        now=clock.now,
    )
    table_ba = app.state.table_service.open_table(
        host.id,
        GROUP_TWO,
        world["scenario"].share_code,
        now=clock.now,
    )
    assert table_ba.scenario_version_id == scenario_ba.id
    _create_assigned_card(
        host_client,
        table_ba.id,
        name="Ordered Hero B",
        sheet=shared_sheet,
        rule_version_ref=rules_b_v1.id,
    )
    rejected = host_client.post(
        f"/platform/api/tables/{table_ba.id}/ready",
        json={"ready": True},
    )
    assert rejected.status_code == 400
    assert rejected.json() == {"detail": "card_sheet_invalid"}
    assert shared_sheet == {
        "mechanics": [
            {"contentRef": "career.safe", "params": {}},
            {"contentRef": "career.edge", "params": {}},
        ],
    }

    _create_assigned_card(
        host_client,
        table_ab.id,
        name="Unknown Career Hero",
        sheet={
            "mechanics": [{"contentRef": "career.unknown", "params": {}}],
        },
        rule_version_ref=rules_a_v1.id,
    )
    unknown = host_client.post(
        f"/platform/api/tables/{table_ab.id}/ready",
        json={"ready": True},
    )
    assert unknown.status_code == 400
    assert unknown.json() == {"detail": "card_content_type_unknown"}
