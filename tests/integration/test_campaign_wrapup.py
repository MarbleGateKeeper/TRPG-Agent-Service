import hashlib
import json
from pathlib import Path

from tests.support.packages import write_v2_prepared_session_package
from tests.support.providers import SequentialProvider
from trpg_service.artifact_packages import ArtifactPackageReader
from trpg_service.stage_sessions.material_tools import StageMaterialTools
from trpg_service.stage_sessions.run_tools import RunStageTools
from trpg_service.stage_sessions.service import InMemoryStageSessionService
from trpg_service.stage_sessions.tool_registry import ToolRegistry
from trpg_service.stage_sessions.types import StageInbound
from trpg_service.stage_sessions.workspace_tools import StageWorkspaceTools
from trpg_service.storage.artifact_repository import add_artifact
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import (
    get_or_create_stage_session,
    get_run,
    get_table,
    update_stage_session_workspace,
)


async def test_campaign_wrapup_end_to_end_from_run_to_build(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'campaign-wrapup.db'}")
    create_tables(engine)
    artifact_root = tmp_path / "artifacts"
    prepared_path = write_v2_prepared_session_package(tmp_path / "prepared")
    prepared_id = _register_prepared_artifact(engine, prepared_path)
    run_workspace = {
        "_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"},
        "runWorkspace": {
            "sourcePreparedBundle": {
                "artifactId": prepared_id,
                "path": str(prepared_path),
            }
        },
    }
    run_tools = RunStageTools(engine, artifact_root=artifact_root)
    start = run_tools.start_run_from_prepared_bundle({}, run_workspace)
    assert start["ok"] is True
    _persist_run_workspace(engine, run_workspace)
    provider = SequentialProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "wrap_1",
                            "tool": "seal_campaign_wrapup",
                            "camp": _minimal_camp(),
                            "confirmNote": "桌面确认收官。",
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            "战役收官已封存。",
        ]
    )
    registry = ToolRegistry.collect(
        [
            StageWorkspaceTools(engine=engine, artifact_root=artifact_root),
            StageMaterialTools(engine=engine, artifact_root=artifact_root),
            run_tools,
        ]
    )
    service = InMemoryStageSessionService(
        provider=provider,
        engine=engine,
        tool_handlers=registry.handlers(),
        tool_specs=registry.specs(),
        tool_input_schemas=registry.input_schemas(),
        tool_stage_allowlists=registry.stage_allowlists(),
    )

    result = await service.handle_inbound(
        StageInbound(
            stage="run-world",
            scope="group",
            text="本局收官。",
            group_id="100",
            user_id="200",
            message_id="m_wrap",
            raw={},
        )
    )

    assert result.public_replies == ["战役收官已封存。"]
    camp_artifact = _only_campaign_artifact(engine, produced_by="run")
    with session_scope(engine) as session:
        run = get_run(session, start["runId"])
        table = get_table(session, start["tableId"])
        assert run.status == "concluded"
        assert table.status == "concluded"
    assert camp_artifact.source["type"] == "run-world-stage"
    assert camp_artifact.source["groupId"] == "100"
    assert camp_artifact.source["runArchiveRef"] == start["currentRunArtifactId"]

    build_workspace = {
        "_runtimeContext": {
            "stage": "build-world",
            "scope": "group",
            "groupId": "100",
            "userId": "200",
        }
    }
    material_tools = StageMaterialTools(engine=engine, artifact_root=artifact_root)
    candidates = material_tools.list_artifact_candidates(
        {"contract": "camp", "limit": 5},
        build_workspace,
    )
    assert candidates["ok"] is True
    assert camp_artifact.id in {
        candidate["artifactId"] for candidate in candidates["candidates"]
    }

    first_page = material_tools.read_material(
        {
            "id": "read_camp_page_1",
            "materialRef": {
                "kind": "artifact",
                "artifactId": camp_artifact.id,
                "memberId": "campaign.main",
                "offset": 0,
                "limit": 120,
            },
        },
        build_workspace,
    )
    assert first_page["status"] == "readable"
    assert first_page["member"]["id"] == "campaign.main"
    assert first_page["member"]["offset"] == 0
    assert first_page["member"]["totalChars"] > 120
    assert first_page["member"]["truncated"] is True
    assert "camp_snow" in first_page["member"]["text"]

    promotion = StageWorkspaceTools(
        engine=engine,
        artifact_root=artifact_root,
    ).record_camp_promotion(
        {
            "campArtifactId": camp_artifact.id,
            "entries": [
                {
                    "promoted": "ext_blade",
                    "intoPackage": "pkg.rules",
                    "versionBump": "0.2",
                    "packageKind": "rule-engine",
                }
            ],
        },
        build_workspace,
    )
    assert promotion["ok"] is True
    promoted_artifact = _artifact(engine, promotion["artifactId"])
    assert promoted_artifact.source["type"] == "build-world-stage"
    assert promoted_artifact.source["sourceArtifactId"] == camp_artifact.id
    promoted_camp = ArtifactPackageReader(
        _artifact_path(promoted_artifact, artifact_root)
    ).read_member("campaign.main", _package_audience()).json
    assert promoted_camp["promotionLog"][-1]["promoted"] == "ext_blade"


def _register_prepared_artifact(engine, prepared_path: Path) -> str:
    manifest = ArtifactPackageReader(prepared_path).manifest().to_json_dict()
    payload = prepared_path.read_bytes()
    with session_scope(engine) as session:
        artifact = add_artifact(
            session,
            ArtifactRecord(
                id="art_prepared_campaign_wrap",
                kind="artifact-package",
                project_id=None,
                path=str(prepared_path),
                sha256=hashlib.sha256(payload).hexdigest(),
                size_bytes=len(payload),
                validation_status="valid",
                validation_report={"status": "valid", "checks": []},
                package_format_version=manifest["artifactFormatVersion"],
                package_kind=manifest["packageKind"],
                domain_type=manifest["domainType"],
                stage_produced_by=manifest["stage"]["producedBy"],
                stage_handoff_to=manifest["stage"]["handoffTo"],
                primary_member_id=manifest["primaryMemberId"],
                manifest=manifest,
                group_id="100",
                source={"type": "prepare-world-stage", "groupId": "100"},
            ),
        )
        return artifact.id


def _persist_run_workspace(engine, workspace: dict) -> None:
    with session_scope(engine) as session:
        stage_session = get_or_create_stage_session(
            session,
            stage="run-world",
            scope="group",
            group_id="100",
            user_id=None,
        )
        update_stage_session_workspace(session, stage_session, workspace)


def _only_campaign_artifact(engine, *, produced_by: str) -> ArtifactRecord:
    with session_scope(engine) as session:
        records = [
            artifact
            for artifact in session.query(ArtifactRecord).all()
            if artifact.domain_type == "campaign"
            and artifact.stage_produced_by == produced_by
        ]
        assert len(records) == 1
        session.expunge(records[0])
        return records[0]


def _artifact(engine, artifact_id: str) -> ArtifactRecord:
    with session_scope(engine) as session:
        artifact = session.get(ArtifactRecord, artifact_id)
        assert artifact is not None
        session.expunge(artifact)
        return artifact


def _artifact_path(artifact: ArtifactRecord, artifact_root: Path) -> Path:
    path = Path(artifact.path)
    return path if path.is_absolute() else artifact_root / path


def _package_audience():
    from trpg_service.artifact_packages import AudienceContext

    return AudienceContext(group_id="100", user_id="200", roles=frozenset({"group"}))


def _minimal_camp() -> dict:
    return {
        "meta": {
            "campaignId": "camp_snow",
            "schemaVersion": "0.1",
            "backgroundStack": [],
        },
        "worldState": {
            "basePins": [],
            "overlay": {
                "winterCourt": "The gate remains open for the next scenario.",
                "longTail": "carry forward " * 80,
            },
        },
        "party": [{"id": "pc_1", "name": "灰羽", "stats": {}}],
        "scenarioLog": [
            {
                "scenarioId": "dragon-gate",
                "status": "played",
                "outcome": "gate-opened",
                "recap": "首局收官。",
            }
        ],
        "standingConfig": {"safety": {"stopSignal": "暂停"}},
    }
