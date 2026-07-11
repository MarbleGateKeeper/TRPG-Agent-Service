from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

import pytest

from tests.support.packages import write_v2_rule_package
from trpg_service.build_workbench.documents import (
    AuthorDocumentContext,
    WorkbenchDocumentService,
)
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import ArtifactRecord, StageSessionRecord
from trpg_service.storage.repositories import add_artifact


def _engine(tmp_path: Path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'documents.db'}")
    create_tables(engine)
    return engine


def _draft(draft_type: str, content: dict, *, version: int = 1) -> dict:
    return {
        "id": f"draft-{draft_type}-{version}",
        "draftType": draft_type,
        "version": version,
        "title": content.get("meta", {}).get("title", draft_type),
        "content": content,
    }


def _active_workspace() -> dict:
    return {
        "draftVersions": [
            _draft(
                "scenario",
                {
                    "meta": {"title": "Cobalt Observatory"},
                    "premise": "The gate opens.",
                    "arc": {
                        "authorText": "暴雪封住观测站。",
                        "entryCondition": "钟声响起",
                        "failureForward": "失败推进：警报时钟前进",
                    },
                },
            ),
            _draft(
                "rule-package",
                {
                    "rulesDoc": "# Risk Die",
                    "content": [
                        {
                            "id": f"entry-{index}",
                            "title": f"Risk entry {index}",
                            "body": f"entry-{index}-body",
                        }
                        for index in range(1000)
                    ],
                },
            ),
        ],
        "buildWorkbench": {
            "session": {
                "ownerUserId": "owner-1",
                "groupId": "group-1",
                "status": "active",
            }
        },
    }


def _context(stage_session_id: str = "stage-1", owner: str = "owner-1"):
    return AuthorDocumentContext(
        stage_session_id=stage_session_id,
        owner_user_id=owner,
        group_id="group-1",
    )


def _persist_sealed_rule_package(engine, artifact_root: Path) -> tuple[dict, str]:
    package_path = write_v2_rule_package(
        artifact_root,
        package_id="risk-rules",
        engine_source="def resolve(request):\n    return {'risk': request}\n",
    )
    stage_session_id = "stage-sealed"
    workspace = {
        "buildWorkbench": {
            "session": {
                "ownerUserId": "owner-1",
                "groupId": "group-1",
                "status": "sealed",
                "sealedArtifactIds": [],
                "artifactRetentionExpiresAt": "2099-01-01T00:00:00+00:00",
            }
        }
    }
    with session_scope(engine) as session:
        session.add(
            StageSessionRecord(
                id=stage_session_id,
                stage="build-world",
                scope="group",
                group_id="group-1",
                user_id="owner-1",
                status="sealed",
                workspace=workspace,
            )
        )
        artifact = add_artifact(
            session,
            ArtifactRecord(
                kind="artifact-package",
                project_id=None,
                path=str(package_path.relative_to(artifact_root).as_posix()),
                sha256="a" * 64,
                size_bytes=package_path.stat().st_size,
                validation_status="valid",
                validation_report=None,
                package_format_version="2.0",
                package_kind="artifact-package",
                domain_type="rule-package",
                stage_produced_by="build",
                stage_handoff_to="none",
                primary_member_id="rule.entry",
                manifest={},
                source={
                    "type": "build-world-stage",
                    "stageSessionId": stage_session_id,
                    "ownerUserId": "owner-1",
                    "groupId": "group-1",
                },
            ),
        )
        artifact_id = artifact.id
        workspace["buildWorkbench"]["session"]["sealedArtifactIds"] = [artifact_id]
        record = session.get(StageSessionRecord, stage_session_id)
        record.workspace = deepcopy(workspace)
        session.flush()
    return workspace, artifact_id


def test_catalog_has_no_large_payload_and_node_has_etag(tmp_path):
    engine = _engine(tmp_path)
    service = WorkbenchDocumentService(engine, tmp_path / "artifacts")
    workspace = _active_workspace()

    catalog = service.catalog(workspace, _context())

    encoded = json.dumps(catalog, ensure_ascii=False)
    assert "entry-999-body" not in encoded
    product = next(
        item for item in catalog["products"] if item["productType"] == "rule-package"
    )
    assert product["draftRef"] == {"id": "draft-rule-package-1", "version": 1}
    node = service.read_node(
        workspace,
        _context(),
        "rule-package",
        product["outline"][0]["id"],
    )
    assert node["etag"] == node["anchor"]["revision"]["contentHash"]
    assert node["anchor"]["sourceKey"] == "rule-package:active-draft"


def test_search_is_cursor_bounded_and_active_item_reads_complete_detail(tmp_path):
    service = WorkbenchDocumentService(_engine(tmp_path), tmp_path / "artifacts", page_size=25)
    workspace = _active_workspace()

    first = service.search(
        workspace,
        _context(),
        "rule-package",
        "risk entry",
    )

    assert len(first["results"]) == 25
    assert first["nextCursor"] is not None
    node = service.read_node(
        workspace,
        _context(),
        "rule-package",
        first["results"][12]["nodeId"],
    )
    assert node["payload"]["body"] == "entry-12-body"


def test_sealed_members_are_hash_verified_read_only_and_hidden_ids_never_appear(tmp_path):
    artifact_root = tmp_path / "artifacts"
    engine = _engine(tmp_path)
    workspace, artifact_id = _persist_sealed_rule_package(engine, artifact_root)
    service = WorkbenchDocumentService(engine, artifact_root)
    context = _context("stage-sealed")

    catalog = service.catalog(workspace, context)
    encoded = json.dumps(catalog, ensure_ascii=False)

    assert artifact_id in encoded
    assert "audit.rule-package-verification" not in encoded
    assert "validation.rule-package" not in encoded
    product = next(item for item in catalog["products"] if item.get("sealedArtifactId"))
    assert product["readOnly"] is True
    code_outline = next(node for node in product["outline"] if node["renderer"] == "code")

    node = service.read_node(
        workspace,
        context,
        "rule-package",
        code_outline["id"],
    )

    assert "def resolve" in node["payload"]
    assert node["capabilities"] == {
        "discuss": True,
        "requestChange": False,
        "directPatch": False,
        "readOnlyReason": "sealed-artifact",
    }
    assert node["anchor"]["memberId"] == "rule.entry"
    assert "path" not in json.dumps(node, ensure_ascii=False).casefold()


def test_sealed_catalog_rejects_owner_mismatch_without_leaking_artifact(tmp_path):
    artifact_root = tmp_path / "artifacts"
    engine = _engine(tmp_path)
    workspace, _artifact_id = _persist_sealed_rule_package(engine, artifact_root)
    service = WorkbenchDocumentService(engine, artifact_root)

    with pytest.raises(ValueError, match="owner_user_id_mismatch"):
        service.catalog(workspace, _context("stage-sealed", owner="other-owner"))


def test_resolve_anchor_uses_current_active_draft_source(tmp_path):
    service = WorkbenchDocumentService(_engine(tmp_path), tmp_path / "artifacts")
    workspace = _active_workspace()
    product = next(
        item
        for item in service.catalog(workspace, _context())["products"]
        if item["productType"] == "scenario"
    )
    premise_outline = next(
        item for item in product["outline"] if item.get("jsonPointer") == "/premise"
    )
    node = service.read_node(
        workspace,
        _context(),
        "scenario",
        premise_outline["id"],
    )

    resolved = service.resolve_anchor(workspace, _context(), node["anchor"])

    assert resolved["ok"] is True
    assert resolved["value"] == "The gate opens."


def test_optional_review_markdown_reuses_author_reading_projection_without_mutation(
    tmp_path,
):
    service = WorkbenchDocumentService(_engine(tmp_path), tmp_path / "artifacts")
    workspace = _active_workspace()
    before = deepcopy(workspace)

    markdown = service.render_author_review_markdown(
        workspace,
        _context(),
        "scenario",
    )

    assert "暴雪封住观测站" in markdown
    assert "失败推进" in markdown
    assert "钟声响起" in markdown
    assert workspace == before
