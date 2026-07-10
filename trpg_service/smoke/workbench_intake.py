"""Live build workbench intake smoke for full material reading.

Usage:
    python -m trpg_service.smoke.workbench_intake --yes [--pretty]

Requires a configured live model provider. Burns real tokens.
"""
from __future__ import annotations

import argparse
import json
import time
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi.testclient import TestClient

from trpg_service.build_workbench.tokens import BuildWorkbenchTokenService
from trpg_service.config import Settings
from trpg_service.main import create_app
from trpg_service.smoke.live_model import LIVE_PROVIDER_NAMES
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import StageSessionRecord
from trpg_service.storage.repositories import list_stage_session_events

STAGE_SESSION_ID = "stg_intake_smoke"
OWNER = "intake-owner"
GROUP = "intake-group"
TAIL_MARKER = "尾段锚点-银铃车站"


def build_intake_material_text() -> str:
    opening = (
        "《雾港银线》设定资料\n"
        "这是一份给创世织机完整阅读的材料。前段描述海港、盐雾、旧电车与三条主要街区。\n"
    )
    middle = "\n".join(
        f"资料段 {index:03d}: 港区居民相信每到午夜，雾里会传来旧车铃声；"
        "守夜人用蓝盐灯记录异常，市政厅则隐瞒轨道仍在移动的事实。"
        for index in range(1, 155)
    )
    ending = (
        "\n后段真相: 城市地下仍有一座停运车站，只有失踪者名单上的名字能打开站门。\n"
        f"唯一后段锚点: {TAIL_MARKER}。\n"
        "请把这个锚点转化为剧本里的关键地点、强开场线索和最终选择。"
    )
    return f"{opening}\n{middle}\n{ending}"


def intake_metrics(events: list[Any], workspace: dict, replies: list[str]) -> dict[str, Any]:
    read_payloads = []
    for event in events:
        kind = _event_kind(event)
        payload = _event_payload(event)
        if kind != "tool-result" or payload.get("tool") != "read_material":
            continue
        result = payload.get("payload")
        if isinstance(result, dict):
            read_payloads.append(result)

    total_chars = 0
    covered_chars = 0
    for payload in read_payloads:
        total_chars = max(total_chars, _int(payload.get("totalChars")))
        text = payload.get("text")
        offset = _int(payload.get("offset"))
        if isinstance(text, str):
            covered_chars = max(covered_chars, offset + len(text))

    draft_versions = workspace.get("draftVersions")
    draft_count = len(draft_versions) if isinstance(draft_versions, list) else 0
    reply_text = "\n".join(reply for reply in replies if isinstance(reply, str))
    return {
        "readMaterialCalls": len(read_payloads),
        "readMaterialCoveredChars": covered_chars,
        "materialsTotalChars": total_chars,
        "readMaterialComplete": bool(total_chars and covered_chars >= total_chars),
        "draftPersisted": draft_count > 0,
        "draftVersionCount": draft_count,
        "tailMarker": TAIL_MARKER,
        "tailMarkerReferenced": TAIL_MARKER in reply_text,
    }


def run_workbench_intake_smoke(settings: Settings | None = None, *, timeout_s: float = 240.0) -> dict[str, Any]:
    settings = settings or Settings()
    provider_name = settings.model_provider.strip().casefold()
    report: dict[str, Any] = {
        "ok": False,
        "status": "blocked" if provider_name not in LIVE_PROVIDER_NAMES else "running",
        "provider": settings.model_provider,
        "model": settings.openai_model,
        "stageSessionId": STAGE_SESSION_ID,
    }
    if provider_name not in LIVE_PROVIDER_NAMES:
        report["reason"] = "configured provider is not a live model provider"
        return report

    try:
        client = TestClient(create_app(settings=settings))
    except Exception as exc:
        report["status"] = "blocked"
        report["reason"] = f"provider_or_app_unavailable:{type(exc).__name__}"
        return report

    _seed_session(client)
    material = _upload_material(client, build_intake_material_text())
    turn = _run_turn(
        client,
        (
            "请完整分页阅读我刚上传的文本材料，不要只看摘要。"
            "请先用 read_material 读到材料末尾，再保存一个 scenario 草稿；"
            "公开回复里请引用材料后半段出现的唯一锚点，并说明它如何成为剧本关键地点。"
        ),
        selected_material_ids=[material["id"]],
        timeout_s=timeout_s,
    )
    workspace, events = _workspace_and_events(client)
    metrics = intake_metrics(events, workspace, (turn.get("result") or {}).get("replies") or [])
    report.update(
        {
            "status": turn.get("status"),
            "rootTurnId": turn.get("rootTurnId"),
            "materialId": material["id"],
            "materialTitle": material.get("title") or material.get("fileName"),
            "metrics": metrics,
            "replies": (turn.get("result") or {}).get("replies") or [],
        }
    )
    report["ok"] = (
        turn.get("status") == "completed"
        and (metrics["readMaterialCalls"] >= 2 or metrics["readMaterialComplete"])
        and metrics["draftPersisted"]
    )
    return report


def _client() -> TestClient:
    return TestClient(create_app(settings=Settings()))


def _seed_session(client: TestClient) -> None:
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


def _upload_material(client: TestClient, text: str) -> dict:
    response = client.post(
        "/build-workbench/api/materials/upload",
        files={"file": ("intake-source.txt", text.encode("utf-8"), "text/plain")},
    )
    response.raise_for_status()
    return response.json()["material"]


def _run_turn(
    client: TestClient,
    text: str,
    *,
    selected_material_ids: list[str],
    timeout_s: float,
) -> dict:
    accepted = client.post(
        "/build-workbench/api/messages",
        json={"text": text, "selectedMaterialIds": selected_material_ids},
    )
    accepted.raise_for_status()
    root_turn_id = accepted.json()["rootTurnId"]
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        turn = client.get(f"/build-workbench/api/turns/{root_turn_id}").json()
        if turn["status"] not in {"running", "pausing"}:
            return turn
        time.sleep(2)
    raise TimeoutError(
        f"root task {root_turn_id} did not finish within {timeout_s}s"
    )


def _workspace_and_events(client: TestClient) -> tuple[dict, list[Any]]:
    with session_scope(client.app.state.engine) as session:
        record = session.get(StageSessionRecord, STAGE_SESSION_ID)
        workspace = deepcopy(record.workspace or {}) if record is not None else {}
        events = [
            {
                "kind": event.kind,
                "payload": deepcopy(event.payload if isinstance(event.payload, dict) else {}),
            }
            for event in list_stage_session_events(session, STAGE_SESSION_ID)
        ]
    return workspace, events


def _event_kind(event: Any) -> str | None:
    if isinstance(event, dict):
        return event.get("kind")
    return getattr(event, "kind", None)


def _event_payload(event: Any) -> dict:
    payload = event.get("payload") if isinstance(event, dict) else getattr(event, "payload", None)
    return payload if isinstance(payload, dict) else {}


def _int(value) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return max(0, value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--yes", action="store_true", help="confirm real token spend")
    parser.add_argument("--pretty", action="store_true", help="print indented JSON")
    parser.add_argument("--timeout", type=float, default=240.0)
    args = parser.parse_args()
    if not args.yes:
        print(
            json.dumps(
                {
                    "ok": False,
                    "status": "skipped",
                    "reason": "pass --yes to run the live workbench intake smoke",
                },
                ensure_ascii=False,
                indent=2 if args.pretty else None,
            )
        )
        return 2
    report = run_workbench_intake_smoke(timeout_s=args.timeout)
    print(json.dumps(report, ensure_ascii=False, indent=2 if args.pretty else None))
    if report.get("ok"):
        return 0
    return 2 if report.get("status") == "blocked" else 1


if __name__ == "__main__":
    raise SystemExit(main())
