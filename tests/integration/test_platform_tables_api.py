import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from trpg_service.adapters.napcat.dispatcher import DispatchResult
from trpg_service.config import Settings
from trpg_service.main import create_app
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
            trpg_skill_source=tmp_path / "skill",
            public_base_url="http://localhost:8000/",
        )
    )
    app.state.platform_clock = lambda: NOW
    app.state.group_whitelist_store.add("81001")
    app.state.napcat_dispatcher = FakeDispatcher()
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
    scenario = app.state.library_service.create_scenario(
        author_id,
        name="Platform Crossing",
        series_id=series.id,
        now=NOW,
    )
    app.state.library_service.publish_scenario_version(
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
):
    app = _app(tmp_path, fake_build_response=fake_build_response)
    author, _ = _provision(app, "82001")
    host, host_password = _provision(app, "82002")
    player, player_password = _provision(app, "82003")
    outsider, outsider_password = _provision(app, "82004")
    scenario, series, rule_v1, rule_v2, alternate = _published_scenario(
        app,
        author.id,
        min_players=min_players,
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
        "host": host,
        "player": player,
        "outsider": outsider,
        "host_client": _login(app, host.qq_user_id, host_password),
        "player_client": _login(app, player.qq_user_id, player_password),
        "outsider_client": _login(app, outsider.qq_user_id, outsider_password),
        "scenario": scenario,
        "series": series,
        "rule_v1": rule_v1,
        "rule_v2": rule_v2,
        "alternate": alternate,
        "table": table,
    }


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
    assert player_client.post(
        f"/platform/api/tables/{table.id}/assign-card",
        json={"cardId": player_card.json()["card"]["id"]},
    ).status_code == 200
    assert player_client.post(
        f"/platform/api/tables/{table.id}/ready",
        json={"ready": True},
    ).status_code == 200

    host_card = host_client.post(
        f"/platform/api/tables/{table.id}/cards",
        json={
            "name": "Host Hero",
            "sheet": {"resolve": 4},
            "ruleVersionRef": setup["rule_v1"].id,
        },
    )
    assert host_card.status_code == 201
    assert host_client.post(
        f"/platform/api/tables/{table.id}/ready",
        json={"ready": True},
    ).status_code == 200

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

    assert setup["outsider_client"].get(
        f"/platform/api/tables/{table.id}/preparation"
    ).status_code == 404
    assert setup["player_client"].get(
        f"/platform/api/tables/{table.id}/console"
    ).status_code == 404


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

    response = setup["host_client"].post(
        f"/platform/api/tables/{table.id}/override-fitness",
        json={"seatId": seat.id},
    )

    assert response.status_code == 200
    assert response.json()["id"] == seat.id
    assert (
        setup["player_client"]
        .post(
            f"/platform/api/tables/{table.id}/override-fitness",
            json={"seatId": seat.id},
        )
        .status_code
        == 404
    )
    assert (
        setup["outsider_client"]
        .post(
            f"/platform/api/tables/{table.id}/override-fitness",
            json={"seatId": seat.id},
        )
        .status_code
        == 404
    )
    assert (
        setup["host_client"]
        .post(
            f"/platform/api/tables/{table.id}/override-fitness",
            json={"seatId": other_seat.id},
        )
        .status_code
        == 404
    )
    assert (
        setup["host_client"]
        .post(
            "/platform/api/tables/missing/override-fitness",
            json={"seatId": seat.id},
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
        json={"seatId": player_seat.id},
    )
    accepted = setup["player_client"].post(
        f"/platform/api/tables/{table.id}/respond",
        json={"accept": True},
    )
    empty = setup["host_client"].post(
        f"/platform/api/tables/{table.id}/override-fitness",
        json={"seatId": player_seat.id},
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
    setup = _setup(tmp_path, min_players=1, fake_build_response=json.dumps({"fit": False, "issues": issues}))
    table = setup["table"]
    host_client = setup["host_client"]
    created = host_client.post(
        f"/platform/api/tables/{table.id}/cards",
        json={"name": "Blocked Hero", "sheet": {"background": "A starship engineer."}, "ruleVersionRef": setup["rule_v1"].id},
    )
    assert created.status_code == 201
    blocked = host_client.post(f"/platform/api/tables/{table.id}/ready", json={"ready": True})
    assert blocked.status_code == 400
    console = host_client.get(f"/platform/api/tables/{table.id}/console")
    seat = next(item for item in console.json()["seats"] if item["id"] == created.json()["seat"]["id"])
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
    assert host_client.post(f"/platform/api/tables/{table.id}/ready", json={"ready": True}).status_code == 400
    assert host_client.post(f"/platform/api/tables/{table.id}/override-fitness", json={"seatId": seat["id"]}).status_code == 200
    assert host_client.post(f"/platform/api/tables/{table.id}/ready", json={"ready": True}).status_code == 200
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
    assert player_client.post(
        f"/platform/api/tables/{table.id}/respond", json={"accept": True}
    ).status_code == 200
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
    entered = player_client.post(
        f"/platform/api/tables/{table.id}/enter-with-node",
        json={"nodeId": root["id"]},
    )
    assert entered.status_code == 200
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
    assert player_client.get(f"/platform/api/tables/{table.id}/safety").json()["text"] == "No spiders"
    console = setup["host_client"].get(f"/platform/api/tables/{table.id}/console")
    assert console.status_code == 200
    assert console.json()["table"]["ruleStackPackages"][0]["id"] == setup["rule_v1"].id
    merged = setup["host_client"].get(f"/platform/api/tables/{table.id}/safety-merged")
    assert merged.status_code == 200
    assert merged.json()["items"] == ["No spiders"]
    assert "playerAccountId" not in merged.text
    detail = setup["host_client"].get(
        f"/platform/api/library/scenarios/{setup['scenario'].id}"
    )
    assert detail.status_code == 200
    assert detail.json()["versions"][0]["ruleStackPackages"][0]["id"] == setup["rule_v1"].id


def test_card_assist_and_fork_routes_hide_nonparticipants(tmp_path):
    setup = _setup(tmp_path)
    table = setup["table"]
    player_client = setup["player_client"]
    outsider_client = setup["outsider_client"]
    assert player_client.post(
        f"/platform/api/tables/{table.id}/respond", json={"accept": True}
    ).status_code == 200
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
    assert client.post(f"/platform/api/tables/{table.id}/respond", json={"accept": True}).status_code == 200
    created = client.post(
        f"/platform/api/tables/{table.id}/cards",
        json={"name": "CAS Hero", "sheet": {"resolve": 2}, "ruleVersionRef": setup["rule_v1"].id},
    )
    assert created.status_code == 201
    missing = client.post(f"/platform/api/tables/{table.id}/working-copy", json={"sheet": {"resolve": 3}})
    assert missing.status_code == 422
    stale = client.post(
        f"/platform/api/tables/{table.id}/working-copy",
        json={"sheet": {"resolve": 3}, "expectedRevision": 0},
    )
    assert stale.status_code == 400
    stale_adapt = client.post(
        f"/platform/api/tables/{table.id}/adapt",
        json={"sheet": {"resolve": 3}, "targetVersionId": setup["rule_v1"].id, "expectedRevision": 0},
    )
    assert stale_adapt.status_code == 400
    current = client.post(
        f"/platform/api/tables/{table.id}/working-copy",
        json={"sheet": {"resolve": 3}, "expectedRevision": 1},
    )
    assert current.status_code == 200
    assert client.post(
        f"/platform/api/tables/{table.id}/upgrade-card",
        json={"sheet": {"resolve": 4}, "targetVersionId": setup["rule_v1"].id, "expectedRevision": 2},
    ).status_code == 422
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
        json={"cardId": other.id, "sheet": {"resolve": 4}, "targetVersionId": setup["rule_v1"].id, "expectedRevision": 2},
    )
    assert wrong.status_code == 400
    assert setup["app"].state.play_table_seat_store.get_by_player(table.id, setup["player"].id).card_id == created.json()["card"]["id"]


def test_card_assist_fork_and_adaptation_routes_preserve_contracts(tmp_path):
    setup = _setup(tmp_path, fake_build_response="A concise card guide.")
    table = setup["table"]
    client = setup["player_client"]
    assert client.post(f"/platform/api/tables/{table.id}/respond", json={"accept": True}).status_code == 200
    assist = client.post(f"/platform/api/tables/{table.id}/card-assist", json={"text": "Suggest a grounded motive."})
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
        json={"sheet": {"resolve": 3}, "targetVersionId": setup["rule_v1"].id, "expectedRevision": 1},
    )
    assert adapted.status_code == 200
    upgraded = client.post(
        f"/platform/api/tables/{table.id}/upgrade-card",
        json={"cardId": created.json()["card"]["id"], "sheet": {"resolve": 4}, "targetVersionId": setup["rule_v1"].id, "expectedRevision": 2},
    )
    assert upgraded.status_code == 200
    source_before = setup["app"].state.character_card_store.get(created.json()["card"]["id"]).sheet
    forked = client.post(
        f"/platform/api/tables/{table.id}/fork-card",
        json={"sourceCardId": created.json()["card"]["id"], "name": "Forked Depth Hero", "sheet": {"resolve": 8}},
    )
    assert forked.status_code == 201
    assert forked.json()["forkedFrom"] == created.json()["card"]["id"]
    assert setup["app"].state.character_card_store.get(created.json()["card"]["id"]).sheet == source_before
