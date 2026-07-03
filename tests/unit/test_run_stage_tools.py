import json
from datetime import datetime, timezone
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from trpg_service.artifacts.contracts import PREPARED_TO_RUN
from trpg_service.artifact_packages import (
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageSpec,
    ArtifactPackageWriter,
    PackageStage,
    VisibilityPolicy,
    VisibilityRule,
)
from trpg_service.runners.run_context import load_run_state
from trpg_service.stage_sessions.run_tools import RunStageTools
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import (
    add_artifact,
    get_seat_binding_for_run_user,
    get_napcat_binding_by_group,
    get_run,
    get_table,
)


def test_select_prepared_bundle_validates_contract_and_updates_workspace(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'run-tools.db'}")
    create_tables(engine)
    with session_scope(engine) as session:
        artifact = add_artifact(
            session,
            ArtifactRecord(
                id="art_abc123",
                kind=PREPARED_TO_RUN.kind,
                project_id=None,
                path=str(tmp_path / "prepared.zip"),
                sha256="0" * 64,
                size_bytes=10,
                schema_name=None,
                validation_status="skipped",
                validation_report=None,
                bundle_status="valid",
                bundle_manifest={
                    "bundleType": PREPARED_TO_RUN.bundle_type,
                    "producedBy": PREPARED_TO_RUN.produced_by,
                    "handoffTo": PREPARED_TO_RUN.handoff_to,
                    "primary": {"role": PREPARED_TO_RUN.primary_role, "file": "session.json"},
                    "sessionId": "session_dragon_table",
                },
                source={"type": "test"},
            ),
        )
        artifact_id = artifact.id

    workspace = {}
    result = RunStageTools(engine).select_prepared_bundle(
        {"artifactId": artifact_id},
        workspace,
    )

    assert result["ok"] is True
    assert result["sourcePreparedBundle"] == {
        "artifactId": "art_abc123",
        "sessionId": "session_dragon_table",
    }
    assert {
        key: value
        for key, value in workspace["runWorkspace"]["sourcePreparedBundle"].items()
        if key != "path"
    } == result["sourcePreparedBundle"]
    assert workspace["runWorkspace"]["sourcePreparedBundle"]["path"] == str(
        tmp_path / "prepared.zip"
    )


def test_select_prepared_bundle_rejects_wrong_contract(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'run-tools-invalid.db'}")
    create_tables(engine)
    with session_scope(engine) as session:
        artifact = add_artifact(
            session,
            ArtifactRecord(
                id="art_wrong",
                kind="scenario-bundle",
                project_id=None,
                path=str(tmp_path / "scenario.zip"),
                sha256="1" * 64,
                size_bytes=10,
                schema_name=None,
                validation_status="skipped",
                validation_report=None,
                bundle_status="valid",
                bundle_manifest={
                    "bundleType": "scenario",
                    "producedBy": "build",
                    "handoffTo": "prepare",
                    "primary": {"role": "scenario", "file": "scenario.json"},
                },
                source={"type": "test"},
            ),
        )
        artifact_id = artifact.id

    workspace = {}
    result = RunStageTools(engine).select_prepared_bundle(
        {"artifactId": artifact_id},
        workspace,
    )

    assert result == {
        "ok": False,
        "reason": "invalid_prepared_bundle",
        "artifactId": "art_wrong",
        "kind": "scenario-bundle",
        "bundleStatus": "valid",
    }
    assert workspace == {}


def test_read_prepared_package_context_uses_v1_contract_and_omits_private_seat_data(
    tmp_path,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'run-package-context.db'}")
    create_tables(engine)
    prepared_path, manifest = write_prepared_session_package(
        tmp_path / "dragon-gate.artifact-package.zip"
    )
    prepared_id = add_prepared_package_artifact(engine, prepared_path, manifest)
    workspace = {
        "_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"},
        "runWorkspace": {
            "sourcePreparedBundle": {
                "artifactId": prepared_id,
                "path": str(prepared_path),
            }
        },
    }

    result = RunStageTools(engine).read_prepared_bundle_context({}, workspace)

    assert result["ok"] is True
    assert result["preparedBundleContext"]["artifactId"] == prepared_id
    assert result["preparedBundleContext"]["manifest"]["domainType"] == "prepared-session"
    assert result["preparedBundleContext"]["session"]["meta"]["scenarioId"] == "dragon-gate"
    assert result["preparedBundleContext"]["liveSave"]["activeScenario"] == {
        "scenarioId": "dragon-gate"
    }
    serialized_model_context = json.dumps(
        result["preparedBundleContext"],
        ensure_ascii=False,
    )
    serialized_internal_context = json.dumps(
        workspace["runWorkspace"]["preparedBundleContext"],
        ensure_ascii=False,
    )
    assert "PRIVATE_SEAT_SENTINEL" not in serialized_model_context
    assert "PRIVATE_SEAT_SENTINEL" not in serialized_internal_context


def test_read_prepared_package_context_resolves_renamed_members_from_capabilities(
    tmp_path,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'run-package-context.db'}")
    create_tables(engine)
    prepared_path, manifest = write_prepared_session_package(
        tmp_path / "dragon-gate-renamed.artifact-package.zip",
        member_ids={
            "session": "session.renamed",
            "scenario": "scenario.renamed",
            "run_public": "run.renamed-public",
            "run_gm": "run.renamed-gm",
        },
    )
    prepared_id = add_prepared_package_artifact(engine, prepared_path, manifest)
    workspace = {
        "_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"},
        "runWorkspace": {
            "sourcePreparedBundle": {
                "artifactId": prepared_id,
                "path": str(prepared_path),
            }
        },
    }

    result = RunStageTools(engine).read_prepared_bundle_context({}, workspace)

    assert result["ok"] is True
    assert result["preparedBundleContext"]["session"]["meta"]["scenarioId"] == "dragon-gate"
    assert workspace["runWorkspace"]["preparedBundleContext"]["liveSave"]["meta"][
        "campaignId"
    ] == "camp_dragon-gate"
    assert workspace["runWorkspace"]["preparedBundleContext"]["scenario"]["meta"][
        "scenarioId"
    ] == "dragon-gate"


def test_read_prepared_bundle_context_loads_session_and_live_save(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'run-context.db'}")
    create_tables(engine)
    prepared_path = write_prepared_bundle(tmp_path / "dragon-gate.prepared-bundle.zip")
    prepared_id = add_prepared_artifact(engine, prepared_path)
    workspace = {
        "runWorkspace": {
            "sourcePreparedBundle": {
                "artifactId": prepared_id,
                "path": str(prepared_path),
            }
        }
    }

    result = RunStageTools(engine).read_prepared_bundle_context({}, workspace)

    assert result["ok"] is True
    assert result["preparedBundleContext"]["artifactId"] == prepared_id
    assert result["preparedBundleContext"]["manifest"]["scenarioId"] == "dragon-gate"
    assert result["preparedBundleContext"]["session"]["meta"]["scenarioId"] == "dragon-gate"
    assert result["preparedBundleContext"]["session"]["seats"] == [
        {"seatId": "s1", "pcId": "pc_drake"}
    ]
    assert result["preparedBundleContext"]["liveSave"]["activeScenario"] == {
        "scenarioId": "dragon-gate"
    }
    assert "scenario" not in result["preparedBundleContext"]
    assert workspace["runWorkspace"]["preparedBundleContext"]["scenario"]["scenes"] == [
        {"id": "scene_gate", "title": "Storm Gate"},
        {"id": "scene_tower", "title": "Signal Tower"},
    ]

    slice_result = RunStageTools(engine).read_relevant_scenario_slice(
        {"ids": ["scene_gate"]},
        workspace,
    )

    assert slice_result == {
        "ok": True,
        "slice": {
            "scenarioId": "dragon-gate",
            "requestedIds": ["scene_gate"],
            "items": [{"id": "scene_gate", "title": "Storm Gate"}],
        },
    }


def test_read_prepared_bundle_context_bounds_model_visible_session_and_live_save(
    tmp_path,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'run-context.db'}")
    create_tables(engine)
    prepared_path = write_large_prepared_bundle(
        tmp_path / "large.prepared-bundle.zip"
    )
    prepared_id = add_prepared_artifact(engine, prepared_path)
    workspace = {
        "runWorkspace": {
            "sourcePreparedBundle": {
                "artifactId": prepared_id,
                "path": str(prepared_path),
            }
        }
    }

    result = RunStageTools(engine).read_prepared_bundle_context({}, workspace)

    model_context = result["preparedBundleContext"]
    internal_context = workspace["runWorkspace"]["preparedBundleContext"]
    assert result["ok"] is True
    assert model_context["artifactId"] == prepared_id
    assert model_context["manifest"]["scenarioId"] == "dragon-gate"
    assert model_context["session"]["meta"]["scenarioId"] == "dragon-gate"
    assert model_context["session"]["seatCount"] == 1
    assert model_context["session"]["playerCharacterCount"] == 1
    assert model_context["liveSave"]["activeScenario"] == {"scenarioId": "dragon-gate"}
    assert model_context["liveSave"]["sessionLogCount"] == 30
    assert model_context["truncated"] is True
    assert "session.playerCharacters" in model_context["omittedKeys"]
    assert "liveSave.sessionLog" in model_context["omittedKeys"]
    assert "VERY_LARGE_SESSION_EXTENSION_SENTINEL" not in json.dumps(
        model_context,
        ensure_ascii=False,
    )
    assert "VERY_LARGE_LIVE_SAVE_LOG_SENTINEL" not in json.dumps(
        model_context,
        ensure_ascii=False,
    )
    assert "VERY_LARGE_SESSION_EXTENSION_SENTINEL" in json.dumps(
        internal_context,
        ensure_ascii=False,
    )
    assert "VERY_LARGE_LIVE_SAVE_LOG_SENTINEL" in json.dumps(
        internal_context,
        ensure_ascii=False,
    )


def test_read_prepared_bundle_context_hides_stage_artifact_from_other_group(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'run-context.db'}")
    create_tables(engine)
    prepared_path = write_prepared_bundle(tmp_path / "dragon-gate.prepared-bundle.zip")
    prepared_id = add_prepared_artifact(
        engine,
        prepared_path,
        source={
            "type": "prepare-world-stage",
            "sourceArtifactId": "art_scenario",
            "draftId": "draft_other",
            "groupId": "999",
            "userId": "900",
        },
    )
    workspace = {
        "_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"},
        "runWorkspace": {
            "sourcePreparedBundle": {
                "artifactId": prepared_id,
                "path": str(prepared_path),
            }
        },
    }

    result = RunStageTools(engine).read_prepared_bundle_context({}, workspace)

    assert result == {
        "ok": False,
        "reason": "artifact_not_found",
        "artifactId": prepared_id,
    }
    assert "preparedBundleContext" not in workspace["runWorkspace"]


def test_read_prepared_bundle_context_rejects_missing_source_without_mutation(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'run-context.db'}")
    create_tables(engine)
    workspace = {}

    result = RunStageTools(engine).read_prepared_bundle_context({}, workspace)

    assert result == {"ok": False, "reason": "missing_prepared_bundle"}
    assert workspace == {}


def test_read_relevant_scenario_slice_rejects_missing_prepared_context(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'run-slice.db'}")
    create_tables(engine)
    workspace = {"runWorkspace": {}}

    result = RunStageTools(engine).read_relevant_scenario_slice(
        {"ids": ["scene_gate"]},
        workspace,
    )

    assert result == {"ok": False, "reason": "missing_prepared_bundle_context"}
    assert workspace == {"runWorkspace": {}}


def test_read_relevant_scenario_slice_returns_only_requested_ids(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'run-slice.db'}")
    create_tables(engine)
    workspace = {
        "runWorkspace": {
            "preparedBundleContext": {
                "manifest": {"scenarioId": "dragon-gate"},
                "scenario": {
                    "scenes": [
                        {"id": "scene_gate", "title": "Storm Gate"},
                        {"id": "scene_tower", "title": "Signal Tower"},
                    ],
                    "npcs": [
                        {"id": "npc_warden", "name": "Warden"},
                    ],
                },
                "session": {"playerCharacters": [{"id": "pc_drake", "name": "Drake"}]},
            }
        }
    }

    result = RunStageTools(engine).read_relevant_scenario_slice(
        {"ids": ["scene_gate", "npc_warden", "missing_id"]},
        workspace,
    )

    assert result == {
        "ok": True,
        "slice": {
            "scenarioId": "dragon-gate",
            "requestedIds": ["scene_gate", "npc_warden", "missing_id"],
            "items": [
                {"id": "scene_gate", "title": "Storm Gate"},
                {"id": "npc_warden", "name": "Warden"},
            ],
        },
    }
    assert "Signal Tower" not in json.dumps(result, ensure_ascii=False)
    assert "Drake" not in json.dumps(result, ensure_ascii=False)


def test_read_relevant_scenario_slice_rejects_too_many_requested_ids(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'run-slice.db'}")
    create_tables(engine)
    ids = [f"scene_{index}" for index in range(21)]
    workspace = {
        "runWorkspace": {
            "preparedBundleContext": {
                "manifest": {"scenarioId": "dragon-gate"},
                "scenario": {"scenes": [{"id": scene_id} for scene_id in ids]},
            }
        }
    }

    result = RunStageTools(engine).read_relevant_scenario_slice(
        {"ids": ids},
        workspace,
    )

    assert result == {
        "ok": False,
        "reason": "too_many_requested_ids",
        "requestedIdCount": 21,
        "maxRequestedIds": 20,
    }


def test_read_relevant_scenario_slice_truncates_large_nested_item(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'run-slice.db'}")
    create_tables(engine)
    workspace = {
        "runWorkspace": {
            "preparedBundleContext": {
                "manifest": {"scenarioId": "dragon-gate"},
                "scenario": {
                    "scenes": [
                        {
                            "id": "scene_archive",
                            "title": "Archive",
                            "summary": "A bounded summary remains useful.",
                            "chapters": [
                                {
                                    "id": f"chapter_{index}",
                                    "title": f"Chapter {index}",
                                    "body": "x" * 200,
                                }
                                for index in range(12)
                            ],
                            "deep": {
                                "a": {
                                    "b": {
                                        "c": {
                                            "d": "too deep",
                                        }
                                    }
                                }
                            },
                        }
                    ],
                },
            }
        }
    }

    result = RunStageTools(engine).read_relevant_scenario_slice(
        {"ids": ["scene_archive"]},
        workspace,
    )

    assert result["ok"] is True
    assert result["slice"]["truncated"] is True
    assert result["slice"]["truncatedItemIds"] == ["scene_archive"]
    item = result["slice"]["items"][0]
    assert item["id"] == "scene_archive"
    assert item["title"] == "Archive"
    assert item["summary"] == "A bounded summary remains useful."
    assert item["_truncated"] is True
    assert len(json.dumps(item, ensure_ascii=False)) < 1200
    assert "chapter_11" not in json.dumps(item, ensure_ascii=False)
    assert "too deep" not in json.dumps(item, ensure_ascii=False)


def test_read_relevant_scenario_slice_ref_only_for_nested_unrequested_id(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'run-slice.db'}")
    create_tables(engine)
    workspace = {
        "runWorkspace": {
            "preparedBundleContext": {
                "manifest": {"scenarioId": "dragon-gate"},
                "scenario": {
                    "scenes": [
                        {
                            "id": "scene_gate",
                            "title": "Storm Gate",
                            "npc": {
                                "id": "npc_secret",
                                "name": "Secret Warden",
                                "secret": "do not leak",
                            },
                        }
                    ],
                    "npcs": [
                        {
                            "id": "npc_secret",
                            "name": "Secret Warden",
                            "secret": "do not leak",
                        }
                    ],
                },
            }
        }
    }

    result = RunStageTools(engine).read_relevant_scenario_slice(
        {"ids": ["scene_gate"]},
        workspace,
    )

    assert result["ok"] is True
    assert result["slice"]["withheldNestedItemIds"] == ["npc_secret"]
    scene = result["slice"]["items"][0]
    assert scene["id"] == "scene_gate"
    assert scene["npc"] == {"id": "npc_secret", "_refOnly": True}
    assert "do not leak" not in json.dumps(result, ensure_ascii=False)


def test_read_relevant_scenario_slice_returns_explicit_nested_id_as_own_item(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'run-slice.db'}")
    create_tables(engine)
    workspace = {
        "runWorkspace": {
            "preparedBundleContext": {
                "manifest": {"scenarioId": "dragon-gate"},
                "scenario": {
                    "scenes": [
                        {
                            "id": "scene_gate",
                            "title": "Storm Gate",
                            "npc": {
                                "id": "npc_secret",
                                "name": "Secret Warden",
                                "secret": "do not leak",
                            },
                        }
                    ],
                    "npcs": [
                        {
                            "id": "npc_secret",
                            "name": "Secret Warden",
                            "secret": "do not leak",
                        }
                    ],
                },
            }
        }
    }

    result = RunStageTools(engine).read_relevant_scenario_slice(
        {"ids": ["scene_gate", "npc_secret"]},
        workspace,
    )

    assert result["ok"] is True
    assert result["slice"]["withheldNestedItemIds"] == ["npc_secret"]
    assert result["slice"]["items"][0]["npc"] == {
        "id": "npc_secret",
        "_refOnly": True,
    }
    assert result["slice"]["items"][1]["id"] == "npc_secret"
    assert result["slice"]["items"][1]["secret"] == "do not leak"


def write_prepared_bundle(path: Path) -> Path:
    scenario_doc = {
        "meta": {"scenarioId": "dragon-gate", "schemaVersion": "0.1"},
        "scenes": [
            {"id": "scene_gate", "title": "Storm Gate"},
            {"id": "scene_tower", "title": "Signal Tower"},
        ],
        "npcs": [{"id": "npc_warden", "name": "Warden"}],
    }
    session_doc = {
        "meta": {"scenarioId": "dragon-gate", "schemaVersion": "0.1"},
        "playerCharacters": [{"id": "pc_drake", "name": "Drake", "stats": {}}],
        "seats": [{"seatId": "s1", "pcId": "pc_drake"}],
        "selectedDifficulty": "normal",
        "selectedOptionalRules": [],
        "safety": {"stopSignal": "pause"},
    }
    run_state = {
        "meta": {"campaignId": "camp_dragon-gate", "schemaVersion": "0.1"},
        "activeScenario": {"scenarioId": "dragon-gate"},
        "worldState": {"basePins": [], "overlay": {}},
        "party": [{"id": "pc_drake", "name": "Drake", "stats": {}}],
        "sessionLog": [],
    }
    with ZipFile(path, "w") as archive:
        archive.writestr(
            "manifest.json",
            json.dumps(
                {
                    "bundleType": PREPARED_TO_RUN.bundle_type,
                    "schemaVersion": "0.1",
                    "scenarioId": "dragon-gate",
                    "producedBy": PREPARED_TO_RUN.produced_by,
                    "handoffTo": PREPARED_TO_RUN.handoff_to,
                    "primary": {
                        "role": PREPARED_TO_RUN.primary_role,
                        "file": "dragon-gate.session.json",
                    },
                    "carriedScenario": {"file": "dragon-gate.scn.json"},
                    "liveSave": {"file": "dragon-gate.run.json"},
                }
            ),
        )
        archive.writestr("dragon-gate.scn.json", json.dumps(scenario_doc))
        archive.writestr("dragon-gate.session.json", json.dumps(session_doc))
        archive.writestr("dragon-gate.run.json", json.dumps(run_state))
    return path


def package_member(
    member_id: str,
    role: str,
    path: str,
    *,
    visibility: str = "group",
    read_priority: str = "read-first",
) -> ArtifactMember:
    return ArtifactMember(
        id=member_id,
        path=path,
        role=role,
        media_type="application/json" if path.endswith(".json") else "text/markdown",
        schema=None,
        sha256="",
        size_bytes=0,
        visibility=visibility,
        summary=member_id,
        read_priority=read_priority,
    )


def write_prepared_session_package(
    path: Path,
    *,
    member_ids: dict[str, str] | None = None,
) -> tuple[Path, dict]:
    member_ids = member_ids or {}
    session_member_id = member_ids.get("session", "session.public")
    scenario_member_id = member_ids.get("scenario", "scenario.carried")
    run_public_member_id = member_ids.get("run_public", "run.initial-public")
    run_gm_member_id = member_ids.get("run_gm", "run.initial-gm")
    scenario_doc = {
        "meta": {"scenarioId": "dragon-gate", "schemaVersion": "0.1"},
        "scenes": [{"id": "scene_gate", "title": "Storm Gate"}],
    }
    session_doc = {
        "meta": {"scenarioId": "dragon-gate", "schemaVersion": "0.1"},
        "playerCharacters": [{"id": "pc_drake", "name": "Drake", "stats": {}}],
        "seats": [{"seatId": "s1", "pcId": "pc_drake"}],
    }
    run_state = {
        "meta": {"campaignId": "camp_dragon-gate", "schemaVersion": "0.1"},
        "activeScenario": {"scenarioId": "dragon-gate"},
        "worldState": {"basePins": [], "overlay": {}},
        "party": [{"id": "pc_drake", "name": "Drake", "stats": {}}],
        "sessionLog": [],
    }
    manifest = ArtifactManifest(
        artifact_format_version="1.0",
        package_kind="artifact-package",
        domain_type="prepared-session",
        schema_version="0.1",
        id="dragon-gate.prepared-session",
        title="dragon-gate prepared session",
        stage=PackageStage(produced_by="prepare", handoff_to="run"),
        primary_member_id=session_member_id,
        created_at=datetime(2026, 6, 28, tzinfo=timezone.utc),
        source={"type": "prepare-world-stage", "groupId": "100", "sessionId": "session_dragon"},
        capabilities={},
        dependencies=[],
    )
    spec = ArtifactPackageSpec(
        manifest=manifest,
        members=[
            package_member(session_member_id, "session-public", "content/session-public.json"),
            package_member(scenario_member_id, "scenario", "content/scenario.json"),
            package_member(run_public_member_id, "run-public", "runtime/initial-public.json"),
            package_member(
                run_gm_member_id,
                "run-gm",
                "runtime/initial-gm.json",
                visibility="gm",
            ),
            package_member(
                "validation.prepared-session",
                "validation-report",
                "audit/validation-prepared-session.json",
                visibility="audit",
                read_priority="audit-only",
            ),
            package_member(
                "session.private-seat-s1",
                "session-seat-private",
                "private/session-seat-s1.json",
                visibility="seat",
                read_priority="on-demand",
            ),
        ],
        ai_index={
            "readProfiles": {
                "run": {
                    "readFirst": [
                        session_member_id,
                        scenario_member_id,
                        run_public_member_id,
                        run_gm_member_id,
                    ],
                    "readOnDemand": [],
                }
            }
        },
        visibility=VisibilityPolicy(
            default="deny",
            rules=[
                VisibilityRule(member=session_member_id, audience="group"),
                VisibilityRule(member=scenario_member_id, audience="group"),
                VisibilityRule(member=run_public_member_id, audience="group"),
                VisibilityRule(member=run_gm_member_id, audience="group"),
                VisibilityRule(member=run_gm_member_id, audience="gm"),
                VisibilityRule(member="validation.prepared-session", audience="group"),
                VisibilityRule(member="validation.prepared-session", audience="audit"),
                VisibilityRule(member="session.private-seat-s1", audience="seat", seat_id="s1"),
            ],
        ),
        provenance={"producingStage": "prepare"},
        member_contents={
            session_member_id: session_doc,
            scenario_member_id: scenario_doc,
            run_public_member_id: run_state,
            run_gm_member_id: run_state,
            "validation.prepared-session": {"status": "valid"},
            "session.private-seat-s1": {"secret": "PRIVATE_SEAT_SENTINEL"},
        },
    )
    written = ArtifactPackageWriter(path.parent).write(spec, file_name=path.name)
    return written.path, manifest.to_json_dict()


def tamper_zip_member(path: Path, member_name: str, payload: bytes) -> None:
    temp_path = path.with_suffix(path.suffix + ".tmp")
    with ZipFile(path, "r") as source, ZipFile(
        temp_path,
        "w",
        compression=ZIP_DEFLATED,
    ) as target:
        for item in source.infolist():
            data = payload if item.filename == member_name else source.read(item.filename)
            target.writestr(item, data)
    temp_path.replace(path)


def write_large_prepared_bundle(path: Path) -> Path:
    manifest = {
        "bundleType": PREPARED_TO_RUN.bundle_type,
        "schemaVersion": "0.1",
        "scenarioId": "dragon-gate",
        "producedBy": PREPARED_TO_RUN.produced_by,
        "handoffTo": PREPARED_TO_RUN.handoff_to,
        "primary": {
            "role": PREPARED_TO_RUN.primary_role,
            "file": "dragon-gate.session.json",
        },
        "carriedScenario": {"file": "dragon-gate.scn.json"},
        "liveSave": {"file": "dragon-gate.run.json"},
    }
    scenario_doc = {
        "meta": {"scenarioId": "dragon-gate", "schemaVersion": "0.1"},
        "scenes": [{"id": "scene_gate", "title": "Storm Gate"}],
    }
    session_doc = {
        "meta": {"scenarioId": "dragon-gate", "schemaVersion": "0.1"},
        "playerCharacters": [
            {
                "id": "pc_drake",
                "name": "Drake",
                "bio": "VERY_LARGE_SESSION_EXTENSION_SENTINEL" * 20,
            }
        ],
        "seats": [{"seatId": "s1", "pcId": "pc_drake"}],
        "contentExtensions": {
            "long": "VERY_LARGE_SESSION_EXTENSION_SENTINEL" * 20,
        },
    }
    run_state = {
        "meta": {"campaignId": "camp_dragon-gate", "schemaVersion": "0.1"},
        "activeScenario": {"scenarioId": "dragon-gate"},
        "worldState": {
            "overlay": {
                "long": "VERY_LARGE_LIVE_SAVE_LOG_SENTINEL" * 20,
            }
        },
        "sessionLog": [
            {"recap": f"VERY_LARGE_LIVE_SAVE_LOG_SENTINEL {index}"}
            for index in range(30)
        ],
    }
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("dragon-gate.scn.json", json.dumps(scenario_doc))
        archive.writestr("dragon-gate.session.json", json.dumps(session_doc))
        archive.writestr("dragon-gate.run.json", json.dumps(run_state))
    return path


def add_prepared_artifact(engine, path: Path, source: dict | None = None) -> str:
    with session_scope(engine) as session:
        return add_artifact(
            session,
            ArtifactRecord(
                id="art_prepared",
                kind=PREPARED_TO_RUN.kind,
                project_id=None,
                path=str(path),
                sha256="2" * 64,
                size_bytes=path.stat().st_size,
                schema_name=None,
                validation_status="valid",
                validation_report=None,
                bundle_status="valid",
                bundle_manifest={
                    "bundleType": PREPARED_TO_RUN.bundle_type,
                    "producedBy": PREPARED_TO_RUN.produced_by,
                    "handoffTo": PREPARED_TO_RUN.handoff_to,
                    "primary": {
                        "role": PREPARED_TO_RUN.primary_role,
                        "file": "dragon-gate.session.json",
                    },
                    "liveSave": {"file": "dragon-gate.run.json"},
                },
                source=source or {"type": "test"},
            ),
        ).id


def add_prepared_package_artifact(
    engine,
    path: Path,
    manifest: dict,
    source: dict | None = None,
) -> str:
    effective_source = (
        source
        if source is not None
        else {"type": "prepare-world-stage", "groupId": "100"}
    )
    with session_scope(engine) as session:
        return add_artifact(
            session,
            ArtifactRecord(
                id="art_prepared_package",
                kind="artifact-package",
                project_id=None,
                path=str(path),
                sha256="3" * 64,
                size_bytes=path.stat().st_size,
                schema_name=None,
                validation_status="valid",
                validation_report=None,
                bundle_status="not-bundle",
                bundle_manifest=None,
                package_format_version=manifest["artifactFormatVersion"],
                package_kind=manifest["packageKind"],
                domain_type=manifest["domainType"],
                stage_produced_by=manifest["stage"]["producedBy"],
                stage_handoff_to=manifest["stage"]["handoffTo"],
                primary_member_id=manifest["primaryMemberId"],
                manifest=manifest,
                group_id=effective_source.get("groupId"),
                owner_user_id=effective_source.get("ownerUserId")
                or effective_source.get("userId"),
                source=effective_source,
            ),
        ).id


def test_select_prepared_bundle_hides_v1_package_without_visibility_source(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'run-tools.db'}")
    create_tables(engine)
    prepared_path, manifest = write_prepared_session_package(
        tmp_path / "dragon-gate.artifact-package.zip"
    )
    prepared_id = add_prepared_package_artifact(
        engine,
        prepared_path,
        manifest,
        source={},
    )
    workspace = {"_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"}}

    result = RunStageTools(engine).select_prepared_bundle(
        {"artifactId": prepared_id},
        workspace,
    )

    assert result == {
        "ok": False,
        "reason": "artifact_not_found",
        "artifactId": prepared_id,
    }
    assert "runWorkspace" not in workspace


def test_select_prepared_bundle_hides_stage_artifact_from_other_group(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'run-tools.db'}")
    create_tables(engine)
    prepared_path = write_prepared_bundle(tmp_path / "dragon-gate.prepared-bundle.zip")
    prepared_id = add_prepared_artifact(
        engine,
        prepared_path,
        source={
            "type": "prepare-world-stage",
            "sourceArtifactId": "art_scenario",
            "draftId": "draft_other",
            "groupId": "999",
            "userId": "900",
        },
    )
    workspace = {"_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"}}

    result = RunStageTools(engine).select_prepared_bundle(
        {"artifactId": prepared_id},
        workspace,
    )

    assert result == {
        "ok": False,
        "reason": "artifact_not_found",
        "artifactId": prepared_id,
    }
    assert "runWorkspace" not in workspace


def test_start_run_from_prepared_bundle_registers_initial_run_and_binding(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'run-start.db'}")
    create_tables(engine)
    prepared_path = write_prepared_bundle(tmp_path / "dragon-gate.prepared-bundle.zip")
    prepared_id = add_prepared_artifact(engine, prepared_path)
    workspace = {
        "_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"},
        "runWorkspace": {
            "sourcePreparedBundle": {
                "artifactId": prepared_id,
                "path": str(prepared_path),
            }
        },
    }

    result = RunStageTools(
        engine,
        artifact_root=tmp_path / "artifacts",
    ).start_run_from_prepared_bundle({}, workspace)

    assert result["ok"] is True
    assert result["preparedBundleArtifactId"] == prepared_id
    assert workspace["runWorkspace"]["activeRun"]["runId"] == result["runId"]
    with session_scope(engine) as session:
        table = get_table(session, result["tableId"])
        run = get_run(session, result["runId"])
        binding = get_napcat_binding_by_group(session, "100")
        current_artifact = session.get(ArtifactRecord, run.current_run_artifact_id)
        stored = {
            "preparedBundleArtifactId": table.prepared_bundle_artifact_id,
            "bindingTableId": binding.table_id,
            "bindingRunId": binding.run_id,
            "currentArtifactKind": current_artifact.kind,
            "currentArtifactPath": current_artifact.path,
        }
    assert stored["preparedBundleArtifactId"] == prepared_id
    assert stored["bindingTableId"] == result["tableId"]
    assert stored["bindingRunId"] == result["runId"]
    assert stored["currentArtifactKind"] == "artifact-package"
    run_state = load_run_state(stored["currentArtifactPath"])
    assert run_state["party"][0]["seatId"] == "s1"


def test_start_run_from_prepared_package_resolves_renamed_members_from_capabilities(
    tmp_path,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'run-start.db'}")
    create_tables(engine)
    prepared_path, manifest = write_prepared_session_package(
        tmp_path / "dragon-gate-renamed.artifact-package.zip",
        member_ids={
            "session": "session.renamed",
            "scenario": "scenario.renamed",
            "run_public": "run.renamed-public",
            "run_gm": "run.renamed-gm",
        },
    )
    prepared_id = add_prepared_package_artifact(engine, prepared_path, manifest)
    workspace = {
        "_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"},
        "runWorkspace": {
            "sourcePreparedBundle": {
                "artifactId": prepared_id,
                "path": str(prepared_path),
            }
        },
    }

    result = RunStageTools(
        engine,
        artifact_root=tmp_path / "artifacts",
    ).start_run_from_prepared_bundle({}, workspace)

    assert result["ok"] is True
    assert result["preparedBundleArtifactId"] == prepared_id
    assert "activeRun" in workspace["runWorkspace"]
    with session_scope(engine) as session:
        assert get_napcat_binding_by_group(session, "100") is not None
        assert session.query(ArtifactRecord).filter_by(domain_type="run-state").count() == 1


def test_start_run_from_prepared_package_returns_structured_error_for_unreadable_payload(
    tmp_path,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'run-start.db'}")
    create_tables(engine)
    prepared_path, manifest = write_prepared_session_package(
        tmp_path / "dragon-gate-corrupt.artifact-package.zip"
    )
    tamper_zip_member(
        prepared_path,
        "runtime/initial-gm.json",
        b'{"meta": {"campaignId": "broken"}',
    )
    prepared_id = add_prepared_package_artifact(engine, prepared_path, manifest)
    workspace = {
        "_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"},
        "runWorkspace": {
            "sourcePreparedBundle": {
                "artifactId": prepared_id,
                "path": str(prepared_path),
            }
        },
    }

    result = RunStageTools(
        engine,
        artifact_root=tmp_path / "artifacts",
    ).start_run_from_prepared_bundle({}, workspace)

    assert result["ok"] is False
    assert result["reason"] in {"invalid_prepared_bundle", "unreadable_prepared_bundle"}
    assert result["artifactId"] == prepared_id
    assert "activeRun" not in workspace["runWorkspace"]
    with session_scope(engine) as session:
        assert get_napcat_binding_by_group(session, "100") is None
        assert session.query(ArtifactRecord).filter_by(domain_type="run-state").count() == 0


def test_start_run_from_prepared_bundle_hides_stage_artifact_from_other_group(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'run-start.db'}")
    create_tables(engine)
    prepared_path = write_prepared_bundle(tmp_path / "dragon-gate.prepared-bundle.zip")
    prepared_id = add_prepared_artifact(
        engine,
        prepared_path,
        source={
            "type": "prepare-world-stage",
            "sourceArtifactId": "art_scenario",
            "draftId": "draft_other",
            "groupId": "999",
            "userId": "900",
        },
    )
    workspace = {
        "_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"},
        "runWorkspace": {
            "sourcePreparedBundle": {
                "artifactId": prepared_id,
                "path": str(prepared_path),
            }
        },
    }

    result = RunStageTools(
        engine,
        artifact_root=tmp_path / "artifacts",
    ).start_run_from_prepared_bundle({}, workspace)

    assert result == {
        "ok": False,
        "reason": "artifact_not_found",
        "artifactId": prepared_id,
    }
    assert "activeRun" not in workspace["runWorkspace"]


def test_start_run_from_prepared_bundle_imports_prepare_seat_bindings(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'run-start.db'}")
    create_tables(engine)
    prepared_path = write_prepared_bundle(tmp_path / "dragon-gate.prepared-bundle.zip")
    prepared_id = add_prepared_artifact(engine, prepared_path)
    with session_scope(engine) as session:
        artifact = session.get(ArtifactRecord, prepared_id)
        artifact.source = {
            "type": "prepare-world-stage",
            "prepareSeatBindings": {"200": "s1"},
        }
    workspace = {
        "_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"},
        "runWorkspace": {
            "sourcePreparedBundle": {
                "artifactId": prepared_id,
                "path": str(prepared_path),
            }
        },
    }

    result = RunStageTools(
        engine,
        artifact_root=tmp_path / "artifacts",
    ).start_run_from_prepared_bundle({}, workspace)

    assert result["ok"] is True
    with session_scope(engine) as session:
        binding = get_seat_binding_for_run_user(
            session,
            platform="napcat",
            table_id=result["tableId"],
            run_id=result["runId"],
            user_id="200",
        )
        assert binding is not None
        assert binding.group_id == "100"
        assert binding.seat_key == "s1"


def test_start_run_from_prepared_bundle_rejects_missing_group_context(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'run-start.db'}")
    create_tables(engine)
    tools = RunStageTools(engine, artifact_root=tmp_path / "artifacts")
    workspace = {"runWorkspace": {"sourcePreparedBundle": {"artifactId": "art_prepared"}}}

    result = tools.start_run_from_prepared_bundle({}, workspace)

    assert result == {"ok": False, "reason": "missing_group_context"}


def test_start_run_from_prepared_bundle_rejects_missing_source_without_mutation(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'run-start.db'}")
    create_tables(engine)
    tools = RunStageTools(engine, artifact_root=tmp_path / "artifacts")
    workspace = {"_runtimeContext": {"scope": "group", "groupId": "100"}}

    result = tools.start_run_from_prepared_bundle({}, workspace)

    assert result == {"ok": False, "reason": "missing_prepared_bundle"}
    assert "runWorkspace" not in workspace
