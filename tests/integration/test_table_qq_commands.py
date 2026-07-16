import asyncio
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from tests.support.providers import RecordingProvider
from trpg_service.adapters.napcat.dispatcher import DispatchResult
from trpg_service.adapters.napcat.onebot_events import NormalizedNapCatEvent
from trpg_service.config import Settings
from trpg_service.library.content import ContentEntryService
from trpg_service.main import create_app
from trpg_service.storage.content_entries import ContentEntryStore
from trpg_service.storage.db import session_scope
from trpg_service.storage.settlements import PlayTableSettlementStore
from trpg_service.storage.table_run_repository import get_run

NOW = datetime(2035, 5, 1, tzinfo=UTC)


class RecordingValidationBridge:
    def __init__(self, *, ok: bool):
        self.ok = ok
        self.calls = []

    def validate(self, path, schema=None):
        self.calls.append(Path(path))
        return SimpleNamespace(ok=self.ok, returncode=0 if self.ok else 1)


def _client(tmp_path: Path):
    app = create_app(
        Settings(
            _env_file=None,
            model_provider="fake",
            model_response_cache_enabled=False,
            trpg_db_url=f"sqlite:///{tmp_path / 'table-qq.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            trpg_skill_source=tmp_path / "skill",
            napcat_access_token="test-token",
            public_base_url="https://trpg.example/base/",
        )
    )
    app.state.platform_clock = lambda: NOW
    app.state.group_whitelist_store.add("70001")
    author = app.state.account_service.provision("60001", now=NOW).account
    host = app.state.account_service.provision("60002", can_create=False, now=NOW).account
    player = app.state.account_service.provision("60003", now=NOW).account
    scenario = app.state.library_service.create_scenario(
        author.id,
        name="The Lantern Crossing",
        series_id=None,
        now=NOW,
    )
    version = app.state.library_service.publish_scenario_version(
        author.id,
        scenario.id,
        rule_stack=[],
        background_stack=[],
        min_players=2,
        max_players=4,
        artifact_id=None,
        migration_notes=None,
        now=NOW,
    )
    ContentEntryService(ContentEntryStore(app.state.engine)).persist_document(
        version.id,
        "scenario",
        {
            "meta": {"scenarioId": "qq-bound-run", "title": scenario.name},
            "scenes": [{"id": "scene.entry", "title": "Lantern Gate"}],
        },
        audience_by_key={"meta": ["public"], "scenes": ["public"]},
    )
    app.state.table_run_service.validation_bridge = RecordingValidationBridge(ok=True)
    app.state.library_service.set_publish_level(
        author.id,
        "scenario",
        scenario.id,
        "public",
        now=NOW,
    )
    return TestClient(app), scenario, host, player


def _group_event(*, message_id: int, user_id: int, text: str, mention: int | None = None):
    event = {
        "post_type": "message",
        "message_type": "group",
        "group_id": 70001,
        "user_id": user_id,
        "message_id": message_id,
        "raw_message": text,
    }
    if mention is not None:
        event["message"] = [
            {"type": "text", "data": {"text": f"{text} "}},
            {"type": "at", "data": {"qq": str(mention)}},
        ]
    return event


def _private_event(*, message_id: int, user_id: int, text: str):
    return {
        "post_type": "message",
        "message_type": "private",
        "user_id": user_id,
        "message_id": message_id,
        "raw_message": text,
    }


def _activate_table(client, scenario, host, player):
    app = client.app
    table = app.state.table_service.open_table(
        host.id,
        "70001",
        scenario.share_code,
        now=NOW,
    )
    app.state.table_service.invite(
        host.id,
        table.id,
        player.qq_user_id,
        now=NOW,
    )
    app.state.table_service.respond(player.id, table.id, accept=True, now=NOW)
    for account, name in ((host, "Host Runtime"), (player, "Player Runtime")):
        card = app.state.card_service.create_card(
            account.id,
            series_id=None,
            name=name,
            sheet={"name": name, "resolve": 5},
            rule_version_ref=None,
            now=NOW,
        )
        app.state.card_service.assign_card(account.id, table.id, card.id, now=NOW)
        app.state.card_service.set_ready(account.id, table.id, True, now=NOW)
    active = app.state.table_service.start(host.id, table.id, now=NOW).table
    app.state.table_run_service.begin_run(host.id, active.id, now=NOW)
    return active


def test_open_invite_status_and_start_commands_complete_the_group_flow(tmp_path):
    client, scenario, host, player = _client(tmp_path)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            _group_event(
                message_id=1,
                user_id=60002,
                text=f"/开桌 {scenario.share_code.lower()}",
            )
        )
        opened_group = websocket.receive_json()
        opened_private = websocket.receive_json()
        assert opened_group["action"] == "send_group_msg"
        assert scenario.name in opened_group["params"]["message"]
        assert "桌号" in opened_group["params"]["message"]
        assert "筹备时限" in opened_group["params"]["message"]
        assert opened_private["action"] == "send_private_msg"
        assert "/platform/tables/" in opened_private["params"]["message"]
        table = client.app.state.play_table_store.list_by_group("70001")[0]

        websocket.send_json(
            _group_event(
                message_id=2,
                user_id=60002,
                text="/邀请",
                mention=60003,
            )
        )
        invitation = websocket.receive_json()
        invite_ack = websocket.receive_json()
        assert invitation["action"] == "send_private_msg"
        assert invitation["params"]["user_id"] == 60003
        assert "私线内容将在结团后公开" in invitation["params"]["message"]
        assert f"/platform/tables/{table.id}" in invitation["params"]["message"]
        assert invite_ack["action"] == "send_group_msg"
        seat = client.app.state.play_table_seat_store.get_by_player(table.id, player.id)
        assert seat.reachable is True

        client.app.state.table_service.respond(player.id, table.id, accept=True, now=NOW)
        for account, name in ((host, "Host Hero"), (player, "Player Hero")):
            card = client.app.state.card_service.create_card(
                account.id,
                series_id=None,
                name=name,
                sheet={"name": name},
                rule_version_ref=None,
                now=NOW,
            )
            client.app.state.card_service.assign_card(
                account.id,
                table.id,
                card.id,
                now=NOW,
            )
            client.app.state.card_service.set_ready(account.id, table.id, True, now=NOW)

        websocket.send_json(_group_event(message_id=3, user_id=60002, text="/桌况"))
        status = websocket.receive_json()
        assert status["action"] == "send_group_msg"
        assert "已就绪" in status["params"]["message"]

        websocket.send_json(_group_event(message_id=4, user_id=60002, text="/开始"))
        started = websocket.receive_json()
        assert started["action"] == "send_group_msg"
        assert "正式开始" in started["params"]["message"]

    assert client.app.state.play_table_store.get(table.id).status == "active"


def test_table_bound_run_batches_private_seat_and_persists_next_savepoint(tmp_path):
    client, scenario, host, player = _client(tmp_path)
    app = client.app
    table = app.state.table_service.open_table(
        host.id,
        "70001",
        scenario.share_code,
        now=NOW,
    )
    app.state.table_service.invite(host.id, table.id, player.qq_user_id, now=NOW)
    app.state.table_service.respond(player.id, table.id, accept=True, now=NOW)
    for account, name in ((host, "Host Snapshot"), (player, "Player Snapshot")):
        card = app.state.card_service.create_card(
            account.id,
            series_id=None,
            name=name,
            sheet={"name": name, "resolve": 5},
            rule_version_ref=None,
            now=NOW,
        )
        app.state.card_service.assign_card(account.id, table.id, card.id, now=NOW)
        app.state.card_service.set_ready(account.id, table.id, True, now=NOW)
    active = app.state.table_service.start(host.id, table.id, now=NOW).table
    bootstrap = app.state.table_run_service.begin_run(host.id, active.id, now=NOW)
    provider = RecordingProvider(
        '{"deliveries":[{"audience":"public","text":"The lantern answers."}]}'
    )
    app.state.floor_runtime.provider = provider
    app.state.floor_runtime.run_tokenizer = None

    actions = asyncio.run(
        app.state.floor_runtime.process_run_events(
            [
                NormalizedNapCatEvent(
                    kind="message",
                    scope="private",
                    user_id=player.qq_user_id,
                    group_id=None,
                    message_id="private-1",
                    text="PRIVATE_ACTION_CANARY",
                    raw={},
                ),
                NormalizedNapCatEvent(
                    kind="message",
                    scope="group",
                    user_id=host.qq_user_id,
                    group_id="70001",
                    message_id="go-1",
                    text="/go",
                    raw={},
                ),
            ]
        )
    )

    assert provider.requests[0].purpose == "run"
    prompt = provider.requests[0].messages[1]["content"]
    player_seat_key = app.state.floor_runtime.seat_binding_store.seat_key_for_run_user(
        bootstrap.table_id,
        bootstrap.run_id,
        player.qq_user_id,
    )
    assert player_seat_key is not None
    assert "PRIVATE_ACTION_CANARY" in prompt
    assert f'"seat":"{player_seat_key}"' in prompt
    assert actions[0]["action"] == "send_group_msg"
    assert actions[0]["params"]["message"] == "The lantern answers."
    link = app.state.play_table_run_store.get_for_play_table(table.id)
    assert link is not None and link.run_id == bootstrap.run_id
    with session_scope(app.state.engine) as session:
        run = get_run(session, link.run_id)
        assert run is not None
        assert run.current_run_artifact_id != bootstrap.current_run_artifact_id
    assert len(client.app.state.card_snapshot_store.list_for_table(table.id)) == 2


def test_invite_auto_provisions_target_and_includes_credentials_and_disclosure(tmp_path):
    client, scenario, host, _ = _client(tmp_path)
    table = client.app.state.table_service.open_table(
        host.id,
        "70001",
        scenario.share_code,
        now=NOW,
    )

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            _group_event(
                message_id=8,
                user_id=60002,
                text="/邀请",
                mention=60006,
            )
        )
        invitation = websocket.receive_json()
        websocket.receive_json()

    message = invitation["params"]["message"]
    assert "私线内容将在结团后公开" in message
    assert "用户名：60006" in message
    assert "初始密码" in message
    provisioned = client.app.state.account_store.get_by_qq_user_id("60006")
    assert provisioned is not None
    assert (
        client.app.state.play_table_seat_store.get_by_player(
            table.id,
            provisioned.id,
        ).reachable
        is True
    )


def test_table_status_hides_removed_seats_and_preserves_other_states(tmp_path):
    client, scenario, host, player = _client(tmp_path)
    table = client.app.state.table_service.open_table(
        host.id,
        "70001",
        scenario.share_code,
        now=NOW,
    )
    removed = client.app.state.table_service.invite(
        host.id,
        table.id,
        player.qq_user_id,
        now=NOW,
    )
    client.app.state.play_table_seat_store.remove(removed.seat.id, now=NOW)
    client.app.state.table_service.invite(
        host.id,
        table.id,
        "60004",
        now=NOW,
    )
    declined = client.app.state.table_service.invite(
        host.id,
        table.id,
        "60005",
        now=NOW,
    )
    client.app.state.table_service.respond(
        declined.provision.account.id,
        table.id,
        accept=False,
        now=NOW,
    )

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(_group_event(message_id=9, user_id=60002, text="/桌况"))
        response = websocket.receive_json()

    message = response["params"]["message"]
    assert response["action"] == "send_group_msg"
    assert "60002" in message
    assert "60004" in message
    assert "60005" in message
    assert "60003" not in message
    assert "已接受" in message
    assert "待回应" in message
    assert "已拒绝" in message


@pytest.mark.parametrize(
    "private_result",
    [None, DispatchResult(False, "private_unreachable")],
)
def test_invite_private_dispatch_failure_falls_back_to_group_at(
    tmp_path,
    monkeypatch,
    private_result,
):
    client, scenario, host, _ = _client(tmp_path)
    table = client.app.state.table_service.open_table(
        host.id,
        "70001",
        scenario.share_code,
        now=NOW,
    )
    original_send = client.app.state.napcat_dispatcher.send_action

    async def fail_target_private(action):
        if (
            action.get("action") == "send_private_msg"
            and action.get("params", {}).get("user_id") == 60005
        ):
            return private_result
        return await original_send(action)

    monkeypatch.setattr(client.app.state.napcat_dispatcher, "send_action", fail_target_private)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            _group_event(
                message_id=10,
                user_id=60002,
                text="/邀请",
                mention=60005,
            )
        )
        group_messages = [websocket.receive_json(), websocket.receive_json()]

    fallback = next(
        action for action in group_messages if "先私聊 bot 一句话" in action["params"]["message"]
    )
    assert "@60005" in fallback["params"]["message"]
    invited = client.app.state.account_store.get_by_qq_user_id("60005")
    seat = client.app.state.play_table_seat_store.get_by_player(table.id, invited.id)
    assert seat.reachable is False


def test_non_host_start_gets_host_only_message(tmp_path):
    client, scenario, host, player = _client(tmp_path)
    client.app.state.table_service.open_table(
        host.id,
        "70001",
        scenario.share_code,
        now=NOW,
    )

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(_group_event(message_id=20, user_id=60003, text="/开始"))
        response = websocket.receive_json()

    assert response["action"] == "send_group_msg"
    assert "只有发起者" in response["params"]["message"]
    assert player.id != host.id


def test_table_group_commands_are_silent_in_private_chat(tmp_path):
    client, scenario, host, _ = _client(tmp_path)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            _private_event(
                message_id=30,
                user_id=60002,
                text=f"/开桌 {scenario.share_code}",
            )
        )
        websocket.send_json(_private_event(message_id=32, user_id=60002, text="/挂桌"))
        websocket.send_json(_private_event(message_id=33, user_id=60002, text="/续桌"))
        websocket.send_json(_private_event(message_id=34, user_id=60002, text="/选 1"))
        websocket.send_json(_private_event(message_id=35, user_id=60002, text="/结团"))
        websocket.send_json(_private_event(message_id=36, user_id=60002, text="/重开 table_123"))
        websocket.send_json(_private_event(message_id=31, user_id=60002, text="/登录"))
        delimiter = websocket.receive_json()

    assert delimiter["action"] == "send_private_msg"
    assert "登录地址" in delimiter["params"]["message"]
    assert client.app.state.play_table_store.list_by_group("70001") == []
    assert host.qq_user_id == "60002"


def test_suspend_and_resume_commands_use_fallback_copy_without_blocking_state(tmp_path):
    client, scenario, host, player = _client(tmp_path)
    table = _activate_table(client, scenario, host, player)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(_group_event(message_id=40, user_id=60002, text="/挂桌"))
        suspended = websocket.receive_json()
        assert suspended["action"] == "send_group_msg"
        assert "暂告段落" in suspended["params"]["message"]
        assert client.app.state.play_table_store.get(table.id).status == "suspended"

        websocket.send_json(_group_event(message_id=41, user_id=60002, text="/续桌"))
        resumed = websocket.receive_json()

    assert resumed["action"] == "send_group_msg"
    assert "重新回到" in resumed["params"]["message"]
    assert client.app.state.play_table_store.get(table.id).status == "active"
    raw_provider = client.app.state.model_provider.inner
    assert [
        request.purpose for request in raw_provider.requests if request.purpose == "table-narrative"
    ] == ["table-narrative", "table-narrative"]


def test_player_private_departure_notifies_host_and_host_choice_completes(tmp_path):
    client, scenario, host, player = _client(tmp_path)
    table = _activate_table(client, scenario, host, player)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(_private_event(message_id=50, user_id=60003, text="/离场"))
        player_ack = websocket.receive_json()
        host_options = websocket.receive_json()
        assert player_ack["action"] == "send_private_msg"
        assert player_ack["params"]["user_id"] == 60003
        assert "离场申请" in player_ack["params"]["message"]
        assert host_options["action"] == "send_private_msg"
        assert host_options["params"]["user_id"] == 60002
        assert "/选 1" in host_options["params"]["message"]

        websocket.send_json(_group_event(message_id=51, user_id=60002, text="/选 1"))
        narrative = websocket.receive_json()
        reduced = websocket.receive_json()

    assert narrative["action"] == "send_group_msg"
    assert "离开了" in narrative["params"]["message"]
    assert "继续跑" in reduced["params"]["message"]
    seat = client.app.state.play_table_seat_store.get_by_player(table.id, player.id)
    assert seat.invite_status == "removed"
    assert seat.departure_kind == "departed"
    terminal = next(
        node
        for node in client.app.state.card_node_store.tree_for_card(seat.card_id)
        if node.source_table_id == table.id
    )
    assert terminal.kind == "departed"


def test_host_group_departure_requires_target_then_returns_options(tmp_path):
    client, scenario, host, player = _client(tmp_path)
    _activate_table(client, scenario, host, player)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(_group_event(message_id=60, user_id=60002, text="/离场"))
        missing = websocket.receive_json()
        assert "@" in missing["params"]["message"]

        websocket.send_json(
            _group_event(
                message_id=61,
                user_id=60002,
                text="/离场",
                mention=60003,
            )
        )
        options = websocket.receive_json()
        websocket.send_json(
            _group_event(
                message_id=62,
                user_id=60002,
                text="/自定义 从桥下密道独自离开",
            )
        )
        narrative = websocket.receive_json()
        websocket.receive_json()

    assert options["action"] == "send_group_msg"
    assert "/选 1" in options["params"]["message"]
    assert narrative["action"] == "send_group_msg"
    seat = client.app.state.play_table_seat_store.get_by_player(
        client.app.state.play_table_store.list_by_group("70001")[0].id,
        player.id,
    )
    assert seat.departure_kind == "departed"


def test_run_state_table_commands_enforce_host_banned_and_missing_table_rules(tmp_path):
    client, scenario, host, player = _client(tmp_path)
    _activate_table(client, scenario, host, player)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(_group_event(message_id=70, user_id=60003, text="/挂桌"))
        non_host = websocket.receive_json()
        assert "只有发起者" in non_host["params"]["message"]

        websocket.send_json(_group_event(message_id=71, user_id=60003, text="/离场", mention=60003))
        non_host_departure = websocket.receive_json()
        assert "只有发起者" in non_host_departure["params"]["message"]

    client.app.state.account_store.set_status(player.id, "banned", now=NOW)
    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(_private_event(message_id=72, user_id=60003, text="/离场"))
        banned = websocket.receive_json()
    assert "停用" in banned["params"]["message"] or "封禁" in banned["params"]["message"]


def test_run_state_table_commands_report_missing_active_and_suspended_tables(tmp_path):
    client, _, _, _ = _client(tmp_path)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(_private_event(message_id=80, user_id=60003, text="/离场"))
        no_active_private = websocket.receive_json()
        assert "进行中" in no_active_private["params"]["message"]

        websocket.send_json(_group_event(message_id=81, user_id=60002, text="/续桌"))
        no_suspended = websocket.receive_json()
    assert "挂起" in no_suspended["params"]["message"]


def test_settlement_command_uses_slash_choices_and_completes_the_pipeline(tmp_path):
    client, scenario, host, player = _client(tmp_path)
    table = _activate_table(client, scenario, host, player)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(_group_event(message_id=90, user_id=60002, text="/结团"))
        options = websocket.receive_json()
        assert options["action"] == "send_group_msg"
        assert "/选 1" in options["params"]["message"]
        assert "/自定义 " in options["params"]["message"]
        assert client.app.state.play_table_store.get(table.id).status == "active"

        websocket.send_json(_group_event(message_id=91, user_id=60002, text="/选 1"))
        narrative = websocket.receive_json()
        announcement = websocket.receive_json()

        websocket.send_json(_group_event(message_id=92, user_id=60002, text="/结团"))
        replay = websocket.receive_json()

    assert narrative["action"] == "send_group_msg"
    assert narrative["params"]["message"]
    assert announcement["action"] == "send_group_msg"
    assert "已结团" in announcement["params"]["message"]
    assert replay["action"] == "send_group_msg"
    assert "已结团" in replay["params"]["message"]
    assert client.app.state.play_table_store.get(table.id).status == "settled"
    assert PlayTableSettlementStore(client.app.state.engine).get_for_table(table.id) is not None


def test_settlement_command_enforces_host_banned_and_missing_table_rules(tmp_path):
    client, scenario, host, player = _client(tmp_path)
    _activate_table(client, scenario, host, player)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(_group_event(message_id=92, user_id=60003, text="/结团"))
        non_host = websocket.receive_json()
        assert "只有发起者" in non_host["params"]["message"]

    client.app.state.account_store.set_status(player.id, "banned", now=NOW)
    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(_group_event(message_id=93, user_id=60003, text="/结团"))
        banned = websocket.receive_json()
    assert "封禁" in banned["params"]["message"]

    empty, _, _, _ = _client(tmp_path / "empty")
    with empty.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(_group_event(message_id=94, user_id=60002, text="/结团"))
        missing = websocket.receive_json()
    assert "可结团" in missing["params"]["message"]


def test_reopen_command_clones_roster_delivers_once_and_requires_same_group(tmp_path):
    client, scenario, host, player = _client(tmp_path)
    source = client.app.state.table_service.open_table(
        host.id,
        "70001",
        scenario.share_code,
        now=NOW,
    )
    client.app.state.table_service.invite(
        host.id,
        source.id,
        player.qq_user_id,
        now=NOW,
    )
    client.app.state.table_service.respond(player.id, source.id, accept=True, now=NOW)
    client.app.state.table_service.cancel(host.id, source.id, now=NOW)

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            _group_event(
                message_id=95,
                user_id=60002,
                text=f"/重开 {source.id}",
            )
        )
        actions = [
            websocket.receive_json(),
            websocket.receive_json(),
            websocket.receive_json(),
        ]
        private = [action for action in actions if action["action"] == "send_private_msg"]
        [ack] = [action for action in actions if action["action"] == "send_group_msg"]
        assert {action["params"]["user_id"] for action in private} == {60002, 60003}
        replay_id = client.app.state.play_table_store.get(source.id).reopened_as
        assert replay_id and all(replay_id in action["params"]["message"] for action in private)
        assert source.id in ack["params"]["message"] and replay_id in ack["params"]["message"]

        websocket.send_json(
            _group_event(
                message_id=96,
                user_id=60002,
                text=f"/重开 {source.id}",
            )
        )
        retry = websocket.receive_json()

    assert retry["action"] == "send_group_msg"
    assert replay_id in retry["params"]["message"]
    assert len(client.app.state.play_table_store.list_by_host(host.id)) == 2

    client.app.state.group_whitelist_store.add("70002")
    other = client.app.state.table_service.open_table(
        host.id,
        "70002",
        scenario.share_code,
        now=NOW,
    )
    client.app.state.table_service.cancel(host.id, other.id, now=NOW)
    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(_group_event(message_id=97, user_id=60002, text=f"/重开 {other.id}"))
        wrong_group = websocket.receive_json()
    assert "没有可操作" in wrong_group["params"]["message"]
    assert client.app.state.play_table_store.get(other.id).reopened_as is None


def test_reopen_command_rejects_a_group_removed_from_the_whitelist(tmp_path):
    client, scenario, host, _ = _client(tmp_path)
    source = client.app.state.table_service.open_table(
        host.id,
        "70001",
        scenario.share_code,
        now=NOW,
    )
    client.app.state.table_service.cancel(host.id, source.id, now=NOW)
    client.app.state.group_whitelist_store.remove("70001")

    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(_group_event(message_id=98, user_id=60002, text=f"/重开 {source.id}"))
        response = websocket.receive_json()

    assert "未开通" in response["params"]["message"]
    assert client.app.state.play_table_store.get(source.id).reopened_as is None
