import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event, get_ident
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from starlette.requests import Request

from tests.support.library_versions import persist_rule_package_fixture
from trpg_service.adapters.napcat.dispatcher import DispatchResult
from trpg_service.ai.providers.base import ModelResponse
from trpg_service.api.platform_tables import _node_payload, _prime_node_payloads
from trpg_service.config import Settings
from trpg_service.library.content import ContentEntryService
from trpg_service.main import create_app
from trpg_service.storage.content_entries import ContentEntryStore
from trpg_service.storage.library import ContentPackageStore, ScenarioStore
from trpg_service.tables.service import TableError

NOW = datetime(2035, 6, 1, tzinfo=UTC)


@dataclass
class FakeDispatcher:
    actions: list[dict] = field(default_factory=list)

    async def send_action(self, action: dict) -> DispatchResult:
        self.actions.append(action)
        return DispatchResult(True)


def _app(tmp_path: Path, *, fake_build_response: str = ""):
    app = create_app(
        Settings(
            _env_file=None,
            model_provider="fake",
            model_response_cache_enabled=False,
            fake_build_response=fake_build_response,
            trpg_db_url=f"sqlite:///{tmp_path / 'platform-tables.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            public_base_url="http://localhost:8000/",
        )
    )
    app.state.platform_clock = lambda: NOW
    app.state.group_whitelist_store.add("81001")
    app.state.napcat_dispatcher = FakeDispatcher()
    app.state.table_run_service.validation_bridge = SimpleNamespace(
        validate=lambda _path, schema=None: SimpleNamespace(ok=True, returncode=0)
    )
    return app


def _provision(app, qq: str):
    result = app.state.account_service.provision(qq, now=NOW - timedelta(minutes=1))
    return result.account, result.initial_password


def _login(app, qq: str, password: str) -> TestClient:
    client = TestClient(app)
    response = client.post(
        "/platform/api/auth/login",
        json={"username": qq, "password": password},
    )
    assert response.status_code == 200
    return client


def _published_scenario(
    app,
    author_id: str,
    *,
    min_players: int = 2,
    max_players: int = 4,
    content_mode: str | None = None,
):
    series = app.state.library_service.create_series(
        author_id,
        name="Platform Chronicle",
        now=NOW,
    )
    rules = app.state.library_service.create_content_package(
        author_id,
        name="Platform Rules",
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
        migration_notes="Changed rules",
        now=NOW,
    )
    for rule_version in (rule_v1, rule_v2):
        persist_rule_package_fixture(
            app.state.content_entry_service,
            rule_version.id,
            package_id=rules.id,
            title=rules.name,
        )
    scenario = app.state.library_service.create_scenario(
        author_id,
        name="Platform Crossing",
        series_id=series.id,
        summary="A player-safe crossing at the edge of two worlds.",
        now=NOW,
    )
    scenario_version = app.state.library_service.publish_scenario_version(
        author_id,
        scenario.id,
        rule_stack=[rule_v1.id],
        background_stack=[],
        min_players=min_players,
        max_players=max_players,
        artifact_id=None,
        migration_notes=None,
        now=NOW,
    )
    meta = {"scenarioId": scenario.id, "title": scenario.name}
    if content_mode is not None:
        meta["contentMode"] = content_mode
    ContentEntryService(ContentEntryStore(app.state.engine)).persist_document(
        scenario_version.id,
        "scenario",
        {
            "meta": meta,
            "scenes": [{"id": "scene.entry", "title": "Opening"}],
        },
        audience_by_key={"meta": ["public"], "scenes": ["public"]},
    )
    root = app.state.library_service.create_canon_node(
        author_id,
        series.id,
        parent_id=None,
        title="Root",
        anchored_stack=[],
        accumulated_overlays=[],
        openable=True,
        now=NOW,
    )
    alternate = app.state.library_service.create_canon_node(
        author_id,
        series.id,
        parent_id=root.id,
        title="Alternate",
        anchored_stack=[],
        accumulated_overlays=[],
        openable=True,
        now=NOW + timedelta(minutes=1),
    )
    app.state.library_service.set_publish_level(
        author_id,
        "scenario",
        scenario.id,
        "public",
        now=NOW,
    )
    return scenario, series, rule_v1, rule_v2, alternate


def _setup(
    tmp_path: Path,
    *,
    min_players: int = 2,
    fake_build_response: str = "",
    content_mode: str | None = None,
):
    app = _app(tmp_path, fake_build_response=fake_build_response)
    author, author_password = _provision(app, "82001")
    host, host_password = _provision(app, "82002")
    player, player_password = _provision(app, "82003")
    outsider, outsider_password = _provision(app, "82004")
    scenario, series, rule_v1, rule_v2, alternate = _published_scenario(
        app,
        author.id,
        min_players=min_players,
        content_mode=content_mode,
    )
    table = app.state.table_service.open_table(
        host.id,
        "81001",
        scenario.share_code,
        now=NOW,
    )
    app.state.table_service.invite(host.id, table.id, player.qq_user_id, now=NOW)
    return {
        "app": app,
        "author": author,
        "host": host,
        "player": player,
        "outsider": outsider,
        "host_client": _login(app, host.qq_user_id, host_password),
        "player_client": _login(app, player.qq_user_id, player_password),
        "outsider_client": _login(app, outsider.qq_user_id, outsider_password),
        "author_client": _login(app, author.qq_user_id, author_password),
        "scenario": scenario,
        "series": series,
        "rule_v1": rule_v1,
        "rule_v2": rule_v2,
        "alternate": alternate,
        "table": table,
    }


def test_web_open_options_require_historical_group_membership_and_scope_targeted_works(
    tmp_path,
):
    setup = _setup(tmp_path)
    app = setup["app"]
    host = setup["host"]
    scenario = setup["scenario"]
    app.state.group_whitelist_store.add("81002")
    app.state.table_service.open_table(
        host.id,
        "81002",
        scenario.share_code,
        now=NOW,
    )
    app.state.library_service.set_publish_level(
        setup["author"].id,
        "scenario",
        scenario.id,
        "targeted",
        now=NOW,
    )
    app.state.library_service.grant_subject(
        setup["author"].id,
        "scenario",
        scenario.id,
        grantee_type="group",
        grantee_id="81001",
        now=NOW,
    )

    host_options = setup["host_client"].get("/platform/api/tables/open-options")
    assert host_options.status_code == 200
    host_groups = {item["groupId"]: item["scenarios"] for item in host_options.json()["groups"]}
    assert set(host_groups) == {"81001", "81002"}
    assert [item["id"] for item in host_groups["81001"]] == [scenario.id]
    assert host_groups["81002"] == []
    assert set(host_groups["81001"][0]) == {
        "id",
        "shareCode",
        "name",
        "summary",
        "latestVersion",
        "minPlayers",
        "maxPlayers",
    }

    invited_options = setup["player_client"].get("/platform/api/tables/open-options")
    assert invited_options.status_code == 200
    assert invited_options.json() == {"groups": []}
    invited_denied = setup["player_client"].post(
        "/platform/api/tables/open",
        json={"groupId": "81001", "shareCode": scenario.share_code},
    )
    assert invited_denied.status_code == 403
    assert invited_denied.json() == {"detail": "group_membership_unproven"}

    app.state.table_service.respond(
        setup["player"].id,
        setup["table"].id,
        accept=True,
        now=NOW + timedelta(minutes=1),
    )
    player_options = setup["player_client"].get("/platform/api/tables/open-options")
    assert player_options.status_code == 200
    assert [item["groupId"] for item in player_options.json()["groups"]] == ["81001"]
    assert [
        item["id"] for item in player_options.json()["groups"][0]["scenarios"]
    ] == [scenario.id]

    outsider_options = setup["outsider_client"].get("/platform/api/tables/open-options")
    assert outsider_options.status_code == 200
    assert outsider_options.json() == {"groups": []}
    denied = setup["outsider_client"].post(
        "/platform/api/tables/open",
        json={"groupId": "81001", "shareCode": scenario.share_code},
    )
    assert denied.status_code == 403
    assert denied.json() == {"detail": "group_membership_unproven"}

    declined, declined_password = _provision(app, "82005")
    app.state.table_service.invite(
        host.id,
        setup["table"].id,
        declined.qq_user_id,
        now=NOW + timedelta(minutes=2),
    )
    app.state.table_service.respond(
        declined.id,
        setup["table"].id,
        accept=False,
        now=NOW + timedelta(minutes=3),
    )
    removed, removed_password = _provision(app, "82006")
    removed_invitation = app.state.table_service.invite(
        host.id,
        setup["table"].id,
        removed.qq_user_id,
        now=NOW + timedelta(minutes=4),
    )
    app.state.table_service.remove_seat(
        host.id,
        setup["table"].id,
        removed_invitation.seat.id,
        now=NOW + timedelta(minutes=5),
    )
    for account, password in (
        (declined, declined_password),
        (removed, removed_password),
    ):
        client = _login(app, account.qq_user_id, password)
        assert client.get("/platform/api/tables/open-options").json() == {"groups": []}
        response = client.post(
            "/platform/api/tables/open",
            json={"groupId": "81001", "shareCode": scenario.share_code},
        )
        assert response.status_code == 403
        assert response.json() == {"detail": "group_membership_unproven"}


def test_web_open_table_pins_latest_and_matches_existing_table_surfaces(tmp_path):
    setup = _setup(tmp_path)
    app = setup["app"]
    scenario = setup["scenario"]
    latest = app.state.library_service.publish_scenario_version(
        setup["author"].id,
        scenario.id,
        rule_stack=[setup["rule_v1"].id],
        background_stack=[],
        min_players=1,
        max_players=5,
        artifact_id=None,
        migration_notes="Latest web-open version",
        now=NOW + timedelta(minutes=2),
    )

    opened = setup["host_client"].post(
        "/platform/api/tables/open",
        json={"groupId": "81001", "shareCode": scenario.share_code},
    )
    assert opened.status_code == 200
    opened_payload = opened.json()
    assert opened_payload["scenarioVersionId"] == latest.id
    assert opened_payload["scenarioVersion"]["version"] == 2
    assert opened_payload["status"] == "preparing"

    mine = setup["host_client"].get("/platform/api/tables/mine").json()
    qq_table_payload = next(
        item for item in mine["hostedTables"] if item["id"] == setup["table"].id
    )
    assert set(opened_payload) == set(qq_table_payload)

    web_preparation = setup["host_client"].get(
        f"/platform/api/tables/{opened_payload['id']}/preparation"
    )
    qq_preparation = setup["host_client"].get(
        f"/platform/api/tables/{setup['table'].id}/preparation"
    )
    assert web_preparation.status_code == qq_preparation.status_code == 200
    assert set(web_preparation.json()) == set(qq_preparation.json())
    assert set(web_preparation.json()["seat"]) == set(qq_preparation.json()["seat"])

    web_console = setup["host_client"].get(
        f"/platform/api/tables/{opened_payload['id']}/console"
    )
    qq_console = setup["host_client"].get(
        f"/platform/api/tables/{setup['table'].id}/console"
    )
    assert web_console.status_code == qq_console.status_code == 200
    assert set(web_console.json()) == set(qq_console.json())


def test_web_opened_table_shares_group_activation_conflict(tmp_path):
    setup = _setup(tmp_path, min_players=1)
    app = setup["app"]
    host = setup["host"]
    app.state.table_service.respond(
        setup["player"].id,
        setup["table"].id,
        accept=False,
        now=NOW,
    )
    first_card = app.state.card_service.create_card(
        host.id,
        series_id=setup["series"].id,
        name="First Host",
        sheet={"name": "First Host"},
        rule_version_ref=setup["rule_v1"].id,
        now=NOW,
    )
    app.state.card_service.assign_card(
        host.id,
        setup["table"].id,
        first_card.id,
        now=NOW,
    )
    app.state.card_service.set_ready(host.id, setup["table"].id, True, now=NOW)
    assert (
        setup["host_client"].post(f"/platform/api/tables/{setup['table'].id}/start").status_code
        == 200
    )

    opened = setup["host_client"].post(
        "/platform/api/tables/open",
        json={"groupId": "81001", "shareCode": setup["scenario"].share_code},
    )
    assert opened.status_code == 200
    table_id = opened.json()["id"]
    created = setup["host_client"].post(
        f"/platform/api/tables/{table_id}/cards",
        json={
            "name": "Second Host",
            "sheet": {"name": "Second Host"},
            "ruleVersionRef": setup["rule_v1"].id,
        },
    )
    assert created.status_code == 201
    assert (
        setup["host_client"].post(
            f"/platform/api/tables/{table_id}/ready",
            json={"ready": True},
        ).status_code
        == 200
    )
    conflict = setup["host_client"].post(f"/platform/api/tables/{table_id}/start")
    assert conflict.status_code == 409
    assert conflict.json() == {"detail": "group_active_table_conflict"}


def test_web_open_table_delegates_whitelist_and_visibility_errors(tmp_path):
    setup = _setup(tmp_path)
    app = setup["app"]
    scenario = setup["scenario"]
    payload = {"groupId": "81001", "shareCode": scenario.share_code}

    app.state.group_whitelist_store.remove("81001")
    whitelist_error = setup["host_client"].post(
        "/platform/api/tables/open",
        json=payload,
    )
    assert whitelist_error.status_code == 400
    assert whitelist_error.json() == {"detail": "group_not_whitelisted"}

    app.state.group_whitelist_store.add("81001")
    app.state.library_service.set_publish_level(
        setup["author"].id,
        "scenario",
        scenario.id,
        "targeted",
        now=NOW,
    )
    visibility_error = setup["host_client"].post(
        "/platform/api/tables/open",
        json=payload,
    )
    assert visibility_error.status_code == 400
    assert visibility_error.json() == {"detail": "scenario_not_openable"}


def test_structured_settlement_endpoint_reveals_refs_without_safety_source(tmp_path):
    setup = _setup(tmp_path)
    app = setup["app"]
    table = setup["table"]
    host = setup["host"]
    player = setup["player"]
    app.state.table_service.respond(player.id, table.id, accept=True, now=NOW)
    for account, name in ((host, "Host Hero"), (player, "Player Hero")):
        card = app.state.card_service.create_card(
            account.id,
            series_id=setup["series"].id,
            name=name,
            sheet={"name": name, "resolve": 4},
            rule_version_ref=setup["rule_v1"].id,
            now=NOW,
        )
        app.state.card_service.assign_card(account.id, table.id, card.id, now=NOW)
        app.state.card_service.set_ready(account.id, table.id, True, now=NOW)
    player_seat = app.state.play_table_seat_store.get_by_player(table.id, player.id)
    app.state.play_table_seat_store.set_safety_notes(
        player_seat.id,
        "SAFETY_ENDPOINT_CANARY",
        now=NOW,
    )
    app.state.content_entry_service.persist_entry(
        version_ref=table.scenario_version_id,
        document="scenario",
        document_key="truth",
        payload={"text": "REVEAL_ENTRY_CANARY", "revealOnSettlement": True},
        audience=["reveal-on-settlement"],
        position=2,
    )

    before = setup["host_client"].get(f"/platform/api/tables/{table.id}/settlement")
    assert before.status_code == 404
    assert setup["host_client"].post(f"/platform/api/tables/{table.id}/start").status_code == 200
    app.state.table_settlement_service.settle(
        host.id,
        table.id,
        kind="settled",
        ending_narrative=None,
        now=NOW,
    )

    host_payload = setup["host_client"].get(f"/platform/api/tables/{table.id}/settlement")
    player_payload = setup["player_client"].get(f"/platform/api/tables/{table.id}/settlement")
    author_payload = setup["author_client"].get(f"/platform/api/tables/{table.id}/settlement")
    outsider = setup["outsider_client"].get(f"/platform/api/tables/{table.id}/settlement")

    assert host_payload.status_code == 200
    assert player_payload.status_code == 200
    assert author_payload.status_code == 200
    assert outsider.status_code == 404
    payload = player_payload.json()
    assert payload["tableId"] == table.id
    assert payload["kind"] == "settled"
    assert payload["publicLog"]["artifactId"]
    assert payload["publicLog"]["memberId"]
    assert len(payload["privateLines"]) == 2
    assert all("events" not in item for item in payload["privateLines"])
    assert all(item["artifactId"] and item["runtimeSeatKey"] for item in payload["privateLines"])
    assert {item["seatId"] for item in payload["privateLines"]} == {
        item["seatId"] for item in host_payload.json()["privateLines"]
    }
    [truth] = [item for item in payload["revealEntries"] if item["documentKey"] == "truth"]
    assert truth["payloadKind"] == "json"
    assert truth["summary"] == "REVEAL_ENTRY_CANARY"
    assert payload["achievements"]
    assert payload["audits"] == []
    assert host_payload.json()["audits"]
    assert author_payload.json()["audits"]
    assert "SAFETY_ENDPOINT_CANARY" not in json.dumps(
        [host_payload.json(), player_payload.json(), author_payload.json()]
    )


def _targeted_assist_table(
    setup,
    *,
    major_upgrade: bool = False,
    include_backgrounds: bool = False,
):
    app = setup["app"]
    current = app.state.library_service.content_packages.get_version(setup["rule_v1"].id)
    assert current is not None
    package = app.state.library_service.content_packages.get(current.package_id)
    assert package is not None
    target = app.state.library_service.publish_content_package_version(
        setup["author"].id,
        current.package_id,
        artifact_id=None,
        migration_notes="Rebuild derived defenses.",
        major_upgrade=major_upgrade,
        preserve_previous=major_upgrade,
        now=NOW + timedelta(minutes=2),
    )
    persist_rule_package_fixture(
        app.state.content_entry_service,
        target.id,
        package_id=current.package_id,
        title=package.name,
    )
    rule_stack = [setup["rule_v1"].id, setup["rule_v2"].id, target.id]
    background_stack = []
    background_packages = []
    if include_backgrounds:
        base_background, base_version = _publish_package(
            setup,
            "Base Setting",
            "background",
            False,
            4,
        )
        overlay_background, overlay_version = _publish_package(
            setup,
            "Storm Overlay",
            "background",
            True,
            6,
            notes="Carry the storm forward.",
            major=True,
        )
        background_stack = [overlay_version.id, base_version.id]
        background_packages = [
            _package_payload(overlay_version, overlay_background),
            _package_payload(base_version, base_background),
        ]
    scenario_version = app.state.library_service.publish_scenario_version(
        setup["author"].id,
        setup["scenario"].id,
        rule_stack=rule_stack,
        background_stack=background_stack,
        min_players=1,
        max_players=4,
        artifact_id=None,
        migration_notes=None,
        now=NOW + timedelta(minutes=3),
    )
    table = app.state.table_service.open_table(
        setup["host"].id,
        "81001",
        setup["scenario"].share_code,
        now=NOW + timedelta(minutes=4),
    )
    assert table.scenario_version_id == scenario_version.id
    created = setup["host_client"].post(
        f"/platform/api/tables/{table.id}/cards",
        json={
            "name": "Migrating Hero",
            "sheet": {"resolve": 3},
            "ruleVersionRef": setup["rule_v1"].id,
        },
    )
    assert created.status_code == 201
    preparation = setup["host_client"].get(f"/platform/api/tables/{table.id}/preparation")
    assert preparation.status_code == 200
    return {
        "table": table,
        "target": target,
        "package": package,
        "cardId": created.json()["card"]["id"],
        "revision": preparation.json()["workingCopy"]["revision"],
        "scenarioVersion": {
            "id": scenario_version.id,
            "version": scenario_version.version,
            "migrationNotes": scenario_version.migration_notes,
            "majorUpgrade": scenario_version.major_upgrade,
            "preservePrevious": scenario_version.preserve_previous,
        },
        "ruleStack": rule_stack,
        "backgroundStack": background_stack,
        "rulePackages": [
            _package_payload(setup["rule_v1"], package),
            _package_payload(setup["rule_v2"], package),
            _package_payload(target, package),
        ],
        "backgroundPackages": background_packages,
    }


def _publish_package(
    setup, name, kind, overlay, minute, *, notes=None, major=False, preserve=False
):
    app = setup["app"]
    package = app.state.library_service.create_content_package(
        setup["author"].id,
        name=name,
        kind=kind,
        overlay=overlay,
        series_id=setup["series"].id,
        now=NOW + timedelta(minutes=minute),
    )
    version = app.state.library_service.publish_content_package_version(
        setup["author"].id,
        package.id,
        artifact_id=None,
        migration_notes=notes,
        major_upgrade=major,
        preserve_previous=preserve,
        now=NOW + timedelta(minutes=minute + 1),
    )
    if kind == "rule":
        persist_rule_package_fixture(
            app.state.content_entry_service,
            version.id,
            package_id=package.id,
            title=package.name,
        )
    return package, version


def _package_payload(version, package):
    return {
        "id": version.id,
        "packageId": package.id,
        "name": package.name,
        "version": version.version,
        "majorUpgrade": version.major_upgrade,
        "preservePrevious": version.preserve_previous,
    }


@contextmanager
def _select_statements(engine):
    statements: list[str] = []

    def record_select(_connection, _cursor, statement, _parameters, _context, _many):
        normalized = " ".join(statement.lower().split())
        compiled = getattr(_context, "compiled", None)
        compiled_statement = getattr(compiled, "statement", None)
        if getattr(compiled_statement, "is_select", False) or normalized.startswith(
            ("select", "with")
        ):
            statements.append(normalized)

    event.listen(engine, "before_cursor_execute", record_select)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", record_select)


def _table_select_count(statements: list[str], table_name: str) -> int:
    return sum(f" from {table_name} " in statement for statement in statements)


def test_player_preparation_and_host_console_api_start_with_snapshots(tmp_path):
    setup = _setup(tmp_path)
    app = setup["app"]
    table = setup["table"]
    player = setup["player"]
    host = setup["host"]
    player_client = setup["player_client"]
    host_client = setup["host_client"]

    assert TestClient(app).get("/platform/api/tables/mine").status_code == 401
    mine = player_client.get("/platform/api/tables/mine")
    assert mine.status_code == 200
    assert [item["id"] for item in mine.json()["invitations"]] == [table.id]

    accepted = player_client.post(
        f"/platform/api/tables/{table.id}/respond",
        json={"accept": True},
    )
    assert accepted.status_code == 200
    preparation = player_client.get(f"/platform/api/tables/{table.id}/preparation")
    assert preparation.status_code == 200
    assert preparation.json()["seat"]["inviteStatus"] == "accepted"
    assert preparation.json()["usableCards"] == []
    assert preparation.json()["table"]["ruleStack"] == [setup["rule_v1"].id]

    player_card = player_client.post(
        f"/platform/api/tables/{table.id}/cards",
        json={
            "name": "Player Hero",
            "sheet": {"resolve": 3},
            "ruleVersionRef": setup["rule_v1"].id,
        },
    )
    assert player_card.status_code == 201
    wrong = app.state.card_service.create_card(
        player.id,
        series_id=setup["series"].id,
        name="Old Hero",
        sheet={},
        rule_version_ref=setup["rule_v2"].id,
        now=NOW,
    )
    mismatch = player_client.post(
        f"/platform/api/tables/{table.id}/assign-card",
        json={"cardId": wrong.id},
    )
    assert mismatch.status_code == 400
    assert mismatch.json() == {"detail": "card_version_mismatch"}
    assert (
        player_client.post(
            f"/platform/api/tables/{table.id}/assign-card",
            json={"cardId": player_card.json()["card"]["id"]},
        ).status_code
        == 200
    )
    assert (
        player_client.post(
            f"/platform/api/tables/{table.id}/ready",
            json={"ready": True},
        ).status_code
        == 200
    )

    host_card = host_client.post(
        f"/platform/api/tables/{table.id}/cards",
        json={
            "name": "Host Hero",
            "sheet": {"resolve": 4},
            "ruleVersionRef": setup["rule_v1"].id,
        },
    )
    assert host_card.status_code == 201
    assert (
        host_client.post(
            f"/platform/api/tables/{table.id}/ready",
            json={"ready": True},
        ).status_code
        == 200
    )

    console = host_client.get(f"/platform/api/tables/{table.id}/console")
    assert console.status_code == 200
    assert {seat["qqUserId"] for seat in console.json()["seats"]} == {
        host.qq_user_id,
        player.qq_user_id,
    }
    assert all(seat["ready"] for seat in console.json()["seats"])
    started = host_client.post(f"/platform/api/tables/{table.id}/start")
    assert started.status_code == 200
    assert started.json()["status"] == "active"
    assert len(started.json()["snapshots"]) == 2
    assert len(app.state.card_snapshot_store.list_for_table(table.id)) == 2

    assert (
        setup["outsider_client"].get(f"/platform/api/tables/{table.id}/preparation").status_code
        == 404
    )
    assert setup["player_client"].get(f"/platform/api/tables/{table.id}/console").status_code == 404


def test_host_override_fitness_endpoint_hides_resources_and_audits_target_seat(tmp_path):
    setup = _setup(tmp_path)
    app = setup["app"]
    table = setup["table"]
    host = setup["host"]
    seat = app.state.play_table_seat_store.get_by_player(table.id, host.id)
    other_table = app.state.table_service.open_table(
        host.id,
        "81001",
        setup["scenario"].share_code,
        now=NOW,
    )
    other_seat = app.state.play_table_seat_store.get_by_player(other_table.id, host.id)
    created = setup["host_client"].post(
        f"/platform/api/tables/{table.id}/cards",
        json={
            "name": "Override Target",
            "sheet": {"background": "A local courier."},
            "ruleVersionRef": setup["rule_v1"].id,
        },
    )
    assert created.status_code == 201

    seat = app.state.play_table_seat_store.get_by_player(table.id, host.id)
    stale = setup["host_client"].post(
        f"/platform/api/tables/{table.id}/override-fitness",
        json={"seatId": seat.id, "expectedRevision": seat.working_revision + 1},
    )
    assert stale.status_code == 400
    assert stale.json() == {"detail": "card_fitness_override_stale"}

    response = setup["host_client"].post(
        f"/platform/api/tables/{table.id}/override-fitness",
        json={"seatId": seat.id, "expectedRevision": seat.working_revision},
    )

    assert response.status_code == 200
    assert response.json()["id"] == seat.id
    assert (
        setup["player_client"]
        .post(
            f"/platform/api/tables/{table.id}/override-fitness",
            json={"seatId": seat.id, "expectedRevision": 0},
        )
        .status_code
        == 404
    )
    assert (
        setup["outsider_client"]
        .post(
            f"/platform/api/tables/{table.id}/override-fitness",
            json={"seatId": seat.id, "expectedRevision": 0},
        )
        .status_code
        == 404
    )
    assert (
        setup["host_client"]
        .post(
            f"/platform/api/tables/{table.id}/override-fitness",
            json={"seatId": other_seat.id, "expectedRevision": 0},
        )
        .status_code
        == 404
    )
    assert (
        setup["host_client"]
        .post(
            "/platform/api/tables/missing/override-fitness",
            json={"seatId": seat.id, "expectedRevision": 0},
        )
        .status_code
        == 404
    )
    [audit] = app.state.play_table_audit_store.list_for_table(table.id)
    assert audit.kind == "card_fitness_overridden"
    assert audit.seat_id == seat.id


def test_host_override_fitness_hides_ineligible_targets_without_audit(tmp_path):
    setup = _setup(tmp_path)
    app = setup["app"]
    table = setup["table"]
    player = setup["player"]
    player_seat = app.state.play_table_seat_store.get_by_player(table.id, player.id)

    pending = setup["host_client"].post(
        f"/platform/api/tables/{table.id}/override-fitness",
        json={"seatId": player_seat.id, "expectedRevision": 0},
    )
    accepted = setup["player_client"].post(
        f"/platform/api/tables/{table.id}/respond",
        json={"accept": True},
    )
    empty = setup["host_client"].post(
        f"/platform/api/tables/{table.id}/override-fitness",
        json={"seatId": player_seat.id, "expectedRevision": 0},
    )

    assert accepted.status_code == 200
    assert pending.status_code == 404
    assert pending.json() == {"detail": "not_found"}
    assert empty.status_code == 404
    assert empty.json() == {"detail": "not_found"}
    assert app.state.play_table_audit_store.list_for_table(table.id) == []


def test_ready_returns_card_unfit_issues_and_rolls_back_readiness(tmp_path):
    issues = ["Future technology conflicts with the setting."]
    setup = _setup(
        tmp_path,
        min_players=1,
        fake_build_response=json.dumps({"fit": False, "issues": issues}),
    )
    app = setup["app"]
    table = setup["table"]
    host = setup["host"]
    created = setup["host_client"].post(
        f"/platform/api/tables/{table.id}/cards",
        json={
            "name": "Unfit Platform Hero",
            "sheet": {"background": "A starship engineer."},
            "ruleVersionRef": setup["rule_v1"].id,
        },
    )
    assert created.status_code == 201

    response = setup["host_client"].post(
        f"/platform/api/tables/{table.id}/ready",
        json={"ready": True},
    )

    assert response.status_code == 400
    assert response.json() == {
        "detail": {
            "reason": "card_unfit",
            "issues": issues,
        }
    }
    assert app.state.play_table_seat_store.get_by_player(table.id, host.id).ready is False
    assert app.state.play_table_store.get(table.id).status == "preparing"


def test_card_unfit_http_mapping_projects_independently_oversized_issues(tmp_path):
    setup = _setup(tmp_path)
    table = setup["table"]
    oversized_issues = ["A" * 1_000] + [str(index) * 300 for index in range(1, 21)]

    class OversizedErrorCardService:
        def set_ready(self, *args, **kwargs):
            raise TableError(
                "card_unfit",
                {
                    "issues": oversized_issues,
                    "unrelatedSecret": "NEVER_EXPOSE_THIS_DETAIL",
                },
            )

    setup["app"].state.card_service = OversizedErrorCardService()

    response = setup["host_client"].post(
        f"/platform/api/tables/{table.id}/ready",
        json={"ready": True},
    )

    assert response.status_code == 400
    detail = response.json()["detail"]
    assert detail["reason"] == "card_unfit"
    assert detail["issues"][0] == "A" * 500
    assert detail["issues"][1] == "1" * 300
    assert len(detail["issues"]) <= 8
    assert all(len(issue) <= 500 for issue in detail["issues"])
    assert sum(map(len, detail["issues"])) <= 2_000
    assert "unrelatedSecret" not in detail
    assert "NEVER_EXPOSE_THIS_DETAIL" not in response.text


def test_console_exposes_revision_bound_fitness_block_and_override(tmp_path):
    issues = ["The card conflicts with the pinned setting."]
    setup = _setup(
        tmp_path, min_players=1, fake_build_response=json.dumps({"fit": False, "issues": issues})
    )
    table = setup["table"]
    host_client = setup["host_client"]
    created = host_client.post(
        f"/platform/api/tables/{table.id}/cards",
        json={
            "name": "Blocked Hero",
            "sheet": {"background": "A starship engineer."},
            "ruleVersionRef": setup["rule_v1"].id,
        },
    )
    assert created.status_code == 201
    blocked = host_client.post(f"/platform/api/tables/{table.id}/ready", json={"ready": True})
    assert blocked.status_code == 400
    console = host_client.get(f"/platform/api/tables/{table.id}/console")
    seat = next(
        item for item in console.json()["seats"] if item["id"] == created.json()["seat"]["id"]
    )
    assert seat["fitnessBlocked"] is True
    assert seat["fitnessIssues"] == issues
    revision = seat["workingRevision"]
    edited = host_client.post(
        f"/platform/api/tables/{table.id}/working-copy",
        json={"sheet": {"background": "A grounded courier."}, "expectedRevision": revision},
    )
    assert edited.status_code == 200
    refreshed = host_client.get(f"/platform/api/tables/{table.id}/console")
    refreshed_seat = next(item for item in refreshed.json()["seats"] if item["id"] == seat["id"])
    assert refreshed_seat["fitnessBlocked"] is False
    assert refreshed_seat["fitnessIssues"] == []
    assert (
        host_client.post(f"/platform/api/tables/{table.id}/ready", json={"ready": True}).status_code
        == 400
    )
    assert (
        host_client.post(
            f"/platform/api/tables/{table.id}/override-fitness",
            json={"seatId": seat["id"], "expectedRevision": refreshed_seat["workingRevision"]},
        ).status_code
        == 200
    )
    assert (
        host_client.post(f"/platform/api/tables/{table.id}/ready", json={"ready": True}).status_code
        == 200
    )
    overridden = host_client.get(f"/platform/api/tables/{table.id}/console")
    overridden_seat = next(item for item in overridden.json()["seats"] if item["id"] == seat["id"])
    assert overridden_seat["fitnessBlocked"] is False


def test_host_config_and_web_invite_use_same_delivery_chain(tmp_path):
    setup = _setup(tmp_path)
    app = setup["app"]
    table = setup["table"]
    host_client = setup["host_client"]

    configured = host_client.post(
        f"/platform/api/tables/{table.id}/config",
        json={
            "deadlineAt": (NOW + timedelta(days=10)).isoformat(),
            "canonNodeId": setup["alternate"].id,
            "hostPlays": False,
        },
    )
    assert configured.status_code == 200
    assert configured.json()["hostPlays"] is False
    assert configured.json()["canonNodeId"] == setup["alternate"].id
    assert configured.json()["hardDeadlineAt"].startswith("2035-06-18")

    invited = host_client.post(
        f"/platform/api/tables/{table.id}/invite",
        json={"qqUserId": "82005"},
    )
    assert invited.status_code == 201
    assert invited.json()["reachable"] is True
    provisioned = app.state.account_store.get_by_qq_user_id("82005")
    assert provisioned is not None
    private = app.state.napcat_dispatcher.actions[-1]
    assert private["action"] == "send_private_msg"
    assert "私线内容将在结团后公开" in private["params"]["message"]
    assert "初始密码" in private["params"]["message"]

    non_host = setup["player_client"].post(
        f"/platform/api/tables/{table.id}/invite",
        json={"qqUserId": "82006"},
    )
    assert non_host.status_code == 404


def _ready_phase4_table(setup):
    app = setup["app"]
    table = setup["table"]
    assert (
        setup["player_client"]
        .post(
            f"/platform/api/tables/{table.id}/respond",
            json={"accept": True},
        )
        .status_code
        == 200
    )
    for account, name in (
        (setup["host"], "Host Phase Four"),
        (setup["player"], "Player Phase Four"),
    ):
        card = app.state.card_service.create_card(
            account.id,
            series_id=setup["series"].id,
            name=name,
            sheet={"name": name, "resolve": 4},
            rule_version_ref=setup["rule_v1"].id,
            now=NOW,
        )
        app.state.card_service.assign_card(account.id, table.id, card.id, now=NOW)
        app.state.card_service.set_ready(account.id, table.id, True, now=NOW)
    return table


def test_phase4_console_start_suspend_resume_and_departure_endpoints(tmp_path):
    setup = _setup(tmp_path)
    app = setup["app"]
    table = _ready_phase4_table(setup)
    started = setup["host_client"].post(f"/platform/api/tables/{table.id}/start")
    assert started.status_code == 200
    link = app.state.play_table_run_store.get_for_play_table(table.id)
    assert link is not None

    console = setup["host_client"].get(f"/platform/api/tables/{table.id}/console")
    assert console.status_code == 200
    assert console.json()["table"]["suspensionSummary"] is None
    assert console.json()["departure"] is None
    assert all("departureKind" in seat for seat in console.json()["seats"])

    suspended = setup["host_client"].post(f"/platform/api/tables/{table.id}/suspend")
    assert suspended.status_code == 200
    assert suspended.json()["table"]["status"] == "suspended"
    assert suspended.json()["table"]["suspensionSummary"]
    assert app.state.napcat_dispatcher.actions[-1]["action"] == "send_group_msg"

    resumed = setup["host_client"].post(f"/platform/api/tables/{table.id}/resume")
    assert resumed.status_code == 200
    assert resumed.json()["table"]["status"] == "active"
    assert resumed.json()["runId"] == link.run_id

    player_seat = app.state.play_table_seat_store.get_by_player(
        table.id,
        setup["player"].id,
    )
    proposal = setup["host_client"].post(
        f"/platform/api/tables/{table.id}/departures",
        json={"seatId": player_seat.id},
    )
    assert proposal.status_code == 201
    assert len(proposal.json()["options"]) == 3
    pending_console = setup["host_client"].get(f"/platform/api/tables/{table.id}/console")
    assert pending_console.json()["departure"]["seatId"] == player_seat.id

    completed = setup["host_client"].post(
        f"/platform/api/tables/{table.id}/departures/confirm",
        json={"selection": 1},
    )
    assert completed.status_code == 200
    assert completed.json()["kind"] == "departed"
    assert completed.json()["belowMinimum"] is True
    final_console = setup["host_client"].get(f"/platform/api/tables/{table.id}/console")
    removed = next(seat for seat in final_console.json()["seats"] if seat["id"] == player_seat.id)
    assert removed["inviteStatus"] == "removed"
    assert removed["departureKind"] == "departed"
    assert removed["departureNarrative"]
    assert final_console.json()["departure"] is None


def test_phase5_console_settlement_and_achievement_correction_endpoints(
    tmp_path,
):
    setup = _setup(
        tmp_path,
        fake_build_response=json.dumps(
            {
                "hasNaturalEnding": False,
                "options": [{"text": "Return to the crossing and seal the breach."}],
            }
        ),
    )
    app = setup["app"]
    table = _ready_phase4_table(setup)
    definition = app.state.library_service.create_achievement(
        setup["author"].id,
        scope_type="series",
        scope_id=setup["series"].id,
        name="Crossing Keeper",
        condition_text="Seal the crossing before leaving.",
        hidden=False,
        now=NOW,
    )
    hidden_definition = app.state.library_service.create_achievement(
        setup["author"].id,
        scope_type="series",
        scope_id=setup["series"].id,
        name="Silent Keeper",
        condition_text="Never reveal the crossing key.",
        hidden=True,
        now=NOW,
    )
    assert setup["host_client"].post(f"/platform/api/tables/{table.id}/start").status_code == 200

    initial = setup["host_client"].get(f"/platform/api/tables/{table.id}/console")
    assert initial.status_code == 200
    assert initial.json()["settlementDecision"] is None
    assert initial.json()["settlement"] is None
    assert initial.json()["achievementDefinitions"] == [
        {
            "id": definition.id,
            "name": definition.name,
            "condition": definition.condition_text,
            "hidden": False,
        }
    ]

    requested = setup["host_client"].post(f"/platform/api/tables/{table.id}/settlement")
    assert requested.status_code == 200
    assert requested.json()["decisionId"]
    assert requested.json()["kind"] is None
    assert [option["kind"] for option in requested.json()["options"]] == [
        "settled",
        "settled",
        "aborted",
    ]
    assert all(option["text"] for option in requested.json()["options"])
    pending = setup["host_client"].get(f"/platform/api/tables/{table.id}/console").json()
    assert pending["settlementDecision"]["decisionId"] == requested.json()["decisionId"]
    assert (
        setup["player_client"].post(f"/platform/api/tables/{table.id}/settlement").status_code
        == 404
    )

    confirmed = setup["host_client"].post(
        f"/platform/api/tables/{table.id}/settlement/confirm",
        json={"selection": 1},
    )
    assert confirmed.status_code == 200
    assert confirmed.json()["kind"] == "settled"
    assert confirmed.json()["settlement"]["tableId"] == table.id
    assert app.state.napcat_dispatcher.actions[-2]["action"] == "send_group_msg"
    assert app.state.napcat_dispatcher.actions[-1]["action"] == "send_group_msg"
    assert "已结团" in app.state.napcat_dispatcher.actions[-1]["params"]["message"]
    replayed = setup["host_client"].post(f"/platform/api/tables/{table.id}/settlement")
    assert replayed.status_code == 200
    assert replayed.json()["kind"] == "settled"
    assert replayed.json()["settlement"] == confirmed.json()["settlement"]
    assert (
        setup["host_client"].get(f"/platform/api/tables/{table.id}/settlement").json()
        == confirmed.json()["settlement"]
    )
    # 结团前控制台不得剧透隐藏成就条件;结团后才完整可见(验收 m4)。
    settled_console = setup["host_client"].get(f"/platform/api/tables/{table.id}/console").json()
    assert {
        (item["id"], item["hidden"])
        for item in settled_console["achievementDefinitions"]
    } == {(definition.id, False), (hidden_definition.id, True)}

    player_seat = app.state.play_table_seat_store.get_by_player(
        table.id,
        setup["player"].id,
    )
    added = setup["host_client"].post(
        f"/platform/api/tables/{table.id}/achievements",
        json={"seatId": player_seat.id, "definitionId": definition.id},
    )
    assert added.status_code == 201
    assert added.json()["definitionId"] == definition.id
    assert added.json()["source"] == "host"
    assert (
        setup["player_client"]
        .post(
            f"/platform/api/tables/{table.id}/achievements",
            json={"seatId": player_seat.id, "definitionId": definition.id},
        )
        .status_code
        == 404
    )
    corrected = setup["host_client"].get(f"/platform/api/tables/{table.id}/console").json()
    assert corrected["settlementDecision"] is None
    assert any(
        award["id"] == added.json()["id"] for award in corrected["settlement"]["achievements"]
    )

    revoked = setup["host_client"].post(
        f"/platform/api/tables/{table.id}/achievements/{added.json()['id']}/revoke"
    )
    assert revoked.status_code == 200
    assert revoked.json()["revokedAt"] is not None
    final_console = setup["host_client"].get(f"/platform/api/tables/{table.id}/console").json()
    assert all(
        award["id"] != added.json()["id"] for award in final_console["settlement"]["achievements"]
    )

    assert (
        setup["player_client"].post(f"/platform/api/tables/{table.id}/suspend").status_code == 404
    )
    unauthenticated = TestClient(app).post(f"/platform/api/tables/{table.id}/resume")
    assert unauthenticated.status_code == 401


def test_console_start_engine_gate_failure_returns_ready_and_stable_error(tmp_path):
    setup = _setup(tmp_path)
    table = _ready_phase4_table(setup)
    setup["app"].state.table_run_service.validation_cache = type(
        "EmptyValidationCache",
        (),
        {
            "get": lambda _self, _version_id: None,
            "remember": lambda _self, version_id, *, passed, reason, now: SimpleNamespace(
                scenario_version_id=version_id,
                passed=passed,
                reason=reason,
            ),
        },
    )()
    setup["app"].state.table_run_service.validation_bridge = SimpleNamespace(
        validate=lambda _path, schema=None: SimpleNamespace(ok=False, returncode=1)
    )

    response = setup["host_client"].post(f"/platform/api/tables/{table.id}/start")

    assert response.status_code == 409
    assert response.json()["detail"] == "table_run_validation_failed"
    assert setup["app"].state.play_table_store.get(table.id).status == "ready"


def test_deadline_decisions_extend_start_without_unready_and_cancel(tmp_path):
    setup = _setup(tmp_path, min_players=1)
    app = setup["app"]
    host = setup["host"]
    table = setup["table"]
    host_client = setup["host_client"]

    app.state.table_deadline_scheduler.tick(NOW + timedelta(days=7))
    assert app.state.play_table_store.get(table.id).decision_requested_at is not None
    extended = host_client.post(
        f"/platform/api/tables/{table.id}/decide",
        json={
            "action": "extend",
            "deadlineAt": (NOW + timedelta(days=10)).isoformat(),
        },
    )
    assert extended.status_code == 200
    refreshed = app.state.play_table_store.get(table.id)
    assert refreshed.deadline_at == (NOW + timedelta(days=10)).replace(tzinfo=None)
    assert refreshed.final_reminded_at is None
    assert refreshed.decision_requested_at is None

    start_table = app.state.table_service.open_table(
        host.id,
        "81001",
        setup["scenario"].share_code,
        now=NOW,
    )
    app.state.table_service.invite(host.id, start_table.id, "82003", now=NOW)
    host_card = app.state.card_service.create_card(
        host.id,
        series_id=setup["series"].id,
        name="Host Hero",
        sheet={},
        rule_version_ref=setup["rule_v1"].id,
        now=NOW,
    )
    app.state.card_service.assign_card(host.id, start_table.id, host_card.id, now=NOW)
    app.state.card_service.set_ready(host.id, start_table.id, True, now=NOW)
    app.state.table_deadline_scheduler.tick(NOW + timedelta(days=7))
    forced = host_client.post(
        f"/platform/api/tables/{start_table.id}/decide",
        json={"action": "start_without_unready"},
    )
    assert forced.status_code == 200
    assert forced.json()["status"] == "active"
    player_seat = app.state.play_table_seat_store.get_by_player(
        start_table.id,
        setup["player"].id,
    )
    assert player_seat.invite_status == "removed"

    cancel_table = app.state.table_service.open_table(
        host.id,
        "81001",
        setup["scenario"].share_code,
        now=NOW,
    )
    app.state.table_deadline_scheduler.tick(NOW + timedelta(days=7))
    cancelled = host_client.post(
        f"/platform/api/tables/{cancel_table.id}/decide",
        json={"action": "cancel"},
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"


def test_scenario_payloads_expose_share_code_to_author_and_library(tmp_path):
    setup = _setup(tmp_path)

    works = setup["host_client"].get("/platform/api/library/scenarios")
    assert works.status_code == 200
    scenario = next(
        item for item in works.json()["scenarios"] if item["id"] == setup["scenario"].id
    )
    assert scenario["shareCode"] == setup["scenario"].share_code


def test_node_preparation_working_copy_safety_and_version_spectrum(tmp_path):
    setup = _setup(tmp_path)
    table = setup["table"]
    player_client = setup["player_client"]
    assert (
        player_client.post(
            f"/platform/api/tables/{table.id}/respond", json={"accept": True}
        ).status_code
        == 200
    )
    card = setup["app"].state.card_service.create_card(
        setup["player"].id,
        series_id=setup["series"].id,
        name="Tree Hero",
        sheet={"resolve": 2},
        rule_version_ref=setup["rule_v1"].id,
        now=NOW,
    )
    nodes = player_client.get(f"/platform/api/tables/{table.id}/usable-nodes")
    assert nodes.status_code == 200
    root = next(item for item in nodes.json()["nodes"] if item["cardId"] == card.id)
    rule_package = setup["app"].state.library_service.content_packages.get(
        setup["rule_v1"].package_id
    )
    expected_rule_version = _package_payload(setup["rule_v1"], rule_package)
    assert root["scenarioVersionId"] is None
    assert root["versionSpectrum"] is None
    assert root["ruleVersionRef"] == setup["rule_v1"].id
    assert root["ruleVersion"] == expected_rule_version
    entered = player_client.post(
        f"/platform/api/tables/{table.id}/enter-with-node",
        json={"nodeId": root["id"]},
    )
    assert entered.status_code == 200
    assert entered.json()["workingCopy"]["sourceNode"]["ruleVersion"] == expected_rule_version
    revision = entered.json()["workingCopy"]["revision"]
    edited = player_client.post(
        f"/platform/api/tables/{table.id}/working-copy",
        json={"sheet": {"resolve": 4}, "expectedRevision": revision},
    )
    assert edited.status_code == 200
    assert edited.json()["workingCopy"]["sheet"] == {"resolve": 4}
    assert edited.json()["seat"]["ready"] is False
    safety = player_client.post(
        f"/platform/api/tables/{table.id}/safety", json={"text": "No spiders"}
    )
    assert safety.status_code == 200
    assert (
        player_client.get(f"/platform/api/tables/{table.id}/safety").json()["text"] == "No spiders"
    )
    console = setup["host_client"].get(f"/platform/api/tables/{table.id}/console")
    assert console.status_code == 200
    assert console.json()["table"]["ruleStackPackages"][0]["id"] == setup["rule_v1"].id
    merged = setup["host_client"].get(f"/platform/api/tables/{table.id}/safety-merged")
    assert merged.status_code == 200
    assert merged.json()["items"] == ["No spiders"]
    assert "playerAccountId" not in merged.text
    detail = setup["host_client"].get(f"/platform/api/library/scenarios/{setup['scenario'].id}")
    assert detail.status_code == 200
    assert detail.json()["versions"][0]["ruleStackPackages"][0]["id"] == setup["rule_v1"].id


def test_node_payload_batch_primes_source_spectra_and_reuses_request_cache(
    tmp_path,
    monkeypatch,
):
    setup = _setup(tmp_path)
    app = setup["app"]
    scenario_v1 = app.state.library_service.scenarios.get_version(
        setup["table"].scenario_version_id
    )
    assert scenario_v1 is not None
    background, background_v1 = _publish_package(
        setup,
        "Node Background",
        "background",
        False,
        4,
    )
    scenario_v2 = app.state.library_service.publish_scenario_version(
        setup["author"].id,
        setup["scenario"].id,
        rule_stack=[setup["rule_v2"].id],
        background_stack=[background_v1.id],
        min_players=2,
        max_players=4,
        artifact_id=None,
        migration_notes="Second node spectrum.",
        now=NOW + timedelta(minutes=5),
    )
    first_card = app.state.card_service.create_card(
        setup["player"].id,
        series_id=setup["series"].id,
        name="Historical Node Hero",
        sheet={"resolve": 2},
        rule_version_ref=setup["rule_v1"].id,
        now=NOW,
        source_scenario_version_id=scenario_v1.id,
    )
    second_card = app.state.card_service.create_card(
        setup["player"].id,
        series_id=setup["series"].id,
        name="Current Node Hero",
        sheet={"resolve": 3},
        rule_version_ref=setup["rule_v2"].id,
        now=NOW + timedelta(minutes=1),
        source_scenario_version_id=scenario_v2.id,
    )
    [first_root] = app.state.card_node_store.tree_for_card(first_card.id)
    [second_root] = app.state.card_node_store.tree_for_card(second_card.id)
    calls = {"scenarios": [], "versions": [], "packages": []}
    original_scenario_versions_by_id = ScenarioStore.versions_by_id
    original_versions_by_id = ContentPackageStore.versions_by_id
    original_packages_by_id = ContentPackageStore.packages_by_id

    def counted_scenario_versions_by_id(store, version_ids):
        calls["scenarios"].append(list(version_ids))
        return original_scenario_versions_by_id(store, version_ids)

    def counted_versions_by_id(store, version_ids):
        calls["versions"].append(list(version_ids))
        return original_versions_by_id(store, version_ids)

    def counted_packages_by_id(store, package_ids):
        calls["packages"].append(list(package_ids))
        return original_packages_by_id(store, package_ids)

    monkeypatch.setattr(ScenarioStore, "versions_by_id", counted_scenario_versions_by_id)
    monkeypatch.setattr(ContentPackageStore, "versions_by_id", counted_versions_by_id)
    monkeypatch.setattr(ContentPackageStore, "packages_by_id", counted_packages_by_id)
    request = Request({"type": "http", "app": app})

    _prime_node_payloads(request, setup["table"], [first_root, second_root])
    first = _node_payload(request, first_root, card=first_card)
    second = _node_payload(request, second_root, card=second_card)
    assert _node_payload(request, first_root, card=first_card) == first
    assert _node_payload(request, second_root, card=second_card) == second

    assert first["scenarioVersionId"] == scenario_v1.id
    assert first["versionSpectrum"] == {
        "scenarioVersion": {
            "id": scenario_v1.id,
            "version": scenario_v1.version,
            "migrationNotes": None,
            "majorUpgrade": False,
            "preservePrevious": False,
        },
        "ruleStack": [
            _package_payload(
                setup["rule_v1"],
                app.state.library_service.content_packages.get(setup["rule_v1"].package_id),
            )
        ],
        "backgroundStack": [],
    }
    assert second["scenarioVersionId"] == scenario_v2.id
    assert second["versionSpectrum"] == {
        "scenarioVersion": {
            "id": scenario_v2.id,
            "version": scenario_v2.version,
            "migrationNotes": "Second node spectrum.",
            "majorUpgrade": False,
            "preservePrevious": False,
        },
        "ruleStack": [
            _package_payload(
                setup["rule_v2"],
                app.state.library_service.content_packages.get(setup["rule_v2"].package_id),
            )
        ],
        "backgroundStack": [_package_payload(background_v1, background)],
    }
    assert len(calls["scenarios"]) == 1
    assert set(calls["scenarios"][0]) == {scenario_v1.id, scenario_v2.id}
    assert len(calls["versions"]) == 1
    assert set(calls["versions"][0]) == {
        setup["rule_v1"].id,
        setup["rule_v2"].id,
        background_v1.id,
    }
    assert len(calls["packages"]) == 1


def test_node_listing_queries_are_batched_across_memorial_forest_and_rule_stack(
    tmp_path,
):
    setup = _setup(tmp_path, min_players=1)
    app = setup["app"]
    client = setup["host_client"]
    first_scenario_version = app.state.library_service.scenarios.get_version(
        setup["table"].scenario_version_id
    )
    assert first_scenario_version is not None
    first_card = app.state.card_service.create_card(
        setup["host"].id,
        series_id=setup["series"].id,
        name="First Memorial",
        sheet={"resolve": 1},
        rule_version_ref=setup["rule_v1"].id,
        now=NOW,
        source_scenario_version_id=first_scenario_version.id,
    )

    baseline_profiles = {}
    for route in ("usable-nodes", "preparation"):
        with _select_statements(app.state.engine) as statements:
            response = client.get(f"/platform/api/tables/{setup['table'].id}/{route}")
        assert response.status_code == 200
        baseline_profiles[route] = statements

    first_package = app.state.library_service.content_packages.get(setup["rule_v1"].package_id)
    assert first_package is not None
    historical_rules = [(setup["rule_v1"], first_package, first_scenario_version)]
    active_rule_versions = [setup["rule_v2"]]
    for index in range(8):
        package = app.state.library_service.create_content_package(
            setup["author"].id,
            name=f"Stack Rule {index + 2}",
            kind="rule",
            overlay=False,
            series_id=setup["series"].id,
            now=NOW + timedelta(minutes=index + 2),
        )
        historical = app.state.library_service.publish_content_package_version(
            setup["author"].id,
            package.id,
            artifact_id=None,
            migration_notes=f"Historical step {index + 2}",
            now=NOW + timedelta(minutes=index + 10),
        )
        active = app.state.library_service.publish_content_package_version(
            setup["author"].id,
            package.id,
            artifact_id=None,
            migration_notes=f"Active step {index + 2}",
            now=NOW + timedelta(minutes=index + 20),
        )
        historical_scenario_version = app.state.library_service.publish_scenario_version(
            setup["author"].id,
            setup["scenario"].id,
            rule_stack=[historical.id],
            background_stack=[],
            min_players=1,
            max_players=4,
            artifact_id=None,
            migration_notes=f"Historical node source {index + 2}",
            now=NOW + timedelta(minutes=index + 30),
        )
        historical_rules.append((historical, package, historical_scenario_version))
        active_rule_versions.append(active)

    roots_and_children = []
    expected_rule_payloads = {}
    expected_scenario_version_ids = {}
    first_root = app.state.card_node_store.tree_for_card(first_card.id)[0]
    first_child = app.state.card_node_store.create_child(
        card_id=first_card.id,
        parent_id=first_root.id,
        sheet={"resolve": 2},
        rule_version_ref=setup["rule_v1"].id,
        kind="settled",
        source_table_id=setup["table"].id,
        experience=[{"summary": "first table"}],
        now=NOW + timedelta(hours=2),
    )
    roots_and_children.append((first_root, first_child))
    first_rule_payload = _package_payload(setup["rule_v1"], first_package)
    expected_rule_payloads[first_root.id] = first_rule_payload
    expected_rule_payloads[first_child.id] = first_rule_payload
    expected_scenario_version_ids[first_root.id] = first_scenario_version.id
    expected_scenario_version_ids[first_child.id] = None
    for index in range(8):
        historical, package, historical_scenario_version = historical_rules[index + 1]
        card = app.state.card_service.create_card(
            setup["host"].id,
            series_id=setup["series"].id,
            name=f"Memorial {index + 2}",
            sheet={"resolve": index + 2},
            rule_version_ref=historical.id,
            now=NOW + timedelta(hours=1, minutes=index),
            source_scenario_version_id=historical_scenario_version.id,
        )
        root = app.state.card_node_store.tree_for_card(card.id)[0]
        child = app.state.card_node_store.create_child(
            card_id=card.id,
            parent_id=root.id,
            sheet={"resolve": index + 3},
            rule_version_ref=historical.id,
            kind="settled",
            source_table_id=setup["table"].id,
            experience=[{"summary": f"table {index + 2}"}],
            now=NOW + timedelta(hours=2, minutes=index + 1),
        )
        roots_and_children.append((root, child))
        rule_payload = _package_payload(historical, package)
        expected_rule_payloads[root.id] = rule_payload
        expected_rule_payloads[child.id] = rule_payload
        expected_scenario_version_ids[root.id] = historical_scenario_version.id
        expected_scenario_version_ids[child.id] = None

    expanded_scenario_version = app.state.library_service.publish_scenario_version(
        setup["author"].id,
        setup["scenario"].id,
        rule_stack=[version.id for version in active_rule_versions],
        background_stack=[],
        min_players=1,
        max_players=4,
        artifact_id=None,
        migration_notes=None,
        now=NOW + timedelta(hours=3),
    )
    expanded_table = app.state.table_service.open_table(
        setup["host"].id,
        "81001",
        setup["scenario"].share_code,
        now=NOW + timedelta(hours=4),
    )
    assert expanded_table.scenario_version_id == expanded_scenario_version.id

    expanded_responses = {}
    expanded_profiles = {}
    for route in ("usable-nodes", "preparation"):
        with _select_statements(app.state.engine) as statements:
            response = client.get(f"/platform/api/tables/{expanded_table.id}/{route}")
        assert response.status_code == 200
        expanded_responses[route] = response.json()
        expanded_profiles[route] = statements

    usable_payload = expanded_responses["usable-nodes"]
    preparation_payload = expanded_responses["preparation"]
    assert usable_payload["nodes"] == preparation_payload["usableNodes"]
    expected_node_ids = [node.id for pair in roots_and_children for node in pair]
    assert [node["id"] for node in usable_payload["nodes"]] == expected_node_ids
    assert [node["id"] for node in preparation_payload["usableNodes"]] == expected_node_ids
    assert preparation_payload["usableCards"] == []
    assert [item["id"] for item in usable_payload["table"]["ruleStackPackages"]] == [
        version.id for version in active_rule_versions
    ]
    by_id = {node["id"]: node for node in usable_payload["nodes"]}
    for root, child in roots_and_children:
        assert by_id[root.id]["isLeaf"] is False
        assert by_id[root.id]["childIds"] == [child.id]
        assert by_id[child.id]["isLeaf"] is True
        assert by_id[root.id]["needsAdaptation"] is True
        assert by_id[child.id]["needsAdaptation"] is True
        assert by_id[root.id]["ruleVersion"] == expected_rule_payloads[root.id]
        assert by_id[child.id]["ruleVersion"] == expected_rule_payloads[child.id]
        assert by_id[root.id]["scenarioVersionId"] == expected_scenario_version_ids[root.id]
        assert by_id[child.id]["scenarioVersionId"] == expected_scenario_version_ids[child.id]

    assert len({by_id[root.id]["scenarioVersionId"] for root, _child in roots_and_children}) == len(
        roots_and_children
    )

    for route in ("usable-nodes", "preparation"):
        baseline = baseline_profiles[route]
        expanded = expanded_profiles[route]
        assert len(expanded) <= len(baseline) + 1, (
            route,
            len(baseline),
            len(expanded),
        )
        for table_name in (
            "card_nodes",
            "content_package_versions",
            "content_packages",
            "scenario_versions",
        ):
            baseline_count = _table_select_count(baseline, table_name)
            expanded_count = _table_select_count(expanded, table_name)
            assert baseline_count > 0, (route, table_name, baseline)
            assert expanded_count <= baseline_count + 1, (
                route,
                table_name,
                baseline_count,
                expanded_count,
            )


@pytest.mark.parametrize(
    "operation",
    [
        "read-working-copy",
        "enter-with-node",
        "save-working-copy",
        "adapt-working-copy",
        "upgrade-card",
    ],
)
def test_working_copy_responses_batch_source_version_spectrum_queries(
    tmp_path,
    operation,
):
    setup = _setup(tmp_path, min_players=1)
    app = setup["app"]
    client = setup["host_client"]
    baseline_scenario_version = app.state.library_service.scenarios.get_version(
        setup["table"].scenario_version_id
    )
    assert baseline_scenario_version is not None

    expanded_rule_versions = []
    expanded_background_versions = []
    for index in range(6):
        _, rule_version = _publish_package(
            setup,
            f"Working Copy History Rule {index + 1}",
            "rule",
            False,
            10 + index * 4,
        )
        _, background_version = _publish_package(
            setup,
            f"Working Copy History Overlay {index + 1}",
            "background",
            True,
            12 + index * 4,
        )
        expanded_rule_versions.append(rule_version)
        expanded_background_versions.append(background_version)
    _, base_background_version = _publish_package(
        setup,
        "Working Copy History Base",
        "background",
        False,
        40,
    )
    expanded_scenario_version = app.state.library_service.publish_scenario_version(
        setup["author"].id,
        setup["scenario"].id,
        rule_stack=[
            setup["rule_v1"].id,
            *[version.id for version in expanded_rule_versions],
        ],
        background_stack=[
            *[version.id for version in expanded_background_versions],
            base_background_version.id,
        ],
        min_players=1,
        max_players=4,
        artifact_id=None,
        migration_notes="Expanded working-copy source spectrum.",
        now=NOW + timedelta(minutes=50),
    )
    baseline_card = app.state.card_service.create_card(
        setup["host"].id,
        series_id=setup["series"].id,
        name="Baseline Working Copy",
        sheet={"resolve": 1},
        rule_version_ref=setup["rule_v1"].id,
        now=NOW + timedelta(minutes=51),
        source_scenario_version_id=baseline_scenario_version.id,
    )
    expanded_card = app.state.card_service.create_card(
        setup["host"].id,
        series_id=setup["series"].id,
        name="Expanded Working Copy",
        sheet={"resolve": 2},
        rule_version_ref=setup["rule_v1"].id,
        now=NOW + timedelta(minutes=52),
        source_scenario_version_id=expanded_scenario_version.id,
    )
    current_scenario_version = app.state.library_service.publish_scenario_version(
        setup["author"].id,
        setup["scenario"].id,
        rule_stack=[setup["rule_v1"].id, setup["rule_v2"].id],
        background_stack=[],
        min_players=1,
        max_players=4,
        artifact_id=None,
        migration_notes="Current compact spectrum.",
        now=NOW + timedelta(minutes=53),
    )

    cases = []
    for index, card in enumerate((baseline_card, expanded_card)):
        table = app.state.table_service.open_table(
            setup["host"].id,
            "81001",
            setup["scenario"].share_code,
            now=NOW + timedelta(minutes=54 + index),
        )
        assert table.scenario_version_id == current_scenario_version.id
        [source_node] = app.state.card_node_store.tree_for_card(card.id)
        cases.append((table, card, source_node))

    def request_working_copy(table, card, source_node):
        if operation == "enter-with-node":
            return client.post(
                f"/platform/api/tables/{table.id}/enter-with-node",
                json={"nodeId": source_node.id},
            )
        seat = app.state.card_service.enter_with_node(
            setup["host"].id,
            table.id,
            source_node.id,
            now=NOW + timedelta(hours=1),
        )
        if operation == "read-working-copy":
            return client.get(f"/platform/api/tables/{table.id}/working-copy")
        if operation == "save-working-copy":
            return client.post(
                f"/platform/api/tables/{table.id}/working-copy",
                json={
                    "sheet": {"resolve": 3},
                    "expectedRevision": seat.working_revision,
                },
            )
        payload = {
            "sheet": {"resolve": 4},
            "targetVersionId": setup["rule_v2"].id,
            "expectedRevision": seat.working_revision,
        }
        if operation == "upgrade-card":
            payload["cardId"] = card.id
            return client.post(
                f"/platform/api/tables/{table.id}/upgrade-card",
                json=payload,
            )
        return client.post(
            f"/platform/api/tables/{table.id}/adapt",
            json=payload,
        )

    profiles = []
    responses = []
    for table, card, source_node in cases:
        with _select_statements(app.state.engine) as statements:
            response = request_working_copy(table, card, source_node)
        assert response.status_code == 200
        profiles.append(statements)
        responses.append(response.json())

    baseline_response, expanded_response = responses
    assert len(baseline_response["workingCopy"]["sourceNode"]["versionSpectrum"]["ruleStack"]) == 1
    assert len(
        expanded_response["workingCopy"]["sourceNode"]["versionSpectrum"]["ruleStack"]
    ) == 1 + len(expanded_rule_versions)
    assert len(
        expanded_response["workingCopy"]["sourceNode"]["versionSpectrum"]["backgroundStack"]
    ) == 1 + len(expanded_background_versions)

    baseline_profile, expanded_profile = profiles
    for table_name in ("content_package_versions", "content_packages"):
        baseline_count = _table_select_count(baseline_profile, table_name)
        expanded_count = _table_select_count(expanded_profile, table_name)
        assert baseline_count > 0, (operation, table_name, baseline_profile)
        assert expanded_count <= baseline_count + 1, (
            operation,
            table_name,
            baseline_count,
            expanded_count,
        )


def test_card_assist_and_fork_routes_hide_nonparticipants(tmp_path):
    setup = _setup(tmp_path)
    table = setup["table"]
    player_client = setup["player_client"]
    outsider_client = setup["outsider_client"]
    assert (
        player_client.post(
            f"/platform/api/tables/{table.id}/respond", json={"accept": True}
        ).status_code
        == 200
    )
    assert player_client.get(f"/platform/api/tables/{table.id}/card-assist").json() == {
        "messages": [],
        "cardDraft": None,
    }
    assert outsider_client.get(f"/platform/api/tables/{table.id}/card-assist").status_code == 404
    assert outsider_client.get(f"/platform/api/tables/{table.id}/safety").status_code == 404


def test_working_copy_revision_is_required_and_upgrade_card_checks_identity(tmp_path):
    setup = _setup(tmp_path)
    table = setup["table"]
    client = setup["player_client"]
    assert (
        client.post(f"/platform/api/tables/{table.id}/respond", json={"accept": True}).status_code
        == 200
    )
    created = client.post(
        f"/platform/api/tables/{table.id}/cards",
        json={"name": "CAS Hero", "sheet": {"resolve": 2}, "ruleVersionRef": setup["rule_v1"].id},
    )
    assert created.status_code == 201
    missing = client.post(
        f"/platform/api/tables/{table.id}/working-copy", json={"sheet": {"resolve": 3}}
    )
    assert missing.status_code == 422
    stale = client.post(
        f"/platform/api/tables/{table.id}/working-copy",
        json={"sheet": {"resolve": 3}, "expectedRevision": 0},
    )
    assert stale.status_code == 400
    stale_adapt = client.post(
        f"/platform/api/tables/{table.id}/adapt",
        json={
            "sheet": {"resolve": 3},
            "targetVersionId": setup["rule_v1"].id,
            "expectedRevision": 0,
        },
    )
    assert stale_adapt.status_code == 400
    current = client.post(
        f"/platform/api/tables/{table.id}/working-copy",
        json={"sheet": {"resolve": 3}, "expectedRevision": 1},
    )
    assert current.status_code == 200
    assert (
        client.post(
            f"/platform/api/tables/{table.id}/upgrade-card",
            json={
                "sheet": {"resolve": 4},
                "targetVersionId": setup["rule_v1"].id,
                "expectedRevision": 2,
            },
        ).status_code
        == 422
    )
    other = setup["app"].state.card_service.create_card(
        setup["player"].id,
        series_id=setup["series"].id,
        name="Other Hero",
        sheet={"resolve": 9},
        rule_version_ref=setup["rule_v1"].id,
        now=NOW,
    )
    wrong = client.post(
        f"/platform/api/tables/{table.id}/upgrade-card",
        json={
            "cardId": other.id,
            "sheet": {"resolve": 4},
            "targetVersionId": setup["rule_v1"].id,
            "expectedRevision": 2,
        },
    )
    assert wrong.status_code == 400
    assert (
        setup["app"].state.play_table_seat_store.get_by_player(table.id, setup["player"].id).card_id
        == created.json()["card"]["id"]
    )


def test_card_assist_fork_and_adaptation_routes_preserve_contracts(tmp_path):
    setup = _setup(tmp_path, fake_build_response="A concise card guide.")
    table = setup["table"]
    client = setup["player_client"]
    assert (
        client.post(f"/platform/api/tables/{table.id}/respond", json={"accept": True}).status_code
        == 200
    )
    assist = client.post(
        f"/platform/api/tables/{table.id}/card-assist", json={"text": "Suggest a grounded motive."}
    )
    assert assist.status_code == 200
    assert assist.json()["message"]["role"] == "assistant"
    history = client.get(f"/platform/api/tables/{table.id}/card-assist")
    assert [message["role"] for message in history.json()["messages"]] == ["user", "assistant"]
    created = client.post(
        f"/platform/api/tables/{table.id}/cards",
        json={"name": "Depth Hero", "sheet": {"resolve": 2}, "ruleVersionRef": setup["rule_v1"].id},
    )
    assert created.status_code == 201
    options = client.get(f"/platform/api/tables/{table.id}/upgrade-options")
    assert options.status_code == 200
    assert options.json()["options"][0]["targetVersion"]["id"] == setup["rule_v1"].id
    adapted = client.post(
        f"/platform/api/tables/{table.id}/adapt",
        json={
            "sheet": {"resolve": 3},
            "targetVersionId": setup["rule_v1"].id,
            "expectedRevision": 1,
        },
    )
    assert adapted.status_code == 200
    upgraded = client.post(
        f"/platform/api/tables/{table.id}/upgrade-card",
        json={
            "cardId": created.json()["card"]["id"],
            "sheet": {"resolve": 4},
            "targetVersionId": setup["rule_v1"].id,
            "expectedRevision": 2,
        },
    )
    assert upgraded.status_code == 200
    source_before = setup["app"].state.character_card_store.get(created.json()["card"]["id"]).sheet
    forked = client.post(
        f"/platform/api/tables/{table.id}/fork-card",
        json={
            "sourceCardId": created.json()["card"]["id"],
            "name": "Forked Depth Hero",
            "sheet": {"resolve": 8},
        },
    )
    assert forked.status_code == 201
    assert forked.json()["forkedFrom"] == created.json()["card"]["id"]
    assert (
        setup["app"].state.character_card_store.get(created.json()["card"]["id"]).sheet
        == source_before
    )


def test_card_sheet_limit_covers_create_working_copy_adapt_upgrade_and_fork(tmp_path):
    setup = _setup(tmp_path)
    table = setup["table"]
    client = setup["player_client"]
    assert (
        client.post(
            f"/platform/api/tables/{table.id}/respond",
            json={"accept": True},
        ).status_code
        == 200
    )

    def sheet_with_size(byte_size: int) -> dict:
        empty_size = len(
            json.dumps(
                {"text": ""},
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
        )
        content_size = byte_size - empty_size
        sheet = {"text": "界" * (content_size // 3) + "x" * (content_size % 3)}
        assert (
            len(json.dumps(sheet, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
            == byte_size
        )
        return sheet

    boundary_sheet = sheet_with_size(64 * 1024)
    oversized_sheet = sheet_with_size((64 * 1024) + 1)
    created = client.post(
        f"/platform/api/tables/{table.id}/cards",
        json={
            "name": "Boundary Hero",
            "sheet": boundary_sheet,
            "ruleVersionRef": setup["rule_v1"].id,
        },
    )
    assert created.status_code == 201
    rejected_create = client.post(
        f"/platform/api/tables/{table.id}/cards",
        json={
            "name": "Oversized Hero",
            "sheet": oversized_sheet,
            "ruleVersionRef": setup["rule_v1"].id,
        },
    )
    assert rejected_create.status_code == 400
    assert rejected_create.json() == {"detail": "card_sheet_too_large"}

    card_id = created.json()["card"]["id"]
    write_cases = [
        (
            "working-copy",
            lambda sheet, revision: {
                "sheet": sheet,
                "expectedRevision": revision,
            },
        ),
        (
            "adapt",
            lambda sheet, revision: {
                "sheet": sheet,
                "targetVersionId": setup["rule_v1"].id,
                "expectedRevision": revision,
            },
        ),
        (
            "upgrade-card",
            lambda sheet, revision: {
                "cardId": card_id,
                "sheet": sheet,
                "targetVersionId": setup["rule_v1"].id,
                "expectedRevision": revision,
            },
        ),
    ]
    revision = created.json()["seat"]["workingRevision"]
    for endpoint, payload in write_cases:
        accepted = client.post(
            f"/platform/api/tables/{table.id}/{endpoint}",
            json=payload(boundary_sheet, revision),
        )
        assert accepted.status_code == 200
        revision = accepted.json()["workingCopy"]["revision"]
        rejected = client.post(
            f"/platform/api/tables/{table.id}/{endpoint}",
            json=payload(oversized_sheet, revision),
        )
        assert rejected.status_code == 400
        assert rejected.json() == {"detail": "card_sheet_too_large"}

    fork_payload = {
        "sourceCardId": card_id,
        "name": "Boundary Fork",
        "sheet": boundary_sheet,
    }
    accepted_fork = client.post(
        f"/platform/api/tables/{table.id}/fork-card",
        json=fork_payload,
    )
    assert accepted_fork.status_code == 201
    rejected_fork = client.post(
        f"/platform/api/tables/{table.id}/fork-card",
        json={**fork_payload, "name": "Oversized Fork", "sheet": oversized_sheet},
    )
    assert rejected_fork.status_code == 400
    assert rejected_fork.json() == {"detail": "card_sheet_too_large"}


def test_targeted_card_assist_injects_server_recomputed_migration_context(tmp_path):
    setup = _setup(tmp_path, fake_build_response="A concise adaptation guide.")
    app = setup["app"]
    context = _targeted_assist_table(setup)
    target = context["target"]
    package = context["package"]
    assert package is not None

    response = setup["host_client"].post(
        f"/platform/api/tables/{context['table'].id}/card-assist",
        json={
            "text": "Propose the exact migration.",
            "targetVersionId": target.id,
            "expectedRevision": context["revision"],
        },
    )

    assert response.status_code == 200
    [request] = app.state.model_provider.inner.requests
    system_context = request.messages[0]["content"]
    assert f"Target version ID: {target.id}" in system_context
    assert f"Target package ID: {package.id}" in system_context
    assert "Target package name: Platform Rules" in system_context
    assert f"Target package version: {target.version}" in system_context
    first_step = system_context.index("v2: Changed rules")
    second_step = system_context.index(f"v{target.version}: Rebuild derived defenses.")
    assert first_step < second_step


def test_targeted_card_assist_rejects_stale_unpinned_and_client_supplied_context(tmp_path):
    setup = _setup(tmp_path, fake_build_response="Do not call this response.")
    context = _targeted_assist_table(setup)
    app = setup["app"]
    endpoint = f"/platform/api/tables/{context['table'].id}/card-assist"
    stale = setup["host_client"].post(
        endpoint,
        json={
            "text": "Use a stale working copy.",
            "targetVersionId": context["target"].id,
            "expectedRevision": context["revision"] - 1,
        },
    )
    unpinned = app.state.library_service.publish_content_package_version(
        setup["author"].id,
        context["package"].id,
        artifact_id=None,
        migration_notes="Not pinned to the table.",
        now=NOW + timedelta(minutes=5),
    )

    unpinned_response = setup["host_client"].post(
        endpoint,
        json={
            "text": "Use an unpinned target.",
            "targetVersionId": unpinned.id,
            "expectedRevision": context["revision"],
        },
    )
    injected_response = setup["host_client"].post(
        endpoint,
        json={
            "text": "Trust these client steps.",
            "targetVersionId": context["target"].id,
            "expectedRevision": context["revision"],
            "migrationSteps": [{"version": 999, "migrationNotes": "CLIENT_CANARY"}],
        },
    )

    assert stale.status_code == 400
    assert stale.json() == {"detail": "card_adaptation_context_changed"}
    assert unpinned_response.status_code == 400
    assert unpinned_response.json() == {"detail": "card_upgrade_target_invalid"}
    assert injected_response.status_code == 422
    assert app.state.model_provider.inner.requests == []
    assert setup["host_client"].get(endpoint).json()["messages"] == []


def test_targeted_card_assist_revision_race_persists_no_exchange(tmp_path):
    class DelayedProvider:
        def __init__(self):
            self.requests = []
            self.started = Event()
            self.release = Event()

        async def complete(self, request):
            self.requests.append(request)
            self.started.set()
            await asyncio.to_thread(self.release.wait)
            return ModelResponse(text="A now-stale adaptation proposal.")

    setup = _setup(tmp_path)
    context = _targeted_assist_table(setup)
    delayed = DelayedProvider()
    setup["app"].state.card_assist_service = replace(
        setup["app"].state.card_assist_service,
        provider=delayed,
    )

    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(
            setup["host_client"].post,
            f"/platform/api/tables/{context['table'].id}/card-assist",
            json={
                "text": "Propose against this revision.",
                "targetVersionId": context["target"].id,
                "expectedRevision": context["revision"],
            },
        )
        assert delayed.started.wait(timeout=2)
        setup["app"].state.card_service.update_working_copy(
            setup["host"].id,
            context["table"].id,
            {"resolve": 4},
            expected_revision=context["revision"],
            now=NOW + timedelta(minutes=5),
        )
        delayed.release.set()
        response = pending.result(timeout=5)

    assert response.status_code == 400
    assert response.json() == {"detail": "card_adaptation_context_changed"}
    assert len(delayed.requests) == 1
    assert (
        setup["host_client"]
        .get(f"/platform/api/tables/{context['table'].id}/card-assist")
        .json()["messages"]
        == []
    )


def test_upgrade_options_major_adapt_and_non_leaf_entry_http_contract(tmp_path):
    setup = _setup(tmp_path)
    context = _targeted_assist_table(setup, major_upgrade=True)
    client = setup["host_client"]
    table_id = context["table"].id

    options = client.get(
        f"/platform/api/tables/{table_id}/upgrade-options",
        params={"targetVersionId": context["target"].id},
    )

    assert options.status_code == 200
    assert options.json()["targetVersion"] == {
        "id": context["target"].id,
        "packageId": context["package"].id,
        "name": "Platform Rules",
        "version": context["target"].version,
        "majorUpgrade": True,
        "preservePrevious": True,
    }
    assert options.json()["migrationChain"] == {
        "crossPackage": False,
        "steps": [
            {"version": 2, "migrationNotes": "Changed rules"},
            {
                "version": context["target"].version,
                "migrationNotes": "Rebuild derived defenses.",
            },
        ],
    }
    unpinned = setup["app"].state.library_service.publish_content_package_version(
        setup["author"].id,
        context["package"].id,
        artifact_id=None,
        migration_notes="Not part of this table.",
        now=NOW + timedelta(minutes=5),
    )
    rejected = client.get(
        f"/platform/api/tables/{table_id}/upgrade-options",
        params={"targetVersionId": unpinned.id},
    )
    assert rejected.status_code == 400
    assert rejected.json() == {"detail": "card_upgrade_target_invalid"}

    adapted = client.post(
        f"/platform/api/tables/{table_id}/adapt",
        json={
            "sheet": {"resolve": 5},
            "targetVersionId": context["target"].id,
            "expectedRevision": context["revision"],
        },
    )
    assert adapted.status_code == 200
    assert adapted.json()["targetVersion"]["majorUpgrade"] is True
    assert adapted.json()["migrationChain"] == options.json()["migrationChain"]
    assert adapted.json()["workingCopy"]["sourceNode"]["kind"] == "major-fork"
    nodes = client.get(f"/platform/api/tables/{table_id}/usable-nodes")
    root = next(
        node
        for node in nodes.json()["nodes"]
        if node["cardId"] == context["cardId"] and node["parentId"] is None
    )
    assert root["isLeaf"] is False
    entered = client.post(
        f"/platform/api/tables/{table_id}/enter-with-node",
        json={"nodeId": root["id"]},
    )
    assert entered.status_code == 200
    assert entered.json()["workingCopy"]["sourceNodeId"] == root["id"]


def _assert_version_spectrum(payload, spectrum, *, direct_scenario_version):
    if direct_scenario_version:
        assert payload["scenarioVersion"] == spectrum["scenarioVersion"]
    assert payload["ruleStack"] == spectrum["ruleStack"]
    assert payload["backgroundStack"] == spectrum["backgroundStack"]
    assert payload["ruleStackPackages"] == spectrum["rulePackages"]
    assert payload["backgroundStackPackages"] == spectrum["backgroundPackages"]
    assert payload["versionSpectrum"] == {
        "scenarioVersion": spectrum["scenarioVersion"],
        "ruleStack": spectrum["rulePackages"],
        "backgroundStack": spectrum["backgroundPackages"],
    }


def test_preparation_console_and_library_preserve_complete_version_spectrum(tmp_path):
    setup = _setup(tmp_path)
    spectrum = _targeted_assist_table(setup, include_backgrounds=True)
    table_id = spectrum["table"].id
    preparation = setup["host_client"].get(f"/platform/api/tables/{table_id}/preparation")
    console = setup["host_client"].get(f"/platform/api/tables/{table_id}/console")
    library = setup["host_client"].get(f"/platform/api/library/scenarios/{setup['scenario'].id}")

    assert preparation.status_code == 200
    assert console.status_code == 200
    assert library.status_code == 200
    for table_payload in (preparation.json()["table"], console.json()["table"]):
        _assert_version_spectrum(table_payload, spectrum, direct_scenario_version=True)
    library_version = next(
        version
        for version in library.json()["versions"]
        if version["id"] == spectrum["scenarioVersion"]["id"]
    )
    _assert_version_spectrum(library_version, spectrum, direct_scenario_version=False)


def test_terminal_table_reopen_http_delivers_roster_and_accepts_both_card_choices(
    tmp_path,
    monkeypatch,
):
    setup = _setup(tmp_path)
    app = setup["app"]
    source = _ready_phase4_table(setup)
    assert setup["host_client"].post(f"/platform/api/tables/{source.id}/start").status_code == 200
    app.state.table_settlement_service.settle(
        setup["host"].id,
        source.id,
        kind="settled",
        ending_narrative=None,
        now=NOW,
    )
    player_source_seat = app.state.play_table_seat_store.get_by_player(
        source.id,
        setup["player"].id,
    )
    player_current = next(
        node
        for node in app.state.card_node_store.tree_for_card(player_source_seat.card_id)
        if node.source_table_id == source.id and node.kind == "settled"
    )

    database_threads = []
    table_store_type = type(app.state.play_table_store)
    seat_store_type = type(app.state.play_table_seat_store)
    account_store_type = type(app.state.account_store)
    original_table_get = table_store_type.get
    original_set_reachable = seat_store_type.set_reachable
    original_account_get = account_store_type.get_by_id

    def tracked_table_get(self, *args, **kwargs):
        database_threads.append(get_ident())
        return original_table_get(self, *args, **kwargs)

    def tracked_set_reachable(self, *args, **kwargs):
        database_threads.append(get_ident())
        return original_set_reachable(self, *args, **kwargs)

    def tracked_account_get(self, *args, **kwargs):
        database_threads.append(get_ident())
        return original_account_get(self, *args, **kwargs)

    monkeypatch.setattr(table_store_type, "get", tracked_table_get)
    monkeypatch.setattr(seat_store_type, "set_reachable", tracked_set_reachable)
    monkeypatch.setattr(account_store_type, "get_by_id", tracked_account_get)

    class SelectiveDispatcher:
        def __init__(self):
            self.actions = []
            self.loop_threads = []

        async def send_action(self, action):
            self.actions.append(action)
            self.loop_threads.append(get_ident())
            if action["action"] == "send_private_msg" and action["params"]["user_id"] == int(
                setup["player"].qq_user_id
            ):
                return DispatchResult(False, "unreachable")
            return DispatchResult(True)

    dispatcher = SelectiveDispatcher()
    app.state.napcat_dispatcher = dispatcher

    assert (
        setup["player_client"].post(f"/platform/api/tables/{source.id}/reopen").status_code == 404
    )
    reopened = setup["host_client"].post(f"/platform/api/tables/{source.id}/reopen")

    assert reopened.status_code == 201
    payload = reopened.json()
    replay_id = payload["table"]["id"]
    assert payload["sourceTableId"] == source.id
    assert payload["table"]["status"] == "preparing"
    assert payload["table"]["scenarioVersionId"] == source.scenario_version_id
    assert payload["table"]["canonNodeId"] == source.canon_node_id
    assert payload["table"]["hostPlays"] is True
    assert {item["playerAccountId"] for item in payload["invitations"]} == {
        setup["host"].id,
        setup["player"].id,
    }
    assert all(item["inviteStatus"] == "invited" for item in payload["invitations"])
    assert app.state.play_table_store.get(source.id).reopened_as == replay_id
    private = [item for item in dispatcher.actions if item["action"] == "send_private_msg"]
    fallback = [item for item in dispatcher.actions if item["action"] == "send_group_msg"]
    assert {item["params"]["user_id"] for item in private} == {
        int(setup["host"].qq_user_id),
        int(setup["player"].qq_user_id),
    }
    assert all(replay_id in item["params"]["message"] for item in private)
    assert len(fallback) == 1
    assert setup["player"].qq_user_id in fallback[0]["params"]["message"]
    delivered = {
        seat.player_account_id: seat.reachable
        for seat in app.state.play_table_seat_store.seats_for(replay_id)
    }
    assert delivered == {setup["host"].id: True, setup["player"].id: False}
    assert dispatcher.loop_threads
    assert set(dispatcher.loop_threads).isdisjoint(database_threads)

    invalid_current = setup["player_client"].post(
        f"/platform/api/tables/{replay_id}/respond",
        json={"accept": True, "cardChoice": "current"},
    )
    invalid_snapshot = setup["player_client"].post(
        f"/platform/api/tables/{replay_id}/respond",
        json={
            "accept": True,
            "cardChoice": "snapshot",
            "nodeId": player_current.id,
        },
    )
    assert invalid_current.status_code == 422
    assert invalid_snapshot.status_code == 422
    missing_choice = setup["host_client"].post(
        f"/platform/api/tables/{replay_id}/respond",
        json={"accept": True},
    )
    assert missing_choice.status_code == 400
    assert missing_choice.json() == {"detail": "reopen_card_choice_required"}

    host_choice = setup["host_client"].post(
        f"/platform/api/tables/{replay_id}/respond",
        json={"accept": True, "cardChoice": "snapshot"},
    )
    player_choice = setup["player_client"].post(
        f"/platform/api/tables/{replay_id}/respond",
        json={
            "accept": True,
            "cardChoice": "current",
            "nodeId": player_current.id,
        },
    )

    assert host_choice.status_code == 200
    assert host_choice.json()["seat"]["ready"] is True
    assert host_choice.json()["workingCopy"]["sheet"]["name"] == "Host Phase Four"
    assert player_choice.status_code == 200
    assert player_choice.json()["seat"]["ready"] is True
    assert player_choice.json()["seat"]["sourceNodeId"] == player_current.id
    assert app.state.play_table_store.get(replay_id).status == "ready"

    action_count = len(dispatcher.actions)
    retried = setup["host_client"].post(f"/platform/api/tables/{source.id}/reopen")
    assert retried.status_code == 201
    assert retried.json()["table"]["id"] == replay_id
    assert len(app.state.play_table_store.list_by_host(setup["host"].id)) == 2
    assert len(dispatcher.actions) == action_count

    player_replay_seat = app.state.play_table_seat_store.get_by_player(
        replay_id,
        setup["player"].id,
    )
    app.state.play_table_seat_store.set_reachable(
        player_replay_seat.id,
        None,
        now=NOW,
    )
    recovered = setup["host_client"].post(f"/platform/api/tables/{source.id}/reopen")
    assert recovered.status_code == 201
    assert len(dispatcher.actions) == action_count + 2
    assert dispatcher.actions[-2]["action"] == "send_private_msg"
    assert dispatcher.actions[-2]["params"]["user_id"] == int(setup["player"].qq_user_id)
    assert dispatcher.actions[-1]["action"] == "send_group_msg"


def test_table_lobby_uses_membership_and_player_safe_content_for_targeted_scenario(
    tmp_path,
):
    setup = _setup(tmp_path)
    app = setup["app"]
    table = setup["table"]
    scenario = setup["scenario"]
    version_id = table.scenario_version_id

    app.state.library_service.set_publish_level(
        setup["author"].id,
        "scenario",
        scenario.id,
        "targeted",
        now=NOW + timedelta(minutes=2),
    )
    app.state.library_service.grant_subject(
        setup["author"].id,
        "scenario",
        scenario.id,
        grantee_type="group",
        grantee_id=table.group_id,
        now=NOW + timedelta(minutes=3),
    )

    safe_entries = (
        (
            "lobby",
            "brief",
            {
                "text": "LOBBY_SAFE_CANARY",
                "briefing": {"secretObjective": "LOBBY_NESTED_FORBIDDEN_CANARY"},
            },
            ["group"],
        ),
        ("player-setup", "rules", {"text": "SETUP_SAFE_CANARY"}, ["owner"]),
        ("notes", "public", {"text": "PUBLIC_SAFE_CANARY"}, ["public"]),
    )
    forbidden_entries = (
        ("scenario.main", "main", "MAIN_FORBIDDEN_CANARY", ["group"]),
        ("gm", "gm", "GM_FORBIDDEN_CANARY", ["group"]),
        (
            "seat",
            "seat",
            "SEAT_FORBIDDEN_CANARY",
            [f"seat:{setup['player'].id}"],
        ),
        ("audit", "audit", "AUDIT_FORBIDDEN_CANARY", ["audit"]),
        (
            "ending",
            "reveal",
            "REVEAL_FORBIDDEN_CANARY",
            ["reveal-on-settlement"],
        ),
    )
    for position, (document, key, payload, audience) in enumerate(
        (*safe_entries, *forbidden_entries),
        start=10,
    ):
        app.state.content_entry_service.persist_entry(
            version_ref=version_id,
            document=document,
            document_key=key,
            payload=payload,
            audience=audience,
            position=position,
        )

    invited = setup["player_client"].get(f"/platform/api/tables/{table.id}/lobby")
    assert invited.status_code == 200
    assert (
        setup["player_client"]
        .get(f"/platform/api/library/scenarios/{scenario.id}")
        .status_code
        == 404
    )
    assert setup["host_client"].get(f"/platform/api/tables/{table.id}/lobby").status_code == 200
    assert setup["outsider_client"].get(f"/platform/api/tables/{table.id}/lobby").status_code == 404

    accepted = setup["player_client"].post(
        f"/platform/api/tables/{table.id}/respond",
        json={"accept": True},
    )
    assert accepted.status_code == 200
    lobby = setup["player_client"].get(f"/platform/api/tables/{table.id}/lobby")
    assert lobby.status_code == 200
    payload = lobby.json()
    assert payload["table"]["id"] == table.id
    assert payload["summary"] == "A player-safe crossing at the edge of two worlds."
    assert {
        (entry["document"], entry["documentKey"])
        for entry in payload["contentEntries"]
    } >= {
        ("lobby", "brief"),
        ("player-setup", "rules"),
        ("notes", "public"),
    }
    serialized = json.dumps(payload)
    for canary in (
        "MAIN_FORBIDDEN_CANARY",
        "GM_FORBIDDEN_CANARY",
        "SEAT_FORBIDDEN_CANARY",
        "AUDIT_FORBIDDEN_CANARY",
        "REVEAL_FORBIDDEN_CANARY",
        "LOBBY_NESTED_FORBIDDEN_CANARY",
    ):
        assert canary not in serialized
    player_seat = app.state.play_table_seat_store.get_by_player(
        table.id,
        setup["player"].id,
    )
    app.state.play_table_seat_store.set_invite_status(
        player_seat.id,
        "declined",
        now=NOW + timedelta(minutes=4),
    )
    assert setup["player_client"].get(f"/platform/api/tables/{table.id}/lobby").status_code == 404


def test_table_lobby_projects_content_mode_from_scenario_document_not_player_safe_rows(
    tmp_path,
):
    setup = _setup(tmp_path, content_mode="freeform")
    table = setup["table"]
    setup["app"].state.content_entry_service.persist_entry(
        version_ref=table.scenario_version_id,
        document="lobby",
        document_key="brief",
        payload={
            "contentMode": "hybrid",
            "briefSpoilerFree": "Players build the premise together.",
        },
        audience=["group"],
        position=10,
    )

    response = setup["player_client"].get(
        f"/platform/api/tables/{table.id}/lobby"
    )

    assert response.status_code == 200
    assert response.json()["contentMode"] == "freeform"


def test_table_lobby_allows_host_without_a_lobby_document(tmp_path):
    setup = _setup(tmp_path)
    host_seat = setup["app"].state.play_table_seat_store.get_by_player(
        setup["table"].id,
        setup["host"].id,
    )
    setup["app"].state.play_table_seat_store.set_invite_status(
        host_seat.id,
        "removed",
        now=NOW + timedelta(minutes=2),
    )

    response = setup["host_client"].get(
        f"/platform/api/tables/{setup['table'].id}/lobby"
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["contentMode"] == "authored-scenario"
    assert not any(entry["document"] == "lobby" for entry in payload["contentEntries"])


def _persist_casting_options(setup):
    app = setup["app"]
    version_id = setup["table"].scenario_version_id
    app.state.content_entry_service.persist_entry(
        version_ref=version_id,
        document="player-setup",
        document_key="playerSetup",
        payload={
            "castingOptions": [
                {
                    "id": "pregen-courier",
                    "label": "The Courier",
                    "kind": "pregen",
                    "descriptionSpoilerFree": "Carries a sealed message.",
                    "pregenRef": "pc.courier",
                    "secretObjective": {
                        "goal": "SECRET_OBJECTIVE_FORBIDDEN_CANARY"
                    },
                },
                {
                    "id": "archetype-scholar",
                    "label": "The Scholar",
                    "kind": "archetype",
                    "descriptionSpoilerFree": "Knows the old road.",
                    "characterCreation": {
                        "hardRequirements": ["Keep a field journal."],
                        "template": {
                            "role": "scholar",
                            "stats": {"insight": 3},
                            "private": {
                                "secretObjective": {
                                    "goal": "ARCHETYPE_TEMPLATE_SECRET_CANARY"
                                }
                            },
                        },
                    },
                },
                {
                    "id": "self-build-local",
                    "label": "Build Your Own",
                    "kind": "self-build",
                },
            ]
        },
        audience=["owner"],
        position=20,
    )
    app.state.content_entry_service.persist_entry(
        version_ref=version_id,
        document="player-setup",
        document_key="pregenCharacters",
        payload={
            "pc.courier": {
                "name": "Mara Vale",
                "sheet": {
                    "name": "Mara Vale",
                    "stats": {"resolve": 4},
                    "tags": ["courier"],
                    "private": {
                        "secretObjective": {"goal": "PREGEN_SHEET_SECRET_CANARY"}
                    },
                },
            }
        },
        audience=["owner"],
        position=21,
    )


def test_pregen_casting_creates_independent_owned_cards_and_created_roots(tmp_path):
    setup = _setup(tmp_path)
    app = setup["app"]
    table = setup["table"]
    _persist_casting_options(setup)
    second, second_password = _provision(app, "82005")
    app.state.table_service.invite(
        setup["host"].id,
        table.id,
        second.qq_user_id,
        now=NOW + timedelta(minutes=2),
    )
    second_client = _login(app, second.qq_user_id, second_password)
    for client in (setup["player_client"], second_client):
        assert client.post(
            f"/platform/api/tables/{table.id}/respond",
            json={"accept": True},
        ).status_code == 200

    lobby = setup["player_client"].get(f"/platform/api/tables/{table.id}/lobby")
    assert lobby.status_code == 200
    assert {item["kind"] for item in lobby.json()["castingOptions"]} == {
        "pregen",
        "archetype",
        "self-build",
    }
    serialized_lobby = json.dumps(lobby.json())
    for canary in (
        "SECRET_OBJECTIVE_FORBIDDEN_CANARY",
        "ARCHETYPE_TEMPLATE_SECRET_CANARY",
        "PREGEN_SHEET_SECRET_CANARY",
    ):
        assert canary not in serialized_lobby

    first_cast = setup["player_client"].post(
        f"/platform/api/tables/{table.id}/cast",
        json={"optionId": "pregen-courier"},
    )
    second_cast = second_client.post(
        f"/platform/api/tables/{table.id}/cast",
        json={"optionId": "pregen-courier"},
    )
    assert first_cast.status_code == 201
    assert second_cast.status_code == 201
    assert first_cast.json()["card"]["id"] != second_cast.json()["card"]["id"]
    for response, account in (
        (first_cast, setup["player"]),
        (second_cast, second),
    ):
        card_id = response.json()["card"]["id"]
        card = app.state.character_card_store.get(card_id)
        assert card.owner_account_id == account.id
        assert card.series_id == setup["series"].id
        assert card.sheet["stats"] == {"resolve": 4}
        assert "PREGEN_SHEET_SECRET_CANARY" not in json.dumps(card.sheet)
        assert card.sheet["trpgProvenance"] == {
            "kind": "scenario-pregen",
            "scenarioVersionId": table.scenario_version_id,
            "castingOptionId": "pregen-courier",
            "pregenRef": "pc.courier",
        }
        [root] = app.state.card_node_store.tree_for_card(card_id)
        assert root.kind == "created"
        assert root.scenario_version_id == table.scenario_version_id
        assert root.sheet == card.sheet
        assert response.json()["seat"]["cardId"] == card_id
        assert response.json()["workingCopy"]["sheet"] == card.sheet


def test_archetype_template_is_editable_and_undeclared_casting_keeps_old_flow(tmp_path):
    setup = _setup(tmp_path)
    table = setup["table"]
    player_client = setup["player_client"]
    undeclared = player_client.get(f"/platform/api/tables/{table.id}/lobby")
    assert undeclared.status_code == 200
    assert "castingOptions" not in undeclared.json()
    assert player_client.post(
        f"/platform/api/tables/{table.id}/respond",
        json={"accept": True},
    ).status_code == 200
    legacy_sheet = {"role": "legacy-self-build", "resolve": 2}
    legacy = player_client.post(
        f"/platform/api/tables/{table.id}/cards",
        json={
            "name": "Legacy Hero",
            "sheet": legacy_sheet,
            "ruleVersionRef": setup["rule_v1"].id,
        },
    )
    assert legacy.status_code == 201
    assert legacy.json()["card"]["sheet"] == legacy_sheet

    second_setup = _setup(tmp_path / "archetype")
    _persist_casting_options(second_setup)
    second_table = second_setup["table"]
    archetype_lobby = second_setup["player_client"].get(
        f"/platform/api/tables/{second_table.id}/lobby"
    )
    assert archetype_lobby.status_code == 200
    archetype = next(
        item
        for item in archetype_lobby.json()["castingOptions"]
        if item["id"] == "archetype-scholar"
    )
    assert archetype["template"] == {
        "role": "scholar",
        "stats": {"insight": 3},
    }
    assert second_setup["player_client"].post(
        f"/platform/api/tables/{second_table.id}/respond",
        json={"accept": True},
    ).status_code == 200
    edited_sheet = {
        **archetype["template"],
        "name": "Edited Scholar",
        "stats": {"insight": 5},
    }
    created = second_setup["player_client"].post(
        f"/platform/api/tables/{second_table.id}/cards",
        json={
            "name": "Edited Scholar",
            "sheet": edited_sheet,
            "ruleVersionRef": second_setup["rule_v1"].id,
        },
    )
    assert created.status_code == 201
    assert created.json()["card"]["sheet"] == edited_sheet


def test_preparation_exposes_only_public_seat_readiness_and_player_limits(tmp_path):
    setup = _setup(tmp_path)
    app = setup["app"]
    table = setup["table"]
    host_client = setup["host_client"]
    player_client = setup["player_client"]
    host_card = host_client.post(
        f"/platform/api/tables/{table.id}/cards",
        json={
            "name": "OTHER_CARD_NAME_CANARY",
            "sheet": {"private": "OTHER_WORKING_SHEET_CANARY"},
            "ruleVersionRef": setup["rule_v1"].id,
        },
    )
    assert host_card.status_code == 201
    host_seat = app.state.play_table_seat_store.get_by_player(table.id, setup["host"].id)
    app.state.play_table_seat_store.set_safety_notes(
        host_seat.id,
        "OTHER_SAFETY_NOTES_CANARY",
        now=NOW + timedelta(minutes=2),
    )

    response = player_client.get(f"/platform/api/tables/{table.id}/preparation")

    assert response.status_code == 200
    payload = response.json()
    assert payload["deadlineAt"] == table.deadline_at.isoformat()
    assert payload["minPlayers"] == 2
    assert payload["maxPlayers"] == 4
    assert payload["publicSeats"] == [
        {
            "displayName": setup["host"].qq_user_id,
            "inviteStatus": "accepted",
            "ready": False,
        },
        {
            "displayName": setup["player"].qq_user_id,
            "inviteStatus": "invited",
            "ready": False,
        },
    ]
    assert all(
        set(summary) == {"displayName", "inviteStatus", "ready"}
        for summary in payload["publicSeats"]
    )
    serialized = json.dumps(payload)
    for forbidden in (
        "OTHER_CARD_NAME_CANARY",
        "OTHER_WORKING_SHEET_CANARY",
        "OTHER_SAFETY_NOTES_CANARY",
    ):
        assert forbidden not in serialized
    for private_field in (
        "cardId",
        "cardName",
        "workingSheet",
        "sourceNodeId",
        "workingRuleVersionRef",
        "safetyNotes",
    ):
        assert all(private_field not in summary for summary in payload["publicSeats"])

    console = host_client.get(f"/platform/api/tables/{table.id}/console")
    assert console.status_code == 200
    console_host = next(
        seat
        for seat in console.json()["seats"]
        if seat["playerAccountId"] == setup["host"].id
    )
    assert console_host["cardId"] == host_card.json()["card"]["id"]
    assert console_host["cardName"] == "OTHER_CARD_NAME_CANARY"
