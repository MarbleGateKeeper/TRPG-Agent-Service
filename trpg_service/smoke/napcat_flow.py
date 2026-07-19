import argparse
import asyncio
import json
import re
import tempfile
import warnings
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from trpg_service.adapters.napcat.onebot_events import NormalizedNapCatEvent
from trpg_service.ai.providers.fake import FakeModelProvider
from trpg_service.config import Settings
from trpg_service.library.content import ContentEntryService
from trpg_service.main import create_app
from trpg_service.storage.content_entries import ContentEntryStore
from trpg_service.storage.db import session_scope
from trpg_service.storage.table_run_repository import get_run

_NOW = datetime(2035, 7, 1, tzinfo=UTC)
_GROUP_ID = 100
_HOST_QQ = 200
_PLAYER_QQ = 201
_OUTSIDER_QQ = 202
_PASSWORD_RE = re.compile(r"初始密码[：:]\s*([A-Za-z0-9]{12})")
_PUBLIC_CANARY = "PHASE7_PLATFORM_PUBLIC_CANARY"
_PRIVATE_CANARY = "PHASE7_PLATFORM_PRIVATE_CANARY"
_REVEAL_CANARY = "PHASE7_PLATFORM_REVEAL_CANARY"
_SAFETY_CANARY = "PHASE7_PLATFORM_SAFETY_SOURCE_CANARY"
_SMOKE_RULE_ENGINE_SOURCE = """\
def resolve(request, state):
    return {"ok": True}


def run_examples():
    return [
        {
            "desc": "offline smoke rule package self-check",
            "passed": True,
            "expected": True,
            "got": True,
        }
    ]
"""


def run_offline_napcat_flow(root: str | Path | None = None) -> dict:
    from fastapi.testclient import TestClient

    root_path = (
        Path(root).resolve()
        if root is not None
        else Path(tempfile.mkdtemp(prefix="og-smoke-")).resolve()
    )
    root_path.mkdir(parents=True, exist_ok=True)
    app = create_app(
        settings=Settings(
            _env_file=None,
            model_provider="fake",
            model_response_cache_enabled=False,
            trpg_db_url=f"sqlite:///{root_path / 'smoke.db'}",
            trpg_artifact_root=root_path / "artifacts",
            napcat_access_token="test-token",
            public_base_url="http://localhost:8000/",
        )
    )
    app.state.platform_clock = lambda: _NOW
    app.state.group_whitelist_store.add(str(_GROUP_ID))
    app.state.table_run_service.validation_bridge = SimpleNamespace(
        validate=lambda _path, schema=None: SimpleNamespace(ok=True, returncode=0)
    )

    client = TestClient(app)
    with client.websocket_connect("/ws/napcat?access_token=test-token") as websocket:
        host_credentials = _auto_provision_host(app, websocket)
        host_client = _login(app, _HOST_QQ, host_credentials["password"])
        scenario = _publish_scenario(app, host_credentials["account"].id)
        table, opened = _open_table(app, websocket, scenario.share_code)
        invitation = _invite_player(app, websocket, table.id)
        player_client = _login(app, _PLAYER_QQ, invitation["password"])
        outsider, outsider_password = _provision_outsider(app)
        outsider_client = _login(app, _OUTSIDER_QQ, outsider_password)

        accepted = player_client.post(
            f"/platform/api/tables/{table.id}/respond",
            json={"accept": True},
        )
        card_results = _create_and_ready_cards(
            app,
            table.id,
            scenario.rule_version_id,
            host_client,
            player_client,
        )
        safety = player_client.post(
            f"/platform/api/tables/{table.id}/safety",
            json={"text": _SAFETY_CANARY},
        )
        _persist_reveal(app, table.scenario_version_id)
        started = _start_table(app, websocket, table.id)
        run = _run_public_and_private_turn(app, table.id, host_credentials["account"])
        settlement_actions = _settle_table(websocket)

        settlement = host_client.get(
            f"/platform/api/tables/{table.id}/settlement"
        )
        record = host_client.get(f"/platform/api/tables/{table.id}/record")
        personal = player_client.get("/platform/api/me/record")
        author = host_client.get(
            f"/platform/api/author/scenarios/{scenario.id}/tables"
        )
        record_payload = record.json()
        resource_reads = _read_record_resources(host_client, table.id, record_payload)
        outsider_record = outsider_client.get(f"/platform/api/tables/{table.id}/record")
        public_resource_id = next(
            item["resourceId"]
            for item in record_payload["resources"]
            if item["kind"] == "public"
        )
        outsider_resource = outsider_client.get(
            f"/platform/api/tables/{table.id}/record/members/{public_resource_id}"
        )

    settlement_payload = settlement.json()
    decision = app.state.play_table_settlement_decision_store.completed_for_table(table.id)
    final_table = app.state.play_table_store.get(table.id)
    link = app.state.play_table_run_store.get_for_play_table(table.id)
    snapshots = app.state.card_snapshot_store.list_for_table(table.id)
    personal_payload = personal.json()
    author_payload = author.json()
    resource_ids = [item["resourceId"] for item in record_payload["resources"]]
    private_user_ids = sorted(
        action["params"]["user_id"]
        for action in run["actions"]
        if action["action"] == "send_private_msg"
    )
    terminal_kind = _terminal_node_kind(
        personal_payload,
        card_results["playerCardId"],
    )
    author_table = next(
        (item for item in author_payload.get("tables", []) if item["id"] == table.id),
        None,
    )
    serialized_records = json.dumps(
        [
            settlement_payload,
            record_payload,
            personal_payload,
            author_payload,
            resource_reads,
        ],
        ensure_ascii=False,
    )
    resource_text = "\n".join(item.get("text", "") for item in resource_reads)
    resource_kinds = {item["kind"] for item in record_payload["resources"]}

    checks = {
        "hostAutoProvisioned": host_credentials["created"],
        "playerAutoProvisioned": invitation["created"],
        "webLogin": host_client.cookies.get("platform_session") is not None
        and player_client.cookies.get("platform_session") is not None,
        "tableOpened": opened and table is not None,
        "invitationDelivered": invitation["delivered"] and accepted.status_code == 200,
        "cardsReady": card_results["ready"],
        "snapshotsCreated": len(snapshots) == 2,
        "runStarted": started and link is not None,
        "publicAndPrivateDelivery": run["groupActions"] >= 1
        and private_user_ids == [_HOST_QQ, _PLAYER_QQ],
        "runStatePersisted": bool(run["currentRunArtifactId"]),
        "settlementCompleted": final_table is not None
        and final_table.status == "settled"
        and settlement.status_code == 200
        and len(settlement_actions) == 3,
        "settlementRefsReadable": _PUBLIC_CANARY in resource_text
        and resource_text.count(_PRIVATE_CANARY) >= 2
        and _REVEAL_CANARY in resource_text
        and len(resource_reads) == len(record_payload["resources"])
        and resource_kinds >= {"public", "private", "reveal-on-settlement"},
        "decisionNarrativeRecorded": decision is not None
        and bool(decision.narrative)
        and record_payload.get("endingNarrative") == decision.narrative,
        "recordsHallReadable": record.status_code == 200
        and personal.status_code == 200
        and author.status_code == 200
        and terminal_kind == "settled"
        and author_table is not None
        and author_table.get("record") is not None
        and all(re.fullmatch(r"rr_[0-9a-f]{40}", value) for value in resource_ids)
        and outsider_record.status_code == 404
        and outsider_resource.status_code == 404,
        "safetySourceWithheld": safety.status_code == 200
        and _SAFETY_CANARY not in serialized_records
        and "safety-source" not in resource_kinds,
    }
    return {
        "ok": all(checks.values()),
        "root": str(root_path),
        "accounts": {
            "hostQqUserId": str(_HOST_QQ),
            "playerQqUserId": str(_PLAYER_QQ),
            "autoProvisioned": checks["hostAutoProvisioned"]
            and checks["playerAutoProvisioned"],
            "webLogin": checks["webLogin"],
        },
        "table": {
            "tableId": table.id,
            "runId": link.run_id if link is not None else None,
            "seatCount": len(app.state.play_table_seat_store.seats_for(table.id)),
            "cardSnapshotCount": len(snapshots),
        },
        "run": {
            "currentRunArtifactId": run["currentRunArtifactId"],
            "groupActions": run["groupActions"],
            "privateUserIds": private_user_ids,
        },
        "settlement": {
            "status": "completed" if decision is not None else "missing",
            "publicLogRef": settlement_payload.get("publicLog"),
            "privateLogRefs": settlement_payload.get("privateLines") or [],
            "revealRef": (settlement_payload.get("revealEntries") or [None])[0],
            "decisionNarrative": decision.narrative if decision is not None else None,
        },
        "records": {
            "tableRecordReadable": record.status_code == 200,
            "personalRecordReadable": personal.status_code == 200
            and terminal_kind == "settled",
            "authorRecordReadable": author.status_code == 200 and author_table is not None,
            "resourceIdsOpaque": bool(resource_ids)
            and all(re.fullmatch(r"rr_[0-9a-f]{40}", value) for value in resource_ids),
            "outsiderGets404": outsider_record.status_code == 404
            and outsider_resource.status_code == 404,
            "safetyCanaryWithheld": _SAFETY_CANARY not in serialized_records,
            "terminalNodeKind": terminal_kind,
            "authorScenarioId": scenario.id,
        },
        "checks": checks,
    }


def _auto_provision_host(app: Any, websocket) -> dict:
    websocket.send_json(_group_message(1, _HOST_QQ, "hello"))
    action = websocket.receive_json()
    account = app.state.account_store.get_by_qq_user_id(str(_HOST_QQ))
    return {
        "account": account,
        "password": _initial_password(action),
        "created": account is not None
        and action["action"] == "send_private_msg"
        and action["params"]["user_id"] == _HOST_QQ,
    }


def _publish_scenario(app: Any, author_id: str):
    series = app.state.library_service.create_series(
        author_id,
        name="Phase Seven Chronicle",
        now=_NOW,
    )
    rules = app.state.library_service.create_content_package(
        author_id,
        name="Phase Seven Rules",
        kind="rule",
        overlay=False,
        series_id=series.id,
        now=_NOW,
    )
    rule_version = app.state.library_service.publish_content_package_version(
        author_id,
        rules.id,
        artifact_id=None,
        migration_notes=None,
        now=_NOW,
    )
    _persist_rule_package(app, rule_version.id, rules.id, rules.name)
    scenario = app.state.library_service.create_scenario(
        author_id,
        name="Phase Seven Crossing",
        series_id=series.id,
        now=_NOW,
    )
    scenario_version = app.state.library_service.publish_scenario_version(
        author_id,
        scenario.id,
        rule_stack=[rule_version.id],
        background_stack=[],
        min_players=2,
        max_players=4,
        artifact_id=None,
        migration_notes=None,
        now=_NOW,
    )
    ContentEntryService(ContentEntryStore(app.state.engine)).persist_document(
        scenario_version.id,
        "scenario",
        {
            "meta": {"scenarioId": scenario.id, "title": scenario.name},
            "scenes": [{"id": "scene.entry", "title": "The Crossing"}],
        },
        audience_by_key={"meta": ["public"], "scenes": ["public"]},
    )
    app.state.library_service.create_canon_node(
        author_id,
        series.id,
        parent_id=None,
        title="Phase Seven Root",
        anchored_stack=[],
        accumulated_overlays=[],
        openable=True,
        now=_NOW,
    )
    app.state.library_service.set_publish_level(
        author_id,
        "scenario",
        scenario.id,
        "public",
        now=_NOW,
    )
    scenario.rule_version_id = rule_version.id
    return scenario


def _persist_rule_package(
    app: Any,
    version_id: str,
    package_id: str,
    title: str,
) -> None:
    payload = {
        "meta": {
            "id": package_id,
            "version": "1.0",
            "title": title,
        },
        "entry": "engine.py",
        "rulesDoc": "rules.md",
        "engineSource": _SMOKE_RULE_ENGINE_SOURCE,
        "rulesText": f"# {title}\n",
        "resolveRequestSchema": {
            "type": "object",
            "additionalProperties": True,
        },
        "resolveResultSchema": {
            "type": "object",
            "additionalProperties": True,
        },
    }
    app.state.content_entry_service.persist_document(
        version_id,
        "rule-package",
        payload,
        audience_by_key={key: ["owner"] for key in payload},
    )


def _open_table(app: Any, websocket, share_code: str):
    websocket.send_json(_group_message(2, _HOST_QQ, f"/开桌 {share_code}"))
    group_action = websocket.receive_json()
    private_action = websocket.receive_json()
    table = app.state.play_table_store.list_by_group(str(_GROUP_ID))[0]
    opened = (
        group_action["action"] == "send_group_msg"
        and private_action["action"] == "send_private_msg"
        and table.id in group_action["params"]["message"]
        and f"/platform/tables/{table.id}" in private_action["params"]["message"]
    )
    return table, opened


def _invite_player(app: Any, websocket, table_id: str) -> dict:
    websocket.send_json(
        _group_message(3, _HOST_QQ, "/邀请", mention_user_id=_PLAYER_QQ)
    )
    private_action = websocket.receive_json()
    group_action = websocket.receive_json()
    account = app.state.account_store.get_by_qq_user_id(str(_PLAYER_QQ))
    message = private_action["params"]["message"]
    return {
        "password": _initial_password(private_action),
        "created": account is not None and "初始密码" in message,
        "delivered": private_action["action"] == "send_private_msg"
        and private_action["params"]["user_id"] == _PLAYER_QQ
        and "私线内容将在结团后公开" in message
        and f"/platform/tables/{table_id}" in message
        and group_action["action"] == "send_group_msg",
    }


def _provision_outsider(app: Any):
    provision = app.state.account_service.provision(str(_OUTSIDER_QQ), now=_NOW)
    return provision.account, provision.initial_password


def _login(app: Any, qq_user_id: int, password: str):
    from fastapi.testclient import TestClient

    client = TestClient(app)
    response = client.post(
        "/platform/api/auth/login",
        json={"username": str(qq_user_id), "password": password},
    )
    if response.status_code != 200:
        raise RuntimeError(f"offline smoke login failed for {qq_user_id}")
    return client


def _create_and_ready_cards(
    app: Any,
    table_id: str,
    rule_version_id: str,
    host_client,
    player_client,
) -> dict:
    results = []
    for client, name in (
        (host_client, "Phase Seven Host"),
        (player_client, "Phase Seven Player"),
    ):
        created = client.post(
            f"/platform/api/tables/{table_id}/cards",
            json={
                "name": name,
                "sheet": {"name": name, "resolve": 4},
                "ruleVersionRef": rule_version_id,
            },
        )
        ready = client.post(
            f"/platform/api/tables/{table_id}/ready",
            json={"ready": True},
        )
        results.append((created, ready))
    console = host_client.get(f"/platform/api/tables/{table_id}/console")
    return {
        "playerCardId": results[1][0].json()["card"]["id"],
        "ready": all(created.status_code == 201 for created, _ in results)
        and all(ready.status_code == 200 for _, ready in results)
        and console.status_code == 200
        and all(seat["ready"] for seat in console.json()["seats"]),
    }


def _persist_reveal(app: Any, scenario_version_id: str) -> None:
    app.state.content_entry_service.persist_entry(
        version_ref=scenario_version_id,
        document="truth",
        document_key="phase-seven-crossing",
        payload={"text": _REVEAL_CANARY},
        audience=["reveal-on-settlement"],
        position=0,
        document_role="scenario-truth",
    )


def _start_table(app: Any, websocket, table_id: str) -> bool:
    websocket.send_json(_group_message(4, _HOST_QQ, "/开始"))
    action = websocket.receive_json()
    table = app.state.play_table_store.get(table_id)
    return (
        action["action"] == "send_group_msg"
        and table is not None
        and table.status == "active"
        and app.state.play_table_run_store.get_for_play_table(table_id) is not None
    )


def _run_public_and_private_turn(app: Any, table_id: str, host_account: Any) -> dict:
    link = app.state.play_table_run_store.get_for_play_table(table_id)
    seats = app.state.play_table_seat_store.seats_for(table_id)
    accounts = {
        account.id: account
        for account in (
            host_account,
            app.state.account_store.get_by_qq_user_id(str(_PLAYER_QQ)),
        )
    }
    seat_keys = {
        account_id: app.state.floor_runtime.seat_binding_store.seat_key_for_run_user(
            link.table_id,
            link.run_id,
            accounts[account_id].qq_user_id,
        )
        for account_id in (seat.player_account_id for seat in seats)
    }
    response_text = "\n".join(
        [f"〔公开〕{_PUBLIC_CANARY}"]
        + [
            f"〔私·{seat_key}〕{_PRIVATE_CANARY}_{accounts[account_id].qq_user_id}"
            for account_id, seat_key in seat_keys.items()
        ]
    )
    app.state.floor_runtime.provider = FakeModelProvider(
        {"run": response_text, "run-world": response_text}
    )
    actions = asyncio.run(
        app.state.floor_runtime.process_run_events(
            [
                NormalizedNapCatEvent(
                    kind="message",
                    scope="private",
                    user_id=str(_PLAYER_QQ),
                    group_id=None,
                    message_id="phase7-private",
                    text="I listen beyond the crossing.",
                    raw={},
                ),
                NormalizedNapCatEvent(
                    kind="message",
                    scope="group",
                    user_id=str(_HOST_QQ),
                    group_id=str(_GROUP_ID),
                    message_id="phase7-go",
                    text="/go",
                    raw={},
                ),
            ]
        )
    )
    with session_scope(app.state.engine) as session:
        run = get_run(session, link.run_id)
        current_run_artifact_id = run.current_run_artifact_id
    return {
        "actions": actions,
        "groupActions": sum(action["action"] == "send_group_msg" for action in actions),
        "currentRunArtifactId": current_run_artifact_id,
    }


def _settle_table(websocket) -> list[dict]:
    websocket.send_json(_group_message(5, _HOST_QQ, "/结团"))
    requested = websocket.receive_json()
    websocket.send_json(_group_message(6, _HOST_QQ, "/选 1"))
    narrative = websocket.receive_json()
    completed = websocket.receive_json()
    return [requested, narrative, completed]


def _read_record_resources(client, table_id: str, record: dict) -> list[dict]:
    payloads = []
    for resource in record["resources"]:
        response = client.get(
            f"/platform/api/tables/{table_id}/record/members/{resource['resourceId']}",
            params={"offset": 0, "limit": 20_000},
        )
        if response.status_code == 200:
            payloads.append(response.json())
    return payloads


def _terminal_node_kind(personal_record: dict, card_id: str) -> str | None:
    card = next(
        (item for item in personal_record.get("cards", []) if item["id"] == card_id),
        None,
    )
    if card is None:
        return None
    node = next(
        (item for item in card.get("nodes", []) if item["kind"] in {"settled", "aborted"}),
        None,
    )
    return node["kind"] if node is not None else None


def _initial_password(action: dict) -> str:
    match = _PASSWORD_RE.search(action["params"]["message"])
    if match is None:
        raise RuntimeError("offline smoke credential message has no initial password")
    return match.group(1)


def _group_message(
    message_id: int,
    user_id: int,
    raw_message: str,
    *,
    mention_user_id: int | None = None,
) -> dict:
    event = {
        "post_type": "message",
        "message_type": "group",
        "group_id": _GROUP_ID,
        "user_id": user_id,
        "message_id": message_id,
        "raw_message": raw_message,
    }
    if mention_user_id is not None:
        event["message"] = [
            {"type": "text", "data": {"text": f"{raw_message} "}},
            {"type": "at", "data": {"qq": str(mention_user_id)}},
        ]
    return event


def main() -> int:
    parser = argparse.ArgumentParser(description="Run offline NapCat flow smoke.")
    parser.add_argument("--root", help="Optional output root for smoke artifacts.")
    parser.add_argument("--pretty", action="store_true", help="Print indented JSON.")
    args = parser.parse_args()
    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore",
            message=r"Using `httpx` with `starlette\.testclient` is deprecated.*",
        )
        report = run_offline_napcat_flow(args.root)
    print(json.dumps(report, ensure_ascii=False, indent=2 if args.pretty else None))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
