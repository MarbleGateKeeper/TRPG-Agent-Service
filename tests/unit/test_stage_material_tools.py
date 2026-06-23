from pathlib import Path

from trpg_service.stage_sessions.material_tools import StageMaterialTools
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import add_artifact


def add_text_artifact(engine, path: Path, source: dict | None = None) -> str:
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
                source=source or {"type": "test"},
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


def add_contract_artifact(
    engine,
    *,
    artifact_id: str,
    kind: str,
    path: str,
    manifest: dict | None,
    bundle_status: str = "valid",
    source: dict | None = None,
) -> str:
    with session_scope(engine) as session:
        artifact = add_artifact(
            session,
            ArtifactRecord(
                id=artifact_id,
                kind=kind,
                project_id=None,
                path=path,
                sha256=artifact_id[-1] * 64,
                size_bytes=10,
                schema_name=None,
                validation_status="skipped",
                validation_report=None,
                bundle_status=bundle_status,
                bundle_manifest=manifest,
                source=source or {"type": "test"},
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


def test_inspect_artifact_hides_stage_artifact_from_other_group(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'materials.db'}")
    create_tables(engine)
    add_contract_artifact(
        engine,
        artifact_id="art_other_group",
        kind="scenario-bundle",
        path="memory://scenario",
        manifest={
            "bundleType": "scenario",
            "producedBy": "build",
            "handoffTo": "prepare",
            "primary": {"role": "scenario", "file": "scenario.json"},
        },
        source={
            "type": "build-world-stage",
            "draftId": "draft_other",
            "groupId": "999",
            "userId": "900",
        },
    )
    tools = StageMaterialTools(engine=engine)
    workspace = {"_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"}}

    result = tools.inspect_artifact({"artifactId": "art_other_group"}, workspace)

    assert result == {
        "ok": False,
        "reason": "artifact_not_found",
        "artifactId": "art_other_group",
    }
    assert "groupId" not in str(result)
    assert "userId" not in str(result)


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


def test_search_web_registers_search_results_as_material_refs():
    search_calls = []

    def search_web(request: dict) -> dict:
        search_calls.append(request)
        return {
            "requestId": request.get("id"),
            "tool": "search_web",
            "status": "readable",
            "query": request["query"],
            "results": [
                {
                    "url": "https://example.test/dragon-courts",
                    "title": "Dragon Courts",
                    "snippet": "Lineage courts use oath tablets.",
                }
            ],
        }

    tools = StageMaterialTools(engine=None, web_searcher=search_web)
    workspace = {}

    result = tools.search_web(
        {"id": "search_1", "tool": "search_web", "query": "dragon court rituals"},
        workspace,
    )

    assert search_calls == [
        {"id": "search_1", "tool": "search_web", "query": "dragon court rituals"}
    ]
    assert result["status"] == "readable"
    assert result["materials"] == [
        {
            "id": workspace["materialIndex"][0]["id"],
            "kind": "url",
            "url": "https://example.test/dragon-courts",
            "title": "Dragon Courts",
            "summary": "Lineage courts use oath tablets.",
            "source": {"tool": "search_web", "requestId": "search_1"},
            "searchQuery": "dragon court rituals",
            "status": "unread",
        }
    ]
    assert workspace["materialIndex"] == result["materials"]


def test_read_material_resolves_workspace_material_id_to_url_ref():
    class FakeFetcher:
        def __init__(self):
            self.urls = []

        def fetch(self, url: str) -> dict:
            self.urls.append(url)
            return {
                "url": url,
                "status": "readable",
                "title": "Dragon Courts",
                "text": "Full article text.",
                "truncated": False,
            }

    fetcher = FakeFetcher()
    tools = StageMaterialTools(engine=None, url_material_fetcher=fetcher)
    workspace = {
        "materialIndex": [
            {
                "id": "mat_court",
                "kind": "url",
                "url": "https://example.test/dragon-courts",
                "title": "Dragon Courts",
            }
        ]
    }

    result = tools.read_material({"id": "read_1", "materialId": "mat_court"}, workspace)

    assert fetcher.urls == ["https://example.test/dragon-courts"]
    assert result == {
        "requestId": "read_1",
        "url": "https://example.test/dragon-courts",
        "status": "readable",
        "title": "Dragon Courts",
        "text": "Full article text.",
        "truncated": False,
    }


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


def test_read_material_hides_stage_artifact_from_other_group(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'read-materials.db'}")
    create_tables(engine)
    text_path = tmp_path / "secret-notes.md"
    text_path.write_text("secret cross-group notes", encoding="utf-8")
    artifact_id = add_text_artifact(
        engine,
        text_path,
        source={
            "type": "build-world-stage",
            "draftId": "draft_other",
            "groupId": "999",
            "userId": "900",
        },
    )
    tools = StageMaterialTools(engine=engine)
    material_ref = {"kind": "artifact", "artifactId": artifact_id}
    workspace = {"_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"}}

    result = tools.read_material(
        {"id": "read_1", "materialRef": material_ref},
        workspace,
    )

    assert result == {
        "requestId": "read_1",
        "status": "missing",
        "materialRef": material_ref,
    }
    assert "secret cross-group notes" not in str(result)


def test_list_artifact_candidates_returns_safe_recent_contract_matches(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'artifact-candidates.db'}")
    create_tables(engine)
    add_contract_artifact(
        engine,
        artifact_id="art_old",
        kind="scenario-bundle",
        path=str(tmp_path / "old.scenario-bundle.zip"),
        manifest={
            "bundleType": "scenario",
            "scenarioId": "old-gate",
            "producedBy": "build",
            "handoffTo": "prepare",
            "primary": {"role": "scenario", "file": "old.scn.json"},
        },
    )
    add_contract_artifact(
        engine,
        artifact_id="art_wrong",
        kind="prepared-bundle",
        path=str(tmp_path / "wrong.prepared-bundle.zip"),
        manifest={
            "bundleType": "prepared",
            "scenarioId": "prepared-gate",
            "producedBy": "prepare",
            "handoffTo": "run",
            "primary": {"role": "session", "file": "prepared.session.json"},
        },
    )
    add_contract_artifact(
        engine,
        artifact_id="art_new",
        kind="scenario-bundle",
        path=str(tmp_path / "new.scenario-bundle.zip"),
        manifest={
            "bundleType": "scenario",
            "scenarioId": "new-gate",
            "producedBy": "build",
            "handoffTo": "prepare",
            "primary": {"role": "scenario", "file": "new.scn.json"},
        },
    )
    tools = StageMaterialTools(engine=engine)

    result = tools.list_artifact_candidates(
        {"contract": "scenario-to-prepare", "limit": 5},
        {},
    )

    assert result == {
        "ok": True,
        "contract": "scenario-to-prepare",
        "limit": 5,
        "returned": 2,
        "candidates": [
            {
                "artifactId": "art_new",
                "kind": "scenario-bundle",
                "sizeBytes": 10,
                "validationStatus": "skipped",
                "bundleStatus": "valid",
                "manifest": {
                    "bundleType": "scenario",
                    "scenarioId": "new-gate",
                    "producedBy": "build",
                    "handoffTo": "prepare",
                    "primaryRole": "scenario",
                },
                "source": {"type": "test"},
            },
            {
                "artifactId": "art_old",
                "kind": "scenario-bundle",
                "sizeBytes": 10,
                "validationStatus": "skipped",
                "bundleStatus": "valid",
                "manifest": {
                    "bundleType": "scenario",
                    "scenarioId": "old-gate",
                    "producedBy": "build",
                    "handoffTo": "prepare",
                    "primaryRole": "scenario",
                },
                "source": {"type": "test"},
            },
        ],
    }
    assert str(tmp_path) not in str(result)


def test_list_artifact_candidates_filters_stage_artifacts_from_other_groups(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'group-candidates.db'}")
    create_tables(engine)
    manifest = {
        "bundleType": "scenario",
        "scenarioId": "dragon-gate",
        "producedBy": "build",
        "handoffTo": "prepare",
        "primary": {"role": "scenario", "file": "dragon.scn.json"},
    }
    add_contract_artifact(
        engine,
        artifact_id="art_global",
        kind="scenario-bundle",
        path=str(tmp_path / "global.scenario-bundle.zip"),
        manifest=manifest,
        source={"type": "imported-local", "sourcePath": "memory://global"},
    )
    add_contract_artifact(
        engine,
        artifact_id="art_other_group",
        kind="scenario-bundle",
        path=str(tmp_path / "other.scenario-bundle.zip"),
        manifest=manifest,
        source={
            "type": "build-world-stage",
            "draftId": "draft_other",
            "groupId": "999",
            "userId": "900",
        },
    )
    add_contract_artifact(
        engine,
        artifact_id="art_same_group",
        kind="scenario-bundle",
        path=str(tmp_path / "same.scenario-bundle.zip"),
        manifest=manifest,
        source={
            "type": "build-world-stage",
            "draftId": "draft_same",
            "groupId": "100",
            "userId": "200",
        },
    )
    tools = StageMaterialTools(engine=engine)
    workspace = {"_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"}}

    result = tools.list_artifact_candidates(
        {"contract": "scenario-to-prepare", "limit": 10},
        workspace,
    )

    assert result["ok"] is True
    assert [candidate["artifactId"] for candidate in result["candidates"]] == [
        "art_same_group",
        "art_global",
    ]
    assert "art_other_group" not in str(result)
    assert "groupId" not in str(result)
    assert "userId" not in str(result)
