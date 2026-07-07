from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.support.packages import (
    write_v2_prepared_session_package,
)
from trpg_service.artifact_packages import (
    ARTIFACT_FORMAT_VERSION,
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageSpec,
    ArtifactPackageWriter,
    MemberAudience,
    PackageStage,
    ReadPlanEntry,
    ReadProfile,
)
from trpg_service.artifacts.registry import ArtifactRegistry
from trpg_service.stage_sessions.artifact_delivery_tools import ArtifactDeliveryTools
from trpg_service.storage.artifact_repository import artifact_abs_path
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import ArtifactRecord


class RecordingBroker:
    def __init__(self, response: dict | None = None):
        self.response = response or {"ok": True, "data": {"file_id": "uploaded"}}
        self.calls: list[tuple[dict, int | None]] = []

    async def call(self, action: dict, timeout_sec: int | None = None) -> dict:
        self.calls.append((action, timeout_sec))
        return self.response


@pytest.fixture()
def engine(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'delivery.db'}")
    create_tables(engine)
    return engine


@pytest.fixture()
def artifact_file(tmp_path) -> Path:
    path = tmp_path / "sealed" / "obsidian.artifact-package.zip"
    path.parent.mkdir()
    path.write_bytes(b"sealed prepared session package")
    return path


@pytest.fixture()
def artifact_id(engine, artifact_file) -> str:
    record = ArtifactRecord(
        id="art_ready",
        kind="artifact-package",
        project_id=None,
        path=str(artifact_file),
        sha256="a" * 64,
        size_bytes=artifact_file.stat().st_size,
        validation_status="valid",
        validation_report=None,
        package_format_version="1.0",
        package_kind="artifact-package",
        domain_type="prepared-session",
        stage_produced_by="prepare",
        stage_handoff_to="run",
        primary_member_id="session.public",
        manifest={
            "artifactFormatVersion": "1.0",
            "packageKind": "artifact-package",
            "domainType": "prepared-session",
            "schemaVersion": "0.1",
            "id": "prepared.obsidian",
            "title": "Obsidian Table",
            "stage": {"producedBy": "prepare", "handoffTo": "run"},
            "primaryMemberId": "session.public",
            "source": {"type": "prepare-world-stage", "groupId": "100"},
            "capabilities": {},
            "dependencies": [],
        },
        source={"type": "prepare-world-stage", "groupId": "100"},
    )
    with session_scope(engine) as session:
        session.add(record)
    return "art_ready"


@pytest.fixture()
def workspace():
    return {
        "_runtimeContext": {
            "scope": "group",
            "groupId": "100",
            "userId": "200",
            "messageId": "evt_propose",
        }
    }


def assert_no_local_path(value, local_path: Path):
    encoded = json.dumps(value, ensure_ascii=False)
    assert str(local_path) not in encoded


def set_runtime_event(workspace: dict, message_id: str, user_id: str = "201") -> None:
    workspace["_runtimeContext"]["messageId"] = message_id
    workspace["_runtimeContext"]["userId"] = user_id


def register_package_artifact(
    engine,
    artifact_root: Path,
    source_path: Path,
    *,
    group_id: str = "100",
) -> str:
    registry = ArtifactRegistry(artifact_root, validation_bridge=None)
    with session_scope(engine) as session:
        artifact = registry.import_file(session, source_path, "prepare-world-stage")
        artifact.group_id = group_id
        artifact.source = {
            **dict(artifact.source or {}),
            "type": "prepare-world-stage",
            "groupId": group_id,
        }
        session.flush()
        session.refresh(artifact)
        return artifact.id


def write_all_public_package(path: Path) -> Path:
    spec = ArtifactPackageSpec(
        manifest=ArtifactManifest(
            artifact_format_version=ARTIFACT_FORMAT_VERSION,
            package_kind="artifact-package",
            domain_type="scenario",
            schema_version="1.0",
            id="scenario.all-public-delivery",
            title="All Public Delivery Scenario",
            stage=PackageStage(produced_by="build", handoff_to="prepare"),
            primary_member_id="scenario.main",
            created_at=datetime(2026, 7, 3, tzinfo=UTC),
            source={"type": "test-builder", "scenarioId": "scenario.all-public"},
            capabilities={
                "scenario": {
                    "mainMemberId": "scenario.main",
                    "lobbyMemberId": "scenario.lobby",
                }
            },
            dependencies=[],
        ),
        members=[
            ArtifactMember(
                id="scenario.main",
                path="content/scenario.json",
                role="scenario",
                media_type="application/json",
                schema="scenario",
                sha256="",
                size_bytes=0,
                summary="Full scenario document.",
                audiences=(MemberAudience("group"),),
            ),
            ArtifactMember(
                id="scenario.lobby",
                path="content/lobby.json",
                role="scenario-lobby",
                media_type="application/json",
                schema="scenario-lobby",
                sha256="",
                size_bytes=0,
                summary="Spoiler-safe lobby.",
                audiences=(MemberAudience("group"),),
            ),
        ],
        read_profiles={
            "prepare": ReadProfile(
                read=(
                    ReadPlanEntry(ref="scenario.main", inline="none"),
                    ReadPlanEntry(ref="scenario.lobby", inline="full"),
                )
            )
        },
        provenance={"producingStage": "build"},
        member_contents={
            "scenario.main": {"meta": {"scenarioId": "scenario.all-public"}},
            "scenario.lobby": {"scenarioId": "scenario.all-public"},
        },
    )
    return ArtifactPackageWriter(path).write(
        spec,
        file_name="all-public-delivery.artifact-package.zip",
    ).path


async def test_propose_artifact_delivery_creates_internal_snapshot_but_returns_public_proposal(
    engine,
    artifact_id,
    artifact_file,
    workspace,
):
    tools = ArtifactDeliveryTools(engine=engine, broker=RecordingBroker())

    result = tools.propose_artifact_delivery(
        {"artifactId": artifact_id, "filename": "table-drop.zip"},
        workspace,
    )

    assert result["ok"] is True
    proposal = result["proposal"]
    assert proposal == {
        "id": proposal["id"],
        "artifactId": "art_ready",
        "artifactKind": "artifact-package",
        "packageFormatVersion": "1.0",
        "packageKind": "artifact-package",
        "domainType": "prepared-session",
        "stageProducedBy": "prepare",
        "stageHandoffTo": "run",
        "primaryMemberId": "session.public",
        "groupId": "100",
        "filename": "table-drop.zip",
        "sha256": "a" * 64,
        "sizeBytes": artifact_file.stat().st_size,
        "manifestSummary": {
            "artifactFormatVersion": "1.0",
            "packageKind": "artifact-package",
            "domainType": "prepared-session",
            "schemaVersion": "0.1",
            "id": "prepared.obsidian",
            "title": "Obsidian Table",
            "stageProducedBy": "prepare",
            "stageHandoffTo": "run",
            "primaryMemberId": "session.public",
        },
        "status": "proposed",
        "confirmationEventIds": [],
        "confirmedByUserId": None,
        "uploadResult": None,
    }
    assert "path" not in proposal
    internal = workspace["artifactDeliveryProposals"][proposal["id"]]
    assert internal["id"] == proposal["id"]
    assert internal["artifactId"] == "art_ready"
    assert internal["artifactKind"] == "artifact-package"
    assert internal["domainType"] == "prepared-session"
    assert internal["groupId"] == "100"
    assert internal["filename"] == "table-drop.zip"
    assert internal["path"] == str(artifact_file)
    assert internal["sha256"] == "a" * 64
    assert internal["sizeBytes"] == artifact_file.stat().st_size
    assert internal["manifestSummary"] == proposal["manifestSummary"]
    assert internal["status"] == "proposed"
    assert internal["proposedFromEventId"] == "evt_propose"
    assert internal["confirmationEventIds"] == []
    assert internal["confirmedByUserId"] is None
    assert internal["uploadResult"] is None
    assert_no_local_path(result, artifact_file)


async def test_commit_before_confirmation_is_blocked_and_does_not_call_broker(
    engine,
    artifact_id,
    workspace,
):
    broker = RecordingBroker()
    tools = ArtifactDeliveryTools(engine=engine, broker=broker)
    proposal = tools.propose_artifact_delivery({"artifactId": artifact_id}, workspace)[
        "proposal"
    ]

    result = await tools.commit_artifact_group_upload({"proposalId": proposal["id"]}, workspace)

    assert result == {"ok": False, "reason": "delivery_not_confirmed"}
    assert broker.calls == []


@pytest.mark.parametrize("decision", ["accepted", "confirmed", "yes", "y", "确认", "同意", "可以"])
def test_record_artifact_delivery_confirmation_accepts_confirmation_words(
    engine,
    artifact_id,
    workspace,
    decision,
):
    tools = ArtifactDeliveryTools(engine=engine, broker=RecordingBroker())
    proposal = tools.propose_artifact_delivery({"artifactId": artifact_id}, workspace)[
        "proposal"
    ]
    event_id = f"evt_{decision}"
    set_runtime_event(workspace, event_id, "201")

    result = tools.record_artifact_delivery_confirmation(
        {
            "proposalId": proposal["id"],
            "decision": decision,
            "eventId": "model_forged_event",
            "userId": "model_forged_user",
        },
        workspace,
    )

    assert result["ok"] is True
    assert result["proposal"]["status"] == "confirmed"
    assert result["proposal"]["confirmedByUserId"] == "201"
    assert result["proposal"]["confirmationEventIds"] == [event_id]
    assert workspace["artifactDeliveryProposals"][proposal["id"]]["status"] == "confirmed"


def test_record_artifact_delivery_confirmation_declines_other_decisions(
    engine,
    artifact_id,
    workspace,
):
    tools = ArtifactDeliveryTools(engine=engine, broker=RecordingBroker())
    proposal = tools.propose_artifact_delivery({"artifactId": artifact_id}, workspace)[
        "proposal"
    ]
    set_runtime_event(workspace, "evt_decline", "201")

    result = tools.record_artifact_delivery_confirmation(
        {
            "proposalId": proposal["id"],
            "decision": "no",
            "eventId": "model_forged_event",
            "userId": "model_forged_user",
        },
        workspace,
    )

    assert result["ok"] is True
    assert result["proposal"]["status"] == "declined"
    assert result["proposal"]["confirmedByUserId"] is None
    assert result["proposal"]["confirmationEventIds"] == ["evt_decline"]


async def test_commit_after_confirmation_rechecks_snapshot_and_uploads_without_path_leak(
    engine,
    artifact_id,
    artifact_file,
    workspace,
):
    broker = RecordingBroker({"ok": True, "data": {"file": str(artifact_file), "retcode": 0}})
    tools = ArtifactDeliveryTools(engine=engine, broker=broker)
    proposal = tools.propose_artifact_delivery(
        {"artifactId": artifact_id, "filename": "party.zip"},
        workspace,
    )["proposal"]
    set_runtime_event(workspace, "evt_ok")
    tools.record_artifact_delivery_confirmation(
        {"proposalId": proposal["id"], "decision": "确认", "eventId": "evt_ok"},
        workspace,
    )

    result = await tools.commit_artifact_group_upload(
        {"proposalId": proposal["id"], "folder": "/黑门"},
        workspace,
    )

    assert result["ok"] is True
    assert result["proposal"]["status"] == "uploaded"
    assert result["proposal"]["uploadResult"] == {
        "ok": True,
        "action": "upload_group_file",
        "data": {"file": "[redacted-local-path]", "retcode": 0},
    }
    assert broker.calls == [
        (
            {
                "action": "upload_group_file",
                "params": {
                    "group_id": 100,
                    "file": str(artifact_file),
                    "name": "party.zip",
                    "folder": "/黑门",
                },
            },
            60,
        )
    ]
    assert workspace["artifactDeliveryProposals"][proposal["id"]]["status"] == "uploaded"
    assert_no_local_path(result, artifact_file)


async def test_group_commit_delivers_public_variant_for_private_bearing_package(
    engine,
    tmp_path,
    workspace,
):
    artifact_root = tmp_path / "artifacts"
    package = write_v2_prepared_session_package(
        tmp_path / "incoming",
        private_seats={"s1": {"secret": "hidden"}},
    )
    artifact_id = register_package_artifact(engine, artifact_root, package)
    broker = RecordingBroker({"ok": True, "data": {"file_id": "public-file"}})
    tools = ArtifactDeliveryTools(
        engine=engine,
        broker=broker,
        artifact_root=artifact_root,
    )
    proposal = tools.propose_artifact_delivery({"artifactId": artifact_id}, workspace)[
        "proposal"
    ]
    set_runtime_event(workspace, "evt_confirm", "201")
    tools.record_artifact_delivery_confirmation(
        {"proposalId": proposal["id"], "decision": "yes"},
        workspace,
    )

    result = await tools.commit_artifact_group_upload({"proposalId": proposal["id"]}, workspace)

    action = broker.calls[0][0]
    uploaded_path = Path(action["params"]["file"])
    assert result["ok"] is True
    assert result["proposal"]["status"] == "uploaded"
    assert result["proposal"]["deliveredVariant"] == "public"
    assert result["proposal"]["artifactId"] == artifact_id
    assert uploaded_path.name.endswith(".public.artifact-package.zip")
    assert uploaded_path.exists()
    assert action["params"]["name"].endswith(".public.artifact-package.zip")
    assert "hidden" not in uploaded_path.read_bytes().decode("latin1", errors="ignore")
    assert_no_local_path(result, uploaded_path)

    with session_scope(engine) as session:
        original = session.get(ArtifactRecord, artifact_id)
        variants = [
            record
            for record in session.query(ArtifactRecord).all()
            if record.source.get("variantOf") == artifact_id
        ]
        assert original is not None
        assert len(variants) == 1
        assert artifact_abs_path(variants[0], artifact_root) == uploaded_path


async def test_group_commit_delivers_original_for_all_public_package(
    engine,
    tmp_path,
    workspace,
):
    artifact_root = tmp_path / "artifacts"
    package = write_all_public_package(tmp_path / "incoming")
    artifact_id = register_package_artifact(engine, artifact_root, package)
    broker = RecordingBroker({"ok": True, "data": {"file_id": "original-file"}})
    tools = ArtifactDeliveryTools(
        engine=engine,
        broker=broker,
        artifact_root=artifact_root,
    )
    proposal = tools.propose_artifact_delivery({"artifactId": artifact_id}, workspace)[
        "proposal"
    ]
    set_runtime_event(workspace, "evt_confirm", "201")
    tools.record_artifact_delivery_confirmation(
        {"proposalId": proposal["id"], "decision": "yes"},
        workspace,
    )

    result = await tools.commit_artifact_group_upload({"proposalId": proposal["id"]}, workspace)

    action = broker.calls[0][0]
    with session_scope(engine) as session:
        original = session.get(ArtifactRecord, artifact_id)
        assert original is not None
        original_path = artifact_abs_path(original, artifact_root)
        variant_count = sum(
            1
            for record in session.query(ArtifactRecord).all()
            if record.source.get("variantOf") == artifact_id
        )
    assert result["ok"] is True
    assert "deliveredVariant" not in result["proposal"]
    assert Path(action["params"]["file"]) == original_path
    assert action["params"]["name"] == original_path.name
    assert variant_count == 0


async def test_private_upload_uses_full_package_for_confirming_or_proposing_user(
    engine,
    artifact_id,
    artifact_file,
    workspace,
):
    broker = RecordingBroker({"ok": True, "data": {"file_id": "private-file"}})
    tools = ArtifactDeliveryTools(engine=engine, broker=broker)
    proposal = tools.propose_artifact_delivery({"artifactId": artifact_id}, workspace)[
        "proposal"
    ]
    set_runtime_event(workspace, "evt_confirm", "201")
    tools.record_artifact_delivery_confirmation(
        {"proposalId": proposal["id"], "decision": "yes"},
        workspace,
    )

    result = await tools.commit_artifact_private_upload(
        {"proposalId": proposal["id"], "userId": "201"},
        workspace,
    )

    assert result["ok"] is True
    assert result["proposal"]["status"] == "uploaded_private"
    assert broker.calls == [
        (
            {
                "action": "upload_private_file",
                "params": {
                    "user_id": 201,
                    "file": str(artifact_file),
                    "name": "obsidian.artifact-package.zip",
                },
            },
            60,
        )
    ]
    assert result["proposal"]["uploadResult"] == {
        "ok": True,
        "action": "upload_private_file",
        "data": {"file_id": "private-file"},
    }
    assert_no_local_path(result, artifact_file)


async def test_private_upload_can_follow_group_upload_on_same_confirmed_proposal(
    engine,
    artifact_id,
    artifact_file,
    workspace,
):
    broker = RecordingBroker({"ok": True, "data": {"file_id": "group-file"}})
    tools = ArtifactDeliveryTools(engine=engine, broker=broker)
    proposal = tools.propose_artifact_delivery({"artifactId": artifact_id}, workspace)[
        "proposal"
    ]
    set_runtime_event(workspace, "evt_confirm", "201")
    tools.record_artifact_delivery_confirmation(
        {"proposalId": proposal["id"], "decision": "yes"},
        workspace,
    )
    group_result = await tools.commit_artifact_group_upload(
        {"proposalId": proposal["id"]},
        workspace,
    )
    broker.response = {"ok": True, "data": {"file_id": "private-file"}}

    private_result = await tools.commit_artifact_private_upload(
        {"proposalId": proposal["id"], "userId": "201"},
        workspace,
    )

    assert group_result["proposal"]["status"] == "uploaded"
    assert private_result["ok"] is True
    assert private_result["proposal"]["status"] == "uploaded_private"
    assert [call[0]["action"] for call in broker.calls] == [
        "upload_group_file",
        "upload_private_file",
    ]
    assert broker.calls[1][0]["params"]["file"] == str(artifact_file)


async def test_private_upload_rejects_user_who_did_not_propose_or_confirm(
    engine,
    artifact_id,
    workspace,
):
    broker = RecordingBroker()
    tools = ArtifactDeliveryTools(engine=engine, broker=broker)
    proposal = tools.propose_artifact_delivery({"artifactId": artifact_id}, workspace)[
        "proposal"
    ]
    set_runtime_event(workspace, "evt_confirm", "201")
    tools.record_artifact_delivery_confirmation(
        {"proposalId": proposal["id"], "decision": "yes"},
        workspace,
    )

    result = await tools.commit_artifact_private_upload(
        {"proposalId": proposal["id"], "userId": "999"},
        workspace,
    )

    assert result == {
        "ok": False,
        "reason": "private_upload_user_not_authorized",
        "proposalId": proposal["id"],
    }
    assert broker.calls == []


async def test_private_upload_reports_unsupported_action_without_blocking(
    engine,
    artifact_id,
    workspace,
):
    broker = RecordingBroker({"ok": False, "reason": "unsupported_action"})
    tools = ArtifactDeliveryTools(engine=engine, broker=broker)
    proposal = tools.propose_artifact_delivery({"artifactId": artifact_id}, workspace)[
        "proposal"
    ]
    set_runtime_event(workspace, "evt_confirm", "201")
    tools.record_artifact_delivery_confirmation(
        {"proposalId": proposal["id"], "decision": "yes"},
        workspace,
    )

    result = await tools.commit_artifact_private_upload(
        {"proposalId": proposal["id"], "userId": "201"},
        workspace,
    )

    assert result["ok"] is False
    assert result["reason"] == "private_upload_unsupported"
    assert result["hint"]
    assert result["proposal"]["status"] == "upload_failed"
    assert broker.calls[0][0]["action"] == "upload_private_file"


async def test_upload_failed_allows_direct_recommit_without_reconfirmation(
    engine,
    artifact_id,
    workspace,
):
    broker = RecordingBroker({"ok": False, "reason": "napcat_error"})
    tools = ArtifactDeliveryTools(engine=engine, broker=broker)
    proposal = tools.propose_artifact_delivery({"artifactId": artifact_id}, workspace)[
        "proposal"
    ]
    set_runtime_event(workspace, "evt_confirm", "201")
    tools.record_artifact_delivery_confirmation(
        {"proposalId": proposal["id"], "decision": "yes"},
        workspace,
    )
    first = await tools.commit_artifact_group_upload({"proposalId": proposal["id"]}, workspace)
    broker.response = {"ok": True, "data": {"file_id": "retry-ok"}}

    second = await tools.commit_artifact_group_upload({"proposalId": proposal["id"]}, workspace)

    assert first["proposal"]["status"] == "upload_failed"
    assert second["ok"] is True
    assert second["proposal"]["status"] == "uploaded"
    assert len(broker.calls) == 2
    assert workspace["artifactDeliveryProposals"][proposal["id"]]["attempts"] == 2


async def test_commit_rejects_current_group_mismatch_after_confirmation(
    engine,
    artifact_id,
    workspace,
):
    broker = RecordingBroker()
    tools = ArtifactDeliveryTools(engine=engine, broker=broker)
    proposal = tools.propose_artifact_delivery({"artifactId": artifact_id}, workspace)[
        "proposal"
    ]
    set_runtime_event(workspace, "evt_confirm")
    tools.record_artifact_delivery_confirmation(
        {"proposalId": proposal["id"], "decision": "yes"},
        workspace,
    )
    workspace["_runtimeContext"]["groupId"] = "101"

    result = await tools.commit_artifact_group_upload({"proposalId": proposal["id"]}, workspace)

    assert result == {
        "ok": False,
        "reason": "delivery_group_mismatch",
        "proposalGroupId": "100",
        "currentGroupId": "101",
    }
    assert broker.calls == []


async def test_verbose_upload_failure_redacts_embedded_local_paths_from_public_results(
    engine,
    artifact_id,
    artifact_file,
    workspace,
):
    broker = RecordingBroker(
        {
            "ok": False,
            "reason": f"upload failed for {artifact_file}",
            "error": f"napcat rejected upload from {artifact_file}",
            "data": {
                "message": f"could not read {artifact_file}",
                "nested": [
                    f"retry source {artifact_file}",
                    {"detail": f"source path was {artifact_file}"},
                ],
            },
        },
    )
    tools = ArtifactDeliveryTools(engine=engine, broker=broker)
    proposal = tools.propose_artifact_delivery({"artifactId": artifact_id}, workspace)[
        "proposal"
    ]
    set_runtime_event(workspace, "evt_confirm")
    tools.record_artifact_delivery_confirmation(
        {"proposalId": proposal["id"], "decision": "yes"},
        workspace,
    )

    result = await tools.commit_artifact_group_upload({"proposalId": proposal["id"]}, workspace)
    status = tools.read_artifact_delivery_status({"proposalId": proposal["id"]}, workspace)

    expected_upload = {
        "ok": False,
        "action": "upload_group_file",
        "data": {
            "message": "could not read [redacted-local-path]",
            "nested": [
                "retry source [redacted-local-path]",
                {"detail": "source path was [redacted-local-path]"},
            ],
        },
        "reason": "upload failed for [redacted-local-path]",
        "error": "napcat rejected upload from [redacted-local-path]",
    }
    assert result["proposal"]["status"] == "upload_failed"
    assert result["proposal"]["uploadResult"] == expected_upload
    assert status["proposal"]["uploadResult"] == expected_upload
    assert_no_local_path(result, artifact_file)
    assert_no_local_path(status, artifact_file)


async def test_commit_marks_stale_when_artifact_snapshot_changed(
    engine,
    artifact_id,
    workspace,
):
    broker = RecordingBroker()
    tools = ArtifactDeliveryTools(engine=engine, broker=broker)
    proposal = tools.propose_artifact_delivery({"artifactId": artifact_id}, workspace)[
        "proposal"
    ]
    set_runtime_event(workspace, "evt_confirm")
    tools.record_artifact_delivery_confirmation(
        {"proposalId": proposal["id"], "decision": "yes"},
        workspace,
    )
    with session_scope(engine) as session:
        stored = session.get(ArtifactRecord, artifact_id)
        stored.sha256 = "b" * 64

    result = await tools.commit_artifact_group_upload({"proposalId": proposal["id"]}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "artifact_snapshot_changed"
    assert result["proposal"]["status"] == "stale"
    assert broker.calls == []


async def test_same_inbound_event_cannot_propose_confirm_and_upload(
    engine,
    artifact_id,
    workspace,
):
    broker = RecordingBroker()
    tools = ArtifactDeliveryTools(engine=engine, broker=broker)
    proposal = tools.propose_artifact_delivery({"artifactId": artifact_id}, workspace)[
        "proposal"
    ]

    confirmation = tools.record_artifact_delivery_confirmation(
        {
            "proposalId": proposal["id"],
            "decision": "yes",
            "eventId": "model_forged_later_event",
            "userId": "999",
        },
        workspace,
    )
    upload = await tools.commit_artifact_group_upload(
        {"proposalId": proposal["id"]},
        workspace,
    )

    assert confirmation == {
        "ok": False,
        "reason": "confirmation_requires_later_event",
        "proposalId": proposal["id"],
        "eventId": "evt_propose",
    }
    assert upload == {"ok": False, "reason": "delivery_not_confirmed"}
    assert broker.calls == []


async def test_confirmation_requires_service_observed_runtime_event(
    engine,
    artifact_id,
    workspace,
):
    broker = RecordingBroker()
    tools = ArtifactDeliveryTools(engine=engine, broker=broker)
    proposal = tools.propose_artifact_delivery({"artifactId": artifact_id}, workspace)[
        "proposal"
    ]
    workspace["_runtimeContext"].pop("messageId")

    confirmation = tools.record_artifact_delivery_confirmation(
        {
            "proposalId": proposal["id"],
            "decision": "yes",
            "eventId": "model_forged_event",
            "userId": "999",
        },
        workspace,
    )
    upload = await tools.commit_artifact_group_upload(
        {"proposalId": proposal["id"]},
        workspace,
    )

    assert confirmation == {
        "ok": False,
        "reason": "missing_confirmation_event",
        "proposalId": proposal["id"],
    }
    assert upload == {"ok": False, "reason": "delivery_not_confirmed"}
    assert broker.calls == []


async def test_declined_delivery_proposal_cannot_be_reconfirmed_and_uploaded(
    engine,
    artifact_id,
    workspace,
):
    broker = RecordingBroker()
    tools = ArtifactDeliveryTools(engine=engine, broker=broker)
    proposal = tools.propose_artifact_delivery({"artifactId": artifact_id}, workspace)[
        "proposal"
    ]
    set_runtime_event(workspace, "evt_decline", "201")
    declined = tools.record_artifact_delivery_confirmation(
        {"proposalId": proposal["id"], "decision": "no"},
        workspace,
    )
    set_runtime_event(workspace, "evt_later_yes", "201")

    reconfirmed = tools.record_artifact_delivery_confirmation(
        {"proposalId": proposal["id"], "decision": "yes"},
        workspace,
    )
    upload = await tools.commit_artifact_group_upload(
        {"proposalId": proposal["id"]},
        workspace,
    )

    assert declined["proposal"]["status"] == "declined"
    assert reconfirmed == {
        "ok": False,
        "reason": "delivery_declined",
        "proposalId": proposal["id"],
    }
    assert upload == {"ok": False, "reason": "delivery_declined"}
    assert broker.calls == []


def test_missing_group_context_and_missing_artifact_return_structured_errors(
    engine,
    artifact_id,
):
    tools = ArtifactDeliveryTools(engine=engine, broker=RecordingBroker())

    missing_group = tools.propose_artifact_delivery({"artifactId": artifact_id}, {})
    missing_artifact = tools.propose_artifact_delivery(
        {"artifactId": "art_missing"},
        {"_runtimeContext": {"groupId": "100"}},
    )

    assert missing_group == {"ok": False, "reason": "missing_group_context"}
    assert missing_artifact == {
        "ok": False,
        "reason": "artifact_not_found",
        "artifactId": "art_missing",
    }


def test_propose_artifact_delivery_hides_v1_package_without_visibility_source(
    engine,
    artifact_file,
    workspace,
):
    record = ArtifactRecord(
        id="art_v1_missing_source",
        kind="artifact-package",
        project_id=None,
        path=str(artifact_file),
        sha256="b" * 64,
        size_bytes=artifact_file.stat().st_size,
        validation_status="valid",
        validation_report=None,
        package_format_version="1.0",
        package_kind="artifact-package",
        domain_type="prepared-session",
        stage_produced_by="prepare",
        stage_handoff_to="run",
        primary_member_id="session.public",
        manifest={
            "artifactFormatVersion": "1.0",
            "packageKind": "artifact-package",
            "domainType": "prepared-session",
            "stage": {"producedBy": "prepare", "handoffTo": "run"},
            "primaryMemberId": "session.public",
        },
        source={},
    )
    with session_scope(engine) as session:
        session.add(record)
    tools = ArtifactDeliveryTools(engine=engine, broker=RecordingBroker())

    result = tools.propose_artifact_delivery(
        {"artifactId": "art_v1_missing_source"},
        workspace,
    )

    assert result == {
        "ok": False,
        "reason": "artifact_not_found",
        "artifactId": "art_v1_missing_source",
    }
    assert "artifactDeliveryProposals" not in workspace


async def test_missing_proposal_returns_structured_errors(engine, workspace):
    tools = ArtifactDeliveryTools(engine=engine, broker=RecordingBroker())

    status = tools.read_artifact_delivery_status({"proposalId": "del_missing"}, workspace)
    confirmation = tools.record_artifact_delivery_confirmation(
        {"proposalId": "del_missing", "decision": "yes"},
        workspace,
    )
    commit = await tools.commit_artifact_group_upload(
        {"proposalId": "del_missing"},
        workspace,
    )

    assert status == {
        "ok": False,
        "reason": "delivery_proposal_not_found",
        "proposalId": "del_missing",
    }
    assert confirmation == {
        "ok": False,
        "reason": "delivery_proposal_not_found",
        "proposalId": "del_missing",
    }
    assert commit == {
        "ok": False,
        "reason": "delivery_proposal_not_found",
        "proposalId": "del_missing",
    }


def test_read_artifact_delivery_status_returns_public_proposal_without_path(
    engine,
    artifact_id,
    artifact_file,
    workspace,
):
    tools = ArtifactDeliveryTools(engine=engine, broker=RecordingBroker())
    proposal = tools.propose_artifact_delivery({"artifactId": artifact_id}, workspace)[
        "proposal"
    ]

    result = tools.read_artifact_delivery_status({"proposalId": proposal["id"]}, workspace)

    assert result["ok"] is True
    assert result["proposal"]["id"] == proposal["id"]
    assert "path" not in result["proposal"]
    assert_no_local_path(result, artifact_file)


def test_tool_handlers_exposes_artifact_delivery_tools(engine):
    tools = ArtifactDeliveryTools(engine=engine, broker=RecordingBroker())

    assert set(tools.tool_handlers()) == {
        "propose_artifact_delivery",
        "record_artifact_delivery_confirmation",
        "commit_artifact_group_upload",
        "commit_artifact_private_upload",
        "read_artifact_delivery_status",
    }
