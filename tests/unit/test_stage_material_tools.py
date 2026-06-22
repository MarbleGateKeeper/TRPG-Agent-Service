from pathlib import Path

from trpg_service.stage_sessions.material_tools import StageMaterialTools
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import add_artifact


def add_text_artifact(engine, path: Path) -> str:
    with session_scope(engine) as session:
        artifact = add_artifact(
            session,
            ArtifactRecord(
                id="art_text",
                kind="other",
                project_id=None,
                path=str(path),
                sha256="2" * 64,
                size_bytes=path.stat().st_size,
                schema_name=None,
                validation_status="skipped",
                validation_report=None,
                bundle_status="not-bundle",
                bundle_manifest=None,
                source={"type": "test"},
            ),
        )
        return artifact.id


def add_bundle_artifact(engine) -> str:
    with session_scope(engine) as session:
        artifact = add_artifact(
            session,
            ArtifactRecord(
                id="art_bundle",
                kind="prepared-bundle",
                project_id=None,
                path="memory://prepared",
                sha256="3" * 64,
                size_bytes=10,
                schema_name=None,
                validation_status="skipped",
                validation_report=None,
                bundle_status="valid",
                bundle_manifest={
                    "bundleType": "prepared",
                    "producedBy": "prepare",
                    "handoffTo": "run",
                    "primary": {"role": "session", "file": "session.json"},
                },
                source={"type": "test"},
            ),
        )
        return artifact.id


def test_inspect_artifact_returns_metadata_without_reading_body(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'materials.db'}")
    create_tables(engine)
    artifact_id = add_bundle_artifact(engine)
    tools = StageMaterialTools(engine=engine)

    result = tools.inspect_artifact({"artifactId": artifact_id}, {})

    assert result == {
        "ok": True,
        "artifact": {
            "artifactId": "art_bundle",
            "kind": "prepared-bundle",
            "path": "memory://prepared",
            "sizeBytes": 10,
            "validationStatus": "skipped",
            "bundleStatus": "valid",
            "bundleManifest": {
                "bundleType": "prepared",
                "producedBy": "prepare",
                "handoffTo": "run",
                "primary": {"role": "session", "file": "session.json"},
            },
        },
    }


def test_register_material_ref_adds_material_index_entry():
    tools = StageMaterialTools(engine=None)
    workspace = {}

    result = tools.register_material_ref(
        {
            "material": {
                "kind": "url",
                "url": "https://example.test/dragons",
                "title": "Dragon article",
            }
        },
        workspace,
    )

    assert result["ok"] is True
    assert workspace["materialIndex"] == [
        {
            "id": result["material"]["id"],
            "kind": "url",
            "url": "https://example.test/dragons",
            "title": "Dragon article",
        }
    ]


def test_read_material_reads_text_artifact_slice(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'read-materials.db'}")
    create_tables(engine)
    text_path = tmp_path / "notes.md"
    text_path.write_text("dragon lineage notes\nsecond line", encoding="utf-8")
    artifact_id = add_text_artifact(engine, text_path)
    tools = StageMaterialTools(engine=engine)

    result = tools.read_material(
        {
            "id": "read_1",
            "materialRef": {
                "kind": "artifact",
                "artifactId": artifact_id,
                "offset": 0,
                "limit": 20,
            },
        },
        {},
    )

    assert result == {
        "requestId": "read_1",
        "status": "readable",
        "artifactId": "art_text",
        "kind": "other",
        "fileName": "notes.md",
        "offset": 0,
        "limit": 20,
        "truncated": True,
        "text": "dragon lineage notes",
    }
