import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from trpg_service.config import Settings
from trpg_service.library.content import ContentEntryService
from trpg_service.main import create_app
from trpg_service.storage.content_entries import ContentEntryStore
from trpg_service.tables.scheduler import TableDeadlineScheduler
from trpg_service.tables.service import TableError

BASE_TIME = datetime(2038, 1, 1, tzinfo=UTC)
PASSWORD_RE = re.compile(r"初始密码[：:]\s*([A-Za-z0-9]{12})")


@dataclass
class FakeClock:
    now: datetime = BASE_TIME

    def __call__(self) -> datetime:
        return self.now


@dataclass
class FakeNotifier:
    private_events: list[tuple[str, str, str]] = field(default_factory=list)
    group_events: list[tuple[str, str, str]] = field(default_factory=list)

    def private(self, table_id: str, account_id: str, text: str) -> None:
        self.private_events.append((table_id, account_id, text))

    def group(self, table_id: str, group_id: str, text: str) -> None:
        self.group_events.append((table_id, group_id, text))


@dataclass
class RecordingValidationBridge:
    calls: list[Path] = field(default_factory=list)

    def validate(self, path: Path, schema=None):
        self.calls.append(Path(path))
        return SimpleNamespace(ok=True, returncode=0)


def _group_event(
    *,
    message_id: int,
    group_id: int,
    user_id: int,
    text: str,
    mention: int | None = None,
):
    event = {
        "post_type": "message",
        "message_type": "group",
        "group_id": group_id,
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


def _login(app, qq_user_id: str, password: str) -> TestClient:
    client = TestClient(app)
    response = client.post(
        "/platform/api/auth/login",
        json={"username": qq_user_id, "password": password},
    )
    assert response.status_code == 200
    return client


def _publish_scenario(
    client: TestClient,
    *,
    name: str,
    publish_level: str,
    grant_group: str | None = None,
):
    created = client.post(
        "/platform/api/author/scenarios",
        json={"name": name, "seriesId": None},
    )
    assert created.status_code == 201
    scenario = created.json()
    published = client.post(
        f"/platform/api/author/scenarios/{scenario['id']}/versions",
        json={
            "ruleStack": [],
            "backgroundStack": [],
            "minPlayers": 2,
            "maxPlayers": 4,
        },
    )
    assert published.status_code == 201
    ContentEntryService(ContentEntryStore(client.app.state.engine)).persist_document(
        published.json()["id"],
        "scenario",
        {
            "meta": {"scenarioId": scenario["id"], "title": name},
            "scenes": [{"id": "scene.entry", "title": "Opening"}],
        },
        audience_by_key={"meta": ["public"], "scenes": ["public"]},
    )
    assert client.post(
        f"/platform/api/author/scenarios/{scenario['id']}/publish-level",
        json={"publishLevel": publish_level},
    ).status_code == 200
    if grant_group is not None:
        assert client.post(
            f"/platform/api/author/scenarios/{scenario['id']}/grants",
            json={"granteeType": "group", "granteeId": grant_group},
        ).status_code == 200
    return scenario


def test_phase3a_complete_table_lifecycle_invitation_deadline_and_group_authorization(
    tmp_path: Path,
):
    clock = FakeClock()
    app = create_app(
        Settings(
            _env_file=None,
            model_provider="fake",
            model_response_cache_enabled=False,
            trpg_db_url=f"sqlite:///{tmp_path / 'phase3a-e2e.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            trpg_skill_source=tmp_path / "skill",
            napcat_access_token="test-token",
            public_base_url="http://localhost:8000/",
        )
    )
    app.state.platform_clock = clock
    validation_bridge = RecordingValidationBridge()
    app.state.table_run_service.validation_bridge = validation_bridge
    for group_id in ("91001", "91002", "91003"):
        app.state.group_whitelist_store.add(group_id)
    author_provision = app.state.account_service.provision("92001", now=clock.now)
    host_provision = app.state.account_service.provision(
        "92002",
        can_create=False,
        now=clock.now,
    )
    author = _login(app, "92001", author_provision.initial_password)
    host = _login(app, "92002", host_provision.initial_password)
    public_scenario = _publish_scenario(
        author,
        name="Public Crossing",
        publish_level="public",
    )
    targeted_scenario = _publish_scenario(
        author,
        name="Targeted Crossing",
        publish_level="targeted",
        grant_group="91002",
    )
    notifier = FakeNotifier()
    app.state.table_deadline_scheduler = TableDeadlineScheduler(
        tables=app.state.play_table_store,
        seats=app.state.play_table_seat_store,
        notifier=notifier,
        clock=clock,
    )

    with host.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            _group_event(
                message_id=1,
                group_id=91001,
                user_id=92002,
                text=f"/开桌 {public_scenario['shareCode'].lower()}",
            )
        )
        opened_group = websocket.receive_json()
        opened_private = websocket.receive_json()
        assert opened_group["action"] == "send_group_msg"
        assert public_scenario["name"] in opened_group["params"]["message"]
        assert opened_private["action"] == "send_private_msg"
        table = app.state.play_table_store.list_by_group("91001")[0]
        assert table.status == "preparing"
        assert table.host_account_id == host_provision.account.id

        websocket.send_json(
            _group_event(
                message_id=2,
                group_id=91001,
                user_id=92002,
                text="/邀请",
                mention=92003,
            )
        )
        invitation = websocket.receive_json()
        invitation_ack = websocket.receive_json()
        assert invitation["action"] == "send_private_msg"
        assert invitation_ack["action"] == "send_group_msg"
        invite_message = invitation["params"]["message"]
        assert "私线内容将在结团后公开" in invite_message
        password_match = PASSWORD_RE.search(invite_message)
        assert password_match is not None
        player_password = password_match.group(1)

    player_account = app.state.account_store.get_by_qq_user_id("92003")
    assert player_account is not None
    player_seat = app.state.play_table_seat_store.get_by_player(table.id, player_account.id)
    assert player_seat.reachable is True
    player = _login(app, "92003", player_password)
    assert player.post(
        f"/platform/api/tables/{table.id}/respond",
        json={"accept": True},
    ).status_code == 200
    player_card = player.post(
        f"/platform/api/tables/{table.id}/cards",
        json={"name": "Player Hero", "sheet": {"resolve": 3}, "ruleVersionRef": None},
    )
    assert player_card.status_code == 201
    player_card_id = player_card.json()["card"]["id"]
    assert player.post(
        f"/platform/api/tables/{table.id}/ready",
        json={"ready": True},
    ).status_code == 200
    assert app.state.play_table_store.get(table.id).status == "preparing"

    with host.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            _group_event(message_id=3, group_id=91001, user_id=92002, text="/桌况")
        )
        status_action = websocket.receive_json()
        status_text = status_action["params"]["message"]
        assert "92003：已接受 / 已就绪" in status_text
        assert "92002：已接受 / 未就绪" in status_text

    clock.now = BASE_TIME + timedelta(days=3, hours=12)
    app.state.table_deadline_scheduler.tick(clock.now)
    assert [event[1] for event in notifier.private_events] == [host_provision.account.id]
    assert "一半" in notifier.private_events[-1][2]
    clock.now = BASE_TIME + timedelta(days=6)
    app.state.table_deadline_scheduler.tick(clock.now)
    assert len(notifier.private_events) == 2
    assert "24 小时" in notifier.private_events[-1][2]
    clock.now = BASE_TIME + timedelta(days=7)
    app.state.table_deadline_scheduler.tick(clock.now)
    assert len(notifier.private_events) == 3
    assert notifier.private_events[-1][1] == host_provision.account.id
    assert len(notifier.group_events) == 1
    assert app.state.play_table_store.get(table.id).decision_requested_at is not None

    extended = host.post(
        f"/platform/api/tables/{table.id}/decide",
        json={
            "action": "extend",
            "deadlineAt": (BASE_TIME + timedelta(days=10)).isoformat(),
        },
    )
    assert extended.status_code == 200
    assert extended.json()["decisionRequestedAt"] is None
    assert extended.json()["finalRemindedAt"] is None

    host_card = host.post(
        f"/platform/api/tables/{table.id}/cards",
        json={"name": "Host Hero", "sheet": {"resolve": 4}, "ruleVersionRef": None},
    )
    assert host_card.status_code == 201
    host_card_id = host_card.json()["card"]["id"]
    assert host.post(
        f"/platform/api/tables/{table.id}/ready",
        json={"ready": True},
    ).status_code == 200
    assert app.state.play_table_store.get(table.id).status == "ready"

    with host.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            _group_event(message_id=4, group_id=91001, user_id=92002, text="/开始")
        )
        started = websocket.receive_json()
        assert "正式开始" in started["params"]["message"]
        assert len(validation_bridge.calls) == 1
    assert app.state.play_table_store.get(table.id).status == "active"
    assert len(app.state.card_snapshot_store.list_for_table(table.id)) == 2

    with host.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            _group_event(
                message_id=5,
                group_id=91001,
                user_id=92002,
                text=f"/开桌 {public_scenario['shareCode']}",
            )
        )
        websocket.receive_json()
        websocket.receive_json()
        second = app.state.play_table_store.list_by_group("91001")[-1]
        assert second.status == "preparing"
        app.state.table_service.invite(
            host_provision.account.id,
            second.id,
            player_account.qq_user_id,
            now=clock.now,
        )
        app.state.table_service.respond(player_account.id, second.id, accept=True, now=clock.now)
        assert player.post(
            f"/platform/api/tables/{second.id}/assign-card",
            json={"cardId": player_card_id},
        ).status_code == 200
        assert player.post(
            f"/platform/api/tables/{second.id}/ready",
            json={"ready": True},
        ).status_code == 200
        assert host.post(
            f"/platform/api/tables/{second.id}/assign-card",
            json={"cardId": host_card_id},
        ).status_code == 200
        assert host.post(
            f"/platform/api/tables/{second.id}/ready",
            json={"ready": True},
        ).status_code == 200
        websocket.send_json(
            _group_event(message_id=6, group_id=91001, user_id=92002, text="/开始")
        )
        conflict = websocket.receive_json()
        assert "已有进行中或挂起" in conflict["params"]["message"]
    assert app.state.card_snapshot_store.list_for_table(second.id) == []

    migrated = app.state.table_service.migrate_group(
        host_provision.account.id,
        second.id,
        "91002",
        now=clock.now,
    )
    assert migrated.group_id == "91002"
    with pytest.raises(TableError, match="group_active_table_conflict"):
        app.state.table_service.migrate_group(
            host_provision.account.id,
            second.id,
            "91001",
            now=clock.now,
        )
    with pytest.raises(TableError, match="group_not_whitelisted"):
        app.state.table_service.migrate_group(
            host_provision.account.id,
            second.id,
            "91999",
            now=clock.now,
        )

    with host.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        websocket.send_json(
            _group_event(
                message_id=7,
                group_id=91002,
                user_id=92002,
                text=f"/开桌 {targeted_scenario['shareCode']}",
            )
        )
        targeted_opened = websocket.receive_json()
        websocket.receive_json()
        assert targeted_scenario["name"] in targeted_opened["params"]["message"]
        websocket.send_json(
            _group_event(
                message_id=8,
                group_id=91003,
                user_id=92002,
                text=f"/开桌 {targeted_scenario['shareCode']}",
            )
        )
        denied = websocket.receive_json()
        assert "没有找到这个剧本码,或你没有在本群开它的授权" in denied["params"]["message"]

    def scenario_ids_for_group(group_id: str) -> list[str]:
        result = []
        for play_table in app.state.play_table_store.list_by_group(group_id):
            version = app.state.scenario_store.get_version(play_table.scenario_version_id)
            result.append(version.scenario_id)
        return result

    assert targeted_scenario["id"] in scenario_ids_for_group("91002")
    assert targeted_scenario["id"] not in scenario_ids_for_group("91003")
