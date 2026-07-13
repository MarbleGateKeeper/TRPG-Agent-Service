from copy import deepcopy
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

from fastapi.testclient import TestClient

from tests.integration.test_build_workbench_api import (
    _confirm_all_review_units,
    _install_current_playability_records,
)
from trpg_service.artifact_packages import (
    ARTIFACT_FORMAT_VERSION,
    PACKAGE_KIND,
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageReader,
    ArtifactPackageSpec,
    ArtifactPackageWriter,
    AudienceContext,
    MemberAudience,
    PackageStage,
)
from trpg_service.config import Settings
from trpg_service.main import create_app
from trpg_service.storage.db import session_scope
from trpg_service.storage.models import StageSessionRecord

FIXED_NOW = datetime(2042, 5, 17, 12, 30, tzinfo=UTC)
AUTHOR_QQ_ID = "82001"
VIEWER_QQ_ID = "82002"
DRAFT_ID = "draft_phase2b_acceptance"
SERVICE_AUDIENCE = AudienceContext(roles=frozenset({"service"}))
SCENARIO_CONTENT = {
    "meta": {
        "title": "雾港沉钟",
        "summary": "调查雾港每夜响起的无源钟声。",
    },
    "premise": {"text": "潮水退去后，旧码头出现一扇石门。"},
    "truth": {
        "text": "海底钟声来自沉没档案馆。",
        "revealOnSettlement": True,
    },
}
UNKNOWN_BINARY = b"\x00\xffphase-2b\x10\x80opaque-member"


def _app(tmp_path: Path):
    app = create_app(
        settings=Settings(
            _env_file=None,
            model_provider="fake",
            trpg_db_url=f"sqlite:///{tmp_path / 'phase2b-e2e.db'}",
            trpg_artifact_root=tmp_path / "artifacts",
            public_base_url="http://localhost:8000",
        )
    )
    app.state.platform_clock = lambda: FIXED_NOW
    return app


def _provision(app, qq_user_id: str) -> str:
    result = app.state.account_service.provision(
        qq_user_id,
        now=FIXED_NOW - timedelta(minutes=1),
    )
    assert result.created is True
    assert result.initial_password is not None
    return result.initial_password


def _install_scenario_draft(app, stage_session_id: str) -> None:
    with session_scope(app.state.engine) as session:
        record = session.get(StageSessionRecord, stage_session_id)
        assert record is not None
        workspace = deepcopy(record.workspace)
        workspace["draftVersions"] = [
            {
                "id": DRAFT_ID,
                "draftType": "scenario",
                "version": 1,
                "title": SCENARIO_CONTENT["meta"]["title"],
                "content": deepcopy(SCENARIO_CONTENT),
                "validation": {"ok": True},
            }
        ]
        _confirm_all_review_units(workspace)
        confirmation = {
            "status": "accepted",
            "summary": "Confirmed for the Phase 2b acceptance chain.",
            "sourceEventIds": ["evt_phase2b_confirmation"],
            "appliesToDraftId": DRAFT_ID,
        }
        workspace["buildWorkspace"] = {
            "draftArtifacts": {"scenario": {"draftId": DRAFT_ID}},
            "confirmationLedgers": {
                "scenario": {
                    "productType": "scenario",
                    "milestones": {
                        milestone: dict(confirmation)
                        for milestone in (
                            "scope_budget",
                            "diverse_skeleton",
                            "default_timeline",
                            "beats_details_sea",
                            "player_packaging",
                        )
                    },
                    "requiredConfirmations": [
                        dict(confirmation, kind="difficulty-presets"),
                        dict(confirmation, kind="rules-full-mechanics"),
                    ],
                    "clearanceItems": [],
                }
            },
            "canonFidelityReports": {
                "scenario": [
                    {
                        "draftId": DRAFT_ID,
                        "draftVersion": 1,
                        "status": "passed",
                        "issues": [],
                    }
                ]
            },
        }
        _install_current_playability_records(workspace)
        record.workspace = workspace


class _FakeBundleTools:
    def seal_scenario_bundle(self, request: dict, workspace: dict) -> dict:
        artifact_id = "art_fake_phase2b_scenario"
        workspace.setdefault("buildWorkbench", {}).setdefault("session", {})["sealedArtifacts"] = {
            "scenario": {
                "artifactId": artifact_id,
                "draftId": request.get("draftId") or DRAFT_ID,
            }
        }
        return {
            "ok": True,
            "scenarioBundle": {
                "artifactId": artifact_id,
                "draftId": request.get("draftId") or DRAFT_ID,
            },
        }


def _install_fake_seal_dependencies(monkeypatch) -> None:
    monkeypatch.setattr(
        "trpg_service.api.build_workbench._bundle_tools",
        lambda request: _FakeBundleTools(),
    )


def _write_v2_package_with_unknown_binary(root: Path) -> Path:
    spec = ArtifactPackageSpec(
        manifest=ArtifactManifest(
            artifact_format_version=ARTIFACT_FORMAT_VERSION,
            package_kind=PACKAGE_KIND,
            domain_type="scenario",
            schema_version="1.0",
            id="scenario.phase2b-binary-import",
            title="二进制原件导入",
            stage=PackageStage(produced_by="build", handoff_to="prepare"),
            primary_member_id="scenario.main",
            created_at=FIXED_NOW,
            source={"type": "phase2b-acceptance"},
            capabilities={"scenario": {"mainMemberId": "scenario.main"}},
            dependencies=[],
        ),
        members=(
            ArtifactMember(
                id="scenario.main",
                path="content/scenario.json",
                role="scenario",
                media_type="application/json",
                schema="scenario",
                sha256="",
                size_bytes=0,
                summary="Scenario document for the import acceptance chain.",
                audiences=(MemberAudience("group"),),
            ),
            ArtifactMember(
                id="appendix.opaque-binary",
                path="extras/opaque-member.bin",
                role="content-entry",
                media_type="application/octet-stream",
                schema=None,
                sha256="",
                size_bytes=0,
                summary="Unknown binary member with no legacy semantic role.",
                audiences=(MemberAudience("group"),),
            ),
        ),
        provenance={"type": "phase2b-acceptance", "createdAt": FIXED_NOW.isoformat()},
        member_contents={
            "scenario.main": {
                "meta": {
                    "scenarioId": "scenario.phase2b-binary-import",
                    "title": "二进制原件导入",
                },
                "scenes": [],
                "playerSetup": {},
            },
            "appendix.opaque-binary": UNKNOWN_BINARY,
        },
    )
    return (
        ArtifactPackageWriter(root)
        .write(
            spec,
            file_name="phase2b-binary-import.artifact-package.zip",
        )
        .path
    )


def test_phase2b_complete_platform_workbench_row_native_and_import_chain(
    tmp_path,
    monkeypatch,
):
    app = _app(tmp_path)
    author_password = _provision(app, AUTHOR_QQ_ID)
    viewer_password = _provision(app, VIEWER_QQ_ID)
    author = TestClient(app)

    # 1. Author A logs in through the platform.
    author_login = author.post(
        "/platform/api/auth/login",
        json={"username": AUTHOR_QQ_ID, "password": author_password},
    )
    assert author_login.status_code == 200
    assert author_login.json()["qqUserId"] == AUTHOR_QQ_ID
    assert "platform_session" in author.cookies

    # 2. The platform bridge obtains and reuses A's owner-token workbench session.
    first_bridge = author.post("/platform/api/author/workbench-sessions")
    second_bridge = author.post("/platform/api/author/workbench-sessions")
    assert first_bridge.status_code == second_bridge.status_code == 200
    stage_session_id = first_bridge.json()["stageSessionId"]
    assert second_bridge.json()["stageSessionId"] == stage_session_id
    assert "build_workbench_owner_token" in author.cookies
    bridged_session = author.get("/build-workbench/api/session")
    assert bridged_session.status_code == 200
    assert bridged_session.json()["session"]["stageSessionId"] == stage_session_id
    assert bridged_session.json()["session"]["ownerUserId"] == AUTHOR_QQ_ID

    _install_scenario_draft(app, stage_session_id)
    _install_fake_seal_dependencies(monkeypatch)
    app.state.napcat_dispatcher = None

    # 3. A seals the scenario over the real workbench HTTP route with fake externals.
    sealed = author.post(
        "/build-workbench/api/seal",
        json={"productType": "scenario", "draftId": DRAFT_ID},
    )
    assert sealed.status_code == 200, sealed.text
    sealed_payload = sealed.json()
    assert sealed_payload["ok"] is True
    assert sealed_payload["scenarioBundle"]["artifactId"] == "art_fake_phase2b_scenario"
    assert sealed_payload["rowNative"]["status"] == "materialized"
    assert sealed_payload["preview"]["readiness"]["ready"] is True
    assert sealed_payload["preview"]["readiness"]["blockers"] == []
    scenario_id = sealed_payload["rowNative"]["entityId"]
    version_id = sealed_payload["rowNative"]["versionId"]
    assert isinstance(scenario_id, str) and scenario_id
    assert isinstance(version_id, str) and version_id
    with session_scope(app.state.engine) as session:
        sealed_record = session.get(StageSessionRecord, stage_session_id)
        assert sealed_record.workspace["buildWorkbench"]["readiness"]["ready"] is True
        [delivery_notification] = sealed_record.workspace["buildWorkbench"]["deliveryNotifications"]
    assert delivery_notification["channel"] == "qq"
    assert delivery_notification["status"] == "failed"
    assert delivery_notification["reason"] == "missing_group_or_dispatcher"
    assert delivery_notification["artifactIds"] == ["art_fake_phase2b_scenario"]
    assert delivery_notification["productType"] == "scenario"

    # 4. A's works API automatically exposes the scenario and its row-native version.
    works = author.get("/platform/api/author/works")
    assert works.status_code == 200
    matching_scenarios = [item for item in works.json()["scenarios"] if item["id"] == scenario_id]
    assert len(matching_scenarios) == 1
    author_account = app.state.account_store.get_by_qq_user_id(AUTHOR_QQ_ID)
    assert matching_scenarios[0]["ownerAccountId"] == author_account.id
    assert [item["id"] for item in matching_scenarios[0]["versions"]] == [version_id]
    assert matching_scenarios[0]["versions"][0]["artifactId"] is None

    # 5. Repeated row-native downloads are byte-for-byte deterministic.
    download_path = f"/platform/api/author/artifacts/by-version/{version_id}/download"
    first_download = author.get(download_path)
    second_download = author.get(download_path)
    assert first_download.status_code == second_download.status_code == 200
    assert first_download.content
    assert first_download.content == second_download.content

    # 6. The repository reader reconstructs exactly what the version rows reassemble.
    derived_path = tmp_path / "phase2b-derived.artifact-package.zip"
    derived_path.write_bytes(first_download.content)
    derived_reader = ArtifactPackageReader(derived_path)
    derived_reader.validate_metadata()
    scenario_members = sorted(
        (
            member
            for member in derived_reader.all_members()
            if member.chunking and member.chunking.get("document") == "scenario"
        ),
        key=lambda member: member.chunking["position"],
    )
    reconstructed_scenario = {
        member.chunking["documentKey"]: derived_reader.read_member(
            member.id,
            SERVICE_AUDIENCE,
        ).json
        for member in scenario_members
    }
    version_scenario = app.state.content_entry_service.reassemble(version_id, "scenario")
    assert [member.chunking["documentKey"] for member in scenario_members] == list(SCENARIO_CONTENT)
    assert reconstructed_scenario == version_scenario
    assert reconstructed_scenario == SCENARIO_CONTENT

    # 7. Public publishing lets logged-in author B read the scenario through Phase 2a.
    published = author.post(
        f"/platform/api/author/scenarios/{scenario_id}/publish-level",
        json={"publishLevel": "public"},
    )
    assert published.status_code == 200
    assert published.json()["publishLevel"] == "public"
    viewer = TestClient(app)
    viewer_login = viewer.post(
        "/platform/api/auth/login",
        json={"username": VIEWER_QQ_ID, "password": viewer_password},
    )
    assert viewer_login.status_code == 200
    assert viewer_login.json()["qqUserId"] == VIEWER_QQ_ID
    visible_scenarios = viewer.get("/platform/api/library/scenarios")
    assert visible_scenarios.status_code == 200
    assert scenario_id in {item["id"] for item in visible_scenarios.json()["scenarios"]}
    viewer_detail = viewer.get(f"/platform/api/library/scenarios/{scenario_id}")
    assert viewer_detail.status_code == 200
    assert viewer_detail.json()["versions"][0]["id"] == version_id

    # 8. Public content filtering excludes the reveal-on-settlement truth entry.
    all_version_entries = app.state.content_entry_store.entries_for_version(version_id)
    truth_entry = next(
        item
        for item in all_version_entries
        if item.binding.document == "scenario" and item.binding.document_key == "truth"
    )
    assert truth_entry.binding.audience == ["reveal-on-settlement"]
    public_entries = app.state.content_entry_store.entries_for_version(
        version_id,
        audiences={"public"},
    )
    assert truth_entry.entry.id not in {item.entry.id for item in public_entries}
    assert "truth" not in app.state.content_entry_service.reassemble(
        version_id,
        "scenario",
        audiences={"public"},
    )

    # 9. Store-level FTS5 finds the Chinese truth text bound to this version.
    search_hits = app.state.content_entry_store.search_entries("海底钟声")
    hit_entry_ids = {entry_id for entry_id, _search_text in search_hits}
    assert truth_entry.entry.id in hit_entry_ids
    version_hits = [item for item in all_version_entries if item.entry.id in hit_entry_ids]
    assert [(item.binding.version_ref, item.binding.document_key) for item in version_hits] == [
        (version_id, "truth")
    ]

    # 10. A valid writer-built v2 package with an unknown binary member imports by HTTP.
    import_source = _write_v2_package_with_unknown_binary(tmp_path / "incoming")
    import_source_bytes = import_source.read_bytes()
    import_reader = ArtifactPackageReader(import_source)
    import_reader.validate_metadata()
    source_binary_member = next(
        member for member in import_reader.all_members() if member.id == "appendix.opaque-binary"
    )
    assert source_binary_member.role == "content-entry"
    assert import_reader.read_member(source_binary_member.id, SERVICE_AUDIENCE).bytes == (
        UNKNOWN_BINARY
    )
    imported = author.post(
        "/platform/api/author/import",
        files={"file": (import_source.name, import_source_bytes, "application/zip")},
    )
    assert imported.status_code == 201
    imported_payload = imported.json()
    assert imported_payload["entityType"] == "scenario"
    assert imported_payload["entity"]["name"] == "二进制原件导入"

    # 11. The unknown binary member becomes a hash- and byte-identical blob content row.
    imported_scenario = app.state.scenario_store.get(imported_payload["entity"]["id"])
    imported_version = app.state.scenario_store.latest_version(imported_scenario.id)
    imported_entries = app.state.content_entry_store.entries_for_version(imported_version.id)
    binary_entries = [
        item for item in imported_entries if item.binding.document == "extras/opaque-member.bin"
    ]
    assert len(binary_entries) == 1
    imported_binary = binary_entries[0]
    assert imported_binary.binding.document_key == "$"
    assert imported_binary.entry.payload_kind == "blob"
    assert imported_binary.entry.payload_blob == UNKNOWN_BINARY
    # content_hash 带 payload_kind 域前缀,防止 text/json/blob 同字节跨型碰撞。
    assert (
        imported_binary.entry.content_hash
        == sha256(b"blob\x00" + UNKNOWN_BINARY).hexdigest()
    )

    # 12. The original imported artifact remains exactly downloadable by its artifact id.
    original_download = author.get(
        f"/platform/api/author/artifacts/{imported_payload['artifactId']}/download"
    )
    assert original_download.status_code == 200
    assert original_download.content == import_source_bytes
