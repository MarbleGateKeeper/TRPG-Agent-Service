"""Mega-scale build workbench smoke: segment-by-segment generation metrics.

Usage:
    python -m trpg_service.smoke.workbench_mega --yes [--segments 3]

Requires a configured model provider (.env). Burns real tokens.
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from trpg_service.build_workbench.tokens import BuildWorkbenchTokenService
from trpg_service.config import Settings
from trpg_service.main import create_app
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import StageSessionRecord

STAGE_SESSION_ID = "stg_mega_smoke"
OWNER = "mega-owner"
GROUP = "mega-group"
MEGA_INTENT = (
    "我要做一个大型多幕战役剧本:一座会随季节迁移的浮空城,五个派系,"
    "至少四幕、每幕多场景。规模尽量大,先给我规划,然后分段生成。"
)


def _client() -> TestClient:
    app = create_app(settings=Settings())
    return TestClient(app)


def _seed_session(client: TestClient) -> str:
    timestamp = datetime.now(UTC)
    now = timestamp.isoformat()
    workspace = {
        "buildWorkbench": {
            "session": {
                "status": "active",
                "groupId": GROUP,
                "ownerUserId": OWNER,
                "lastActivityAt": now,
                "activeIdleExpiresAt": (timestamp + timedelta(days=14)).isoformat(),
                "artifactRetentionExpiresAt": (timestamp + timedelta(days=30)).isoformat(),
                "materialRetentionExpiresAt": (timestamp + timedelta(days=30)).isoformat(),
            },
            "materials": [],
        }
    }
    with session_scope(client.app.state.engine) as session:
        record = session.get(StageSessionRecord, STAGE_SESSION_ID)
        if record is None:
            session.add(
                StageSessionRecord(
                    id=STAGE_SESSION_ID,
                    stage="build-world",
                    scope="web",
                    group_id=GROUP,
                    user_id=OWNER,
                    status="active",
                    workspace=workspace,
                    created_at=timestamp,
                    updated_at=timestamp,
                )
            )
        else:
            record.stage = "build-world"
            record.scope = "web"
            record.group_id = GROUP
            record.user_id = OWNER
            record.status = "active"
            record.workspace = workspace
            record.updated_at = timestamp
    token = BuildWorkbenchTokenService(client.app.state.engine).create_owner_token(
        stage_session_id=STAGE_SESSION_ID,
        group_id=GROUP,
        owner_user_id=OWNER,
    ).token
    response = client.post("/build-workbench/api/auth/consume-token", json={"token": token})
    response.raise_for_status()
    return token


def _run_turn(client: TestClient, text: str) -> dict:
    started = time.time()
    accepted = client.post("/build-workbench/api/messages", json={"text": text})
    accepted.raise_for_status()
    root_turn_id = accepted.json()["rootTurnId"]
    while True:
        turn = client.get(f"/build-workbench/api/turns/{root_turn_id}").json()
        if turn["status"] not in {"running", "pausing"}:
            turn["elapsedSeconds"] = round(time.time() - started, 1)
            return turn
        time.sleep(2)


def _workspace_stats(client: TestClient) -> dict:
    with session_scope(client.app.state.engine) as session:
        record = session.get(StageSessionRecord, STAGE_SESSION_ID)
        workspace = record.workspace or {}
    drafts = workspace.get("draftVersions") or []
    return {
        "workspaceBytes": len(json.dumps(workspace, ensure_ascii=False).encode("utf-8")),
        "draftVersions": len(drafts),
        "prunedVersions": sum(1 for d in drafts if "content" not in d),
        "latestSections": list((drafts[-1].get("content") or {}).keys()) if drafts else [],
    }


def _print_turn(index: int, turn: dict) -> None:
    result = turn.get("result") or {}
    replies = result.get("replies") or []
    options = result.get("authorOptions") or []
    print(
        f"turn {index}: status={turn['status']} elapsed={turn.get('elapsedSeconds')}s "
        f"steps={len(turn.get('steps') or [])} replyChars={sum(len(r) for r in replies)} "
        f"options={[o.get('label') for o in options]}"
    )


_CONTINUE_HINTS = ("继续", "成立", "推荐", "采用")


def _next_message(turn: dict) -> str:
    # 像作者一样应答:模型停在里程碑闸门摆出选项时,先接受一个选项,
    # 否则才催"继续生成下一段"。
    options = (turn.get("result") or {}).get("authorOptions") or []
    labels = [o.get("label") for o in options if isinstance(o.get("label"), str)]
    for label in labels:
        if any(hint in label for hint in _CONTINUE_HINTS):
            return label
    if labels:
        return labels[0]
    return "继续生成下一段"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--yes", action="store_true", help="confirm real token spend")
    parser.add_argument("--segments", type=int, default=3)
    args = parser.parse_args()
    if not args.yes:
        raise SystemExit("refusing to run without --yes (burns real model tokens)")

    client = _client()
    _seed_session(client)

    turn = _run_turn(client, MEGA_INTENT)
    _print_turn(0, turn)
    print(f"  workspace: {_workspace_stats(client)}")
    for index in range(1, args.segments + 1):
        message = _next_message(turn)
        print(f"  -> sending: {message}")
        turn = _run_turn(client, message)
        _print_turn(index, turn)
        print(f"  workspace: {_workspace_stats(client)}")

    validation = client.get("/build-workbench/api/readiness").json()
    print("readiness blockers:", len(validation["readiness"].get("blockers") or []))
    print("final:", json.dumps(_workspace_stats(client), ensure_ascii=False))


if __name__ == "__main__":
    main()
