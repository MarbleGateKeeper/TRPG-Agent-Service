import re

from sqlalchemy import select

from tests.support.providers import StaticProvider
from trpg_service.build_workbench.document_contracts import canonical_content_hash
from trpg_service.build_workbench.session_runner import BuildWorkbenchSessionRunner
from trpg_service.stage_sessions.service import InMemoryStageSessionService
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import StageSessionRecord
from trpg_service.storage.repositories import list_stage_session_events


async def test_workbench_session_runner_sends_web_inbound_to_existing_session(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'workbench-runner.db'}")
    create_tables(engine)
    stage_session_id = "stg_workbench_runner"
    group_id = "group_100"
    owner_user_id = "owner_200"
    selected_material_ids = ["mat_1", "mat_2"]
    premise = "A comet opens the observatory vault."
    source_anchors = [
        {
            "productType": "scenario",
            "sourceKind": "draft-content",
            "sourceKey": "scenario:active-draft",
            "jsonPointer": "/premise",
            "revision": {
                "sourceRecordId": "draft_scn_1",
                "draftVersion": 1,
                "contentHash": canonical_content_hash(premise),
            },
        }
    ]
    with session_scope(engine) as session:
        session.add(
            StageSessionRecord(
                id=stage_session_id,
                stage="build-world",
                scope="group",
                group_id=group_id,
                user_id=owner_user_id,
                status="active",
                workspace={
                    "draftVersions": [
                        {
                            "id": "draft_scn_1",
                            "draftType": "scenario",
                            "version": 1,
                            "title": "Cobalt Observatory",
                            "content": {"premise": premise},
                        }
                    ],
                    "buildWorkbench": {
                        "session": {
                            "groupId": group_id,
                            "ownerUserId": owner_user_id,
                        }
                    }
                },
            )
        )

    provider = StaticProvider("Workbench response.")
    stage_session_service = InMemoryStageSessionService(provider=provider, engine=engine)
    runner = BuildWorkbenchSessionRunner(stage_session_service)

    result = await runner.send_message(
        stage_session_id=stage_session_id,
        group_id=group_id,
        owner_user_id=owner_user_id,
        text="Continue the city draft.",
        intent="change-request",
        source_anchors=source_anchors,
        selected_material_ids=selected_material_ids,
    )

    assert result.public_replies == ["Workbench response."]
    with session_scope(engine) as session:
        records = list(session.scalars(select(StageSessionRecord)))
        stage_session = session.get(StageSessionRecord, stage_session_id)
        record_ids = [record.id for record in records]
        workspace = dict(stage_session.workspace)
        events = [
            {"kind": event.kind, "payload": dict(event.payload)}
            for event in list_stage_session_events(session, stage_session_id)
        ]

    assert record_ids == [stage_session_id]
    assert workspace["_runtimeContext"] == {
        "stage": "build-world",
        "scope": "web",
        "groupId": group_id,
        "userId": owner_user_id,
        "messageId": events[0]["payload"]["messageId"],
        "stageSessionId": stage_session_id,
        "attachments": [],
        "raw": {
            "source": "build-workbench",
            "intent": "change-request",
            "sourceAnchors": source_anchors,
            "selectedMaterialIds": selected_material_ids,
        },
    }
    assert [event["kind"] for event in events] == [
        "inbound",
        "progress",
        "model-response",
    ]
    inbound_payload = events[0]["payload"]
    assert inbound_payload["stage"] == "build-world"
    assert inbound_payload["scope"] == "web"
    assert inbound_payload["groupId"] == group_id
    assert inbound_payload["userId"] == owner_user_id
    assert inbound_payload["text"] == "Continue the city draft."
    assert re.fullmatch(r"web_[0-9a-f]{32}", inbound_payload["messageId"])
    assert inbound_payload["raw"] == {
        "source": "build-workbench",
        "intent": "change-request",
        "sourceAnchors": source_anchors,
        "selectedMaterialIds": selected_material_ids,
    }


async def test_workbench_session_runner_accepts_external_message_id(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'workbench-runner-id.db'}")
    create_tables(engine)
    stage_session_id = "stg_workbench_runner_id"
    with session_scope(engine) as session:
        session.add(
            StageSessionRecord(
                id=stage_session_id,
                stage="build-world",
                scope="group",
                group_id="group_100",
                user_id="owner_200",
                status="active",
                workspace={
                    "buildWorkbench": {
                        "session": {
                            "groupId": "group_100",
                            "ownerUserId": "owner_200",
                        }
                    }
                },
            )
        )

    provider = StaticProvider("Workbench response.")
    stage_session_service = InMemoryStageSessionService(provider=provider, engine=engine)
    runner = BuildWorkbenchSessionRunner(stage_session_service)

    await runner.send_message(
        stage_session_id=stage_session_id,
        group_id="group_100",
        owner_user_id="owner_200",
        text="Continue the city draft.",
        message_id="web_fixed123",
    )

    with session_scope(engine) as session:
        events = [
            {"kind": event.kind, "payload": dict(event.payload)}
            for event in list_stage_session_events(session, stage_session_id)
        ]

    assert events[0]["payload"]["messageId"] == "web_fixed123"
