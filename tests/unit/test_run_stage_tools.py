import json
from datetime import UTC, datetime
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from tests.support.packages import (
    write_v2_prepared_session_package,
    write_v2_scenario_package,
)
from trpg_service.artifact_packages import ArtifactPackageReader
from trpg_service.runners.run_context import load_run_state
from trpg_service.stage_sessions.run_tools import RunStageTools
from trpg_service.storage.artifact_repository import artifact_abs_path
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import (
    add_artifact,
    create_run,
    create_table,
    get_napcat_binding_by_group,
    get_run,
    get_seat_binding_for_run_user,
    get_table,
    upsert_napcat_binding,
)


def test_select_prepared_bundle_validates_contract_and_updates_workspace(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'run-tools.db'}")
    create_tables(engine)
    prepared_path, manifest = write_prepared_session_package(
        tmp_path / "dragon-gate.artifact-package.zip"
    )
    manifest["source"]["sessionId"] = "session_dragon_table"
    artifact_id = add_prepared_package_artifact(
        engine,
        prepared_path,
        manifest,
        source={"type": "imported-local"},
    )

    workspace = {}
    result = RunStageTools(engine).select_prepared_bundle(
        {"artifactId": artifact_id},
        workspace,
    )

    assert result["ok"] is True
    assert result["sourcePreparedBundle"] == {
        "artifactId": artifact_id,
        "sessionId": "session_dragon_table",
    }
    assert {
        key: value
        for key, value in workspace["runWorkspace"]["sourcePreparedBundle"].items()
        if key != "path"
    } == result["sourcePreparedBundle"]
    assert workspace["runWorkspace"]["sourcePreparedBundle"]["path"] == str(
        prepared_path
    )


def test_select_prepared_bundle_rejects_wrong_contract(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'run-tools-invalid.db'}")
    create_tables(engine)
    scenario_path = write_v2_scenario_package(tmp_path / "scenario-package")
    scenario_manifest = ArtifactPackageReader(scenario_path).manifest().to_json_dict()
    with session_scope(engine) as session:
        artifact = add_artifact(
            session,
            ArtifactRecord(
                id="art_wrong",
                kind="artifact-package",
                project_id=None,
                path=str(scenario_path),
                sha256="1" * 64,
                size_bytes=scenario_path.stat().st_size,
                validation_status="skipped",
                validation_report=None,
                package_format_version=scenario_manifest["artifactFormatVersion"],
                package_kind=scenario_manifest["packageKind"],
                domain_type=scenario_manifest["domainType"],
                stage_produced_by=scenario_manifest["stage"]["producedBy"],
                stage_handoff_to=scenario_manifest["stage"]["handoffTo"],
                primary_member_id=scenario_manifest["primaryMemberId"],
                manifest=scenario_manifest,
                source={"type": "imported-local"},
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
        "kind": "artifact-package",
    }
    assert workspace == {}


def test_read_prepared_package_context_uses_package_contract_and_omits_private_seat_data(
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
    assert result["preparedBundleContext"]["session"]["meta"]["scenarioId"] == "scenario.test"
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
    assert result["preparedBundleContext"]["session"]["meta"]["scenarioId"] == "scenario.test"
    assert workspace["runWorkspace"]["preparedBundleContext"]["liveSave"]["meta"][
        "campaignId"
    ] == "camp_dragon-gate"
    assert workspace["runWorkspace"]["preparedBundleContext"]["scenario"]["meta"][
        "scenarioId"
    ] == "scenario.test"


def test_read_prepared_bundle_context_loads_session_and_live_save(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'run-context.db'}")
    create_tables(engine)
    prepared_path, manifest = write_prepared_session_package(
        tmp_path / "dragon-gate.artifact-package.zip"
    )
    prepared_id = add_prepared_package_artifact(
        engine,
        prepared_path,
        manifest,
        source={"type": "imported-local"},
    )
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
    assert result["preparedBundleContext"]["manifest"]["domainType"] == "prepared-session"
    assert result["preparedBundleContext"]["session"]["meta"]["scenarioId"] == "scenario.test"
    assert result["preparedBundleContext"]["session"]["seats"] == []
    assert result["preparedBundleContext"]["liveSave"]["activeScenario"] == {
        "scenarioId": "dragon-gate"
    }
    assert "scenario" not in result["preparedBundleContext"]
    assert workspace["runWorkspace"]["preparedBundleContext"]["scenario"]["scenes"] == [
        {"id": "scene.gate", "name": "Obsidian Gate"},
    ]

    slice_result = RunStageTools(engine).read_relevant_scenario_slice(
        {"ids": ["scene.gate"]},
        workspace,
    )

    assert slice_result == {
        "ok": True,
        "slice": {
            "scenarioId": "scenario.test",
            "requestedIds": ["scene.gate"],
            "items": [{"id": "scene.gate", "name": "Obsidian Gate"}],
        },
    }


def test_read_prepared_bundle_context_bounds_model_visible_session_and_live_save(
    tmp_path,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'run-context.db'}")
    create_tables(engine)
    large_run_state = {
        "meta": {"campaignId": "camp_dragon-gate", "schemaVersion": "0.1"},
        "activeScenario": {"scenarioId": "dragon-gate"},
        "worldState": {
            "overlay": {
                "long": "VERY_LARGE_LIVE_SAVE_LOG_SENTINEL" * 20,
            }
        },
        "sessionLog": [
            {"seq": index, "recap": f"VERY_LARGE_LIVE_SAVE_LOG_SENTINEL {index}"}
            for index in range(30)
        ],
    }
    prepared_path, manifest = write_prepared_session_package(
        tmp_path / "large.artifact-package.zip",
        run_state=large_run_state,
    )
    prepared_id = add_prepared_package_artifact(
        engine,
        prepared_path,
        manifest,
        source={"type": "imported-local"},
    )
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
    assert model_context["manifest"]["domainType"] == "prepared-session"
    assert model_context["session"]["meta"]["scenarioId"] == "scenario.test"
    assert model_context["session"]["seatCount"] == 0
    assert model_context["session"]["playerCharacterCount"] == 0
    assert model_context["liveSave"]["activeScenario"] == {"scenarioId": "dragon-gate"}
    assert model_context["liveSave"]["sessionLogCount"] == 30
    assert model_context["truncated"] is True
    assert "session.playerCharacters" in model_context["omittedKeys"]
    assert "liveSave.sessionLog" in model_context["omittedKeys"]
    assert "VERY_LARGE_LIVE_SAVE_LOG_SENTINEL" not in json.dumps(
        model_context,
        ensure_ascii=False,
    )
    assert "VERY_LARGE_LIVE_SAVE_LOG_SENTINEL" in json.dumps(
        internal_context,
        ensure_ascii=False,
    )


def test_read_prepared_bundle_context_hides_stage_artifact_from_other_group(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'run-context.db'}")
    create_tables(engine)
    prepared_path, manifest = write_prepared_session_package(
        tmp_path / "dragon-gate.artifact-package.zip"
    )
    prepared_id = add_prepared_package_artifact(
        engine,
        prepared_path,
        manifest,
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


def write_prepared_session_package(
    path: Path,
    *,
    member_ids: dict[str, str] | None = None,
    run_state: dict | None = None,
) -> tuple[Path, dict]:
    run_state = run_state or {
        "meta": {"campaignId": "camp_dragon-gate", "schemaVersion": "0.1"},
        "activeScenario": {"scenarioId": "dragon-gate"},
        "worldState": {"basePins": [], "overlay": {}},
        "party": [{"id": "pc_drake", "name": "Drake", "stats": {}, "seatId": "s1"}],
        "sessionLog": [],
    }
    written_path = write_v2_prepared_session_package(
        path.parent / path.stem,
        member_ids=member_ids,
        private_seats={"s1": {"secret": "PRIVATE_SEAT_SENTINEL"}},
        run_state=run_state,
    )
    manifest = ArtifactPackageReader(written_path).manifest().to_json_dict()
    return written_path, manifest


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


def add_prepared_package_artifact(
    engine,
    path: Path,
    manifest: dict,
    source: dict | None = None,
    *,
    artifact_id: str = "art_prepared_package",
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
                id=artifact_id,
                kind="artifact-package",
                project_id=None,
                path=str(path),
                sha256="3" * 64,
                size_bytes=path.stat().st_size,
                validation_status="valid",
                validation_report=None,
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


def get_artifact_by_id(session, artifact_id: str) -> ArtifactRecord:
    artifact = session.get(ArtifactRecord, artifact_id)
    assert artifact is not None
    return artifact


def minimal_campaign_wrapup(campaign_id: str = "camp_dragon-gate") -> dict:
    return {
        "meta": {
            "campaignId": campaign_id,
            "schemaVersion": "0.1",
            "backgroundStack": [],
        },
        "worldState": {"basePins": [], "overlay": {}},
        "party": [{"id": "pc_1", "name": "灰羽", "stats": {}}],
        "scenarioLog": [
            {
                "scenarioId": "dragon-gate",
                "status": "played",
                "recap": "首局收官。",
            }
        ],
        "standingConfig": {"safety": {"stopSignal": "暂停"}},
    }


def started_run_workspace(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'run-wrap.db'}")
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
    artifact_root = tmp_path / "artifacts"
    tools = RunStageTools(engine, artifact_root=artifact_root)
    start_result = tools.start_run_from_prepared_bundle({}, workspace)
    assert start_result["ok"] is True
    return engine, tools, workspace, artifact_root


class RecordingCampValidationBridge:
    def __init__(self, ok: bool = True, stdout: str = "", stderr: str = ""):
        self.ok = ok
        self.stdout = stdout
        self.stderr = stderr
        self.calls: list[str] = []

    def validate_json_payload(self, payload: dict, schema: str) -> dict:
        self.calls.append(schema)
        return {
            "ok": self.ok,
            "schema": schema,
            "returncode": 0 if self.ok else 1,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "command": ["fake-validate"],
        }


def test_seal_campaign_wrapup_rejects_source_schema_violations(tmp_path):
    engine, tools, workspace, artifact_root = started_run_workspace(tmp_path)
    bridge = RecordingCampValidationBridge(ok=False, stdout="additionalProperties violation")
    tools.validation_bridge = bridge

    camp = minimal_campaign_wrapup()
    camp["extraTopLevel"] = {}  # 本地结构校验抓不住,真实 schema 才抓得住的一类错误

    result = tools.seal_campaign_wrapup({"camp": camp, "confirmNote": "ok"}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "camp_validation_failed"
    assert bridge.calls == ["campaign"]
    assert any(
        "schema" in str(error.get("message", "")) for error in result["errors"]
    ), result["errors"]


def test_seal_campaign_wrapup_records_source_schema_check_on_pass(tmp_path):
    engine, tools, workspace, artifact_root = started_run_workspace(tmp_path)
    bridge = RecordingCampValidationBridge(ok=True)
    tools.validation_bridge = bridge

    result = tools.seal_campaign_wrapup(
        {"camp": minimal_campaign_wrapup(), "confirmNote": "桌面确认收官。"},
        workspace,
    )

    assert result["ok"] is True
    assert bridge.calls == ["campaign"]


def test_seal_campaign_wrapup_writes_and_registers_camp_package(tmp_path):
    engine, tools, workspace, artifact_root = started_run_workspace(tmp_path)

    result = tools.seal_campaign_wrapup(
        {"camp": minimal_campaign_wrapup(), "confirmNote": "桌面确认收官。"},
        workspace,
    )

    assert result["ok"] is True
    assert result["campVersionChain"] == [result["artifactId"]]
    with session_scope(engine) as session:
        active_run = workspace["runWorkspace"]["activeRun"]
        record = session.get(ArtifactRecord, result["artifactId"])
        run = get_run(session, active_run["runId"])
        table = get_table(session, active_run["tableId"])
        current_run_artifact_id = run.current_run_artifact_id
        record_snapshot = {
            "kind": record.kind,
            "domainType": record.domain_type,
            "stageProducedBy": record.stage_produced_by,
            "stageHandoffTo": record.stage_handoff_to,
            "source": record.source,
            "path": record.path,
            "runStatus": run.status,
            "tableStatus": table.status,
            "currentRunArtifactId": current_run_artifact_id,
        }
    assert record_snapshot["kind"] == "artifact-package"
    assert record_snapshot["domainType"] == "campaign"
    assert record_snapshot["stageProducedBy"] == "run"
    assert record_snapshot["stageHandoffTo"] == "build"
    assert record_snapshot["source"]["type"] == "run-world-stage"
    assert record_snapshot["source"]["groupId"] == "100"
    assert record_snapshot["source"]["runArchiveRef"] == record_snapshot[
        "currentRunArtifactId"
    ]
    assert record_snapshot["runStatus"] == "concluded"
    assert record_snapshot["tableStatus"] == "concluded"

    reader = ArtifactPackageReader(artifact_root / record_snapshot["path"])
    manifest = reader.manifest().to_json_dict()
    members = {member.id: member for member in reader.all_members()}
    assert manifest["domainType"] == "campaign"
    assert manifest["stage"] == {"producedBy": "run", "handoffTo": "build"}
    assert manifest["primaryMemberId"] == "campaign.main"
    assert manifest["source"]["runArchiveRef"] == record_snapshot["currentRunArtifactId"]
    assert {member.role for member in members.values()} >= {
        "campaign",
        "provenance",
        "validation-report",
    }


def test_seal_campaign_wrapup_requires_confirm_and_valid_schema(tmp_path):
    _engine, tools, workspace, _artifact_root = started_run_workspace(tmp_path)

    missing_confirm = tools.seal_campaign_wrapup(
        {"camp": minimal_campaign_wrapup()},
        workspace,
    )
    bad_campaign = dict(minimal_campaign_wrapup())
    bad_campaign.pop("party")
    invalid = tools.seal_campaign_wrapup(
        {"camp": bad_campaign, "confirmNote": "ok"},
        workspace,
    )

    assert missing_confirm == {"ok": False, "reason": "missing_confirm_note"}
    assert invalid["ok"] is False
    assert invalid["reason"] == "camp_validation_failed"
    assert invalid["errors"]


def test_seal_campaign_wrapup_chains_previous_camp(tmp_path):
    engine, tools, workspace, _artifact_root = started_run_workspace(tmp_path)

    first = tools.seal_campaign_wrapup(
        {"camp": minimal_campaign_wrapup(), "confirmNote": "ok"},
        workspace,
    )
    second = tools.seal_campaign_wrapup(
        {"camp": minimal_campaign_wrapup(), "confirmNote": "ok"},
        workspace,
    )

    assert first["ok"] is True
    assert second["ok"] is True
    assert second["campVersionChain"] == [first["artifactId"], second["artifactId"]]
    with session_scope(engine) as session:
        record = session.get(ArtifactRecord, second["artifactId"])
        assert record.source["sourceArtifactId"] == first["artifactId"]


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
    prepared_path, manifest = write_prepared_session_package(
        tmp_path / "dragon-gate.artifact-package.zip"
    )
    prepared_id = add_prepared_package_artifact(
        engine,
        prepared_path,
        manifest,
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


def test_select_prepared_bundle_defaults_to_latest_visible_candidate(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'run-tools.db'}")
    create_tables(engine)
    old_path, old_manifest = write_prepared_session_package(
        tmp_path / "old-table.artifact-package.zip"
    )
    old_manifest["source"]["sessionId"] = "session_old_table"
    new_path, new_manifest = write_prepared_session_package(
        tmp_path / "new-table.artifact-package.zip"
    )
    new_manifest["source"]["sessionId"] = "session_new_table"
    old_artifact_id = add_prepared_package_artifact(
        engine,
        old_path,
        old_manifest,
        source={"type": "prepare-world-stage", "groupId": "100"},
        artifact_id="art_prepared_old",
    )
    new_artifact_id = add_prepared_package_artifact(
        engine,
        new_path,
        new_manifest,
        source={"type": "prepare-world-stage", "groupId": "100"},
        artifact_id="art_prepared_new",
    )
    with session_scope(engine) as session:
        session.get(ArtifactRecord, old_artifact_id).created_at = datetime(
            2026,
            6,
            28,
            12,
            0,
            tzinfo=UTC,
        )
        session.get(ArtifactRecord, new_artifact_id).created_at = datetime(
            2026,
            6,
            28,
            12,
            1,
            tzinfo=UTC,
        )
    workspace = {"_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"}}

    result = RunStageTools(engine).select_prepared_bundle({}, workspace)

    assert result["ok"] is True
    assert result["sourcePreparedBundle"] == {
        "artifactId": new_artifact_id,
        "sessionId": "session_new_table",
    }
    assert workspace["runWorkspace"]["sourcePreparedBundle"]["path"] == str(new_path)


def test_select_prepared_bundle_without_candidate_returns_no_candidate_bundle(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'run-tools.db'}")
    create_tables(engine)
    prepared_path, manifest = write_prepared_session_package(
        tmp_path / "other-group.artifact-package.zip"
    )
    add_prepared_package_artifact(
        engine,
        prepared_path,
        manifest,
        source={"type": "prepare-world-stage", "groupId": "999", "userId": "900"},
    )
    workspace = {"_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"}}

    result = RunStageTools(engine).select_prepared_bundle({}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "no_candidate_bundle"
    assert "hint" in result
    assert "runWorkspace" not in workspace


def test_start_run_from_prepared_bundle_registers_initial_run_and_binding(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'run-start.db'}")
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
            "currentArtifactAbsPath": artifact_abs_path(
                current_artifact,
                tmp_path / "artifacts",
            ),
        }
    assert stored["preparedBundleArtifactId"] == prepared_id
    assert stored["bindingTableId"] == result["tableId"]
    assert stored["bindingRunId"] == result["runId"]
    assert stored["currentArtifactKind"] == "artifact-package"
    run_state = load_run_state(stored["currentArtifactAbsPath"])
    assert run_state["party"][0]["seatId"] == "s1"


def test_start_run_from_prepared_bundle_rejects_active_group_run_without_replace(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'run-active-guard.db'}")
    create_tables(engine)
    active_path, active_manifest = write_prepared_session_package(
        tmp_path / "active-table.artifact-package.zip"
    )
    next_path, next_manifest = write_prepared_session_package(
        tmp_path / "next-table.artifact-package.zip"
    )
    active_prepared_id = add_prepared_package_artifact(
        engine,
        active_path,
        active_manifest,
        artifact_id="art_active_prepared",
    )
    next_prepared_id = add_prepared_package_artifact(
        engine,
        next_path,
        next_manifest,
        artifact_id="art_next_prepared",
    )
    with session_scope(engine) as session:
        table = create_table(
            session,
            name="Existing table",
            prepared_bundle_artifact_id=active_prepared_id,
        )
        current_artifact = get_artifact_by_id(session, active_prepared_id)
        run = create_run(
            session,
            table_id=table.id,
            current_run_artifact_id=current_artifact.id,
        )
        upsert_napcat_binding(session, group_id="100", table_id=table.id, run_id=run.id)
        active_run_id = run.id
        active_table_id = table.id
    workspace = {
        "_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"},
        "runWorkspace": {
            "sourcePreparedBundle": {
                "artifactId": next_prepared_id,
                "path": str(next_path),
            }
        },
    }

    result = RunStageTools(
        engine,
        artifact_root=tmp_path / "artifacts",
    ).start_run_from_prepared_bundle({}, workspace)

    assert result == {
        "ok": False,
        "reason": "run_already_active",
        "activeRunId": active_run_id,
        "activeTableId": active_table_id,
        "hint": "Pass replaceActive only after the table explicitly confirms switching runs.",
    }
    assert "activeRun" not in workspace["runWorkspace"]
    with session_scope(engine) as session:
        binding = get_napcat_binding_by_group(session, "100")
        assert binding.run_id == active_run_id


def test_start_run_from_prepared_bundle_replace_active_overwrites_binding(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'run-active-replace.db'}")
    create_tables(engine)
    active_path, active_manifest = write_prepared_session_package(
        tmp_path / "active-table.artifact-package.zip"
    )
    next_path, next_manifest = write_prepared_session_package(
        tmp_path / "next-table.artifact-package.zip"
    )
    active_prepared_id = add_prepared_package_artifact(
        engine,
        active_path,
        active_manifest,
        artifact_id="art_active_prepared",
    )
    next_prepared_id = add_prepared_package_artifact(
        engine,
        next_path,
        next_manifest,
        artifact_id="art_next_prepared",
    )
    with session_scope(engine) as session:
        table = create_table(
            session,
            name="Existing table",
            prepared_bundle_artifact_id=active_prepared_id,
        )
        run = create_run(
            session,
            table_id=table.id,
            current_run_artifact_id=active_prepared_id,
        )
        upsert_napcat_binding(session, group_id="100", table_id=table.id, run_id=run.id)
        old_run_id = run.id
    workspace = {
        "_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"},
        "runWorkspace": {
            "sourcePreparedBundle": {
                "artifactId": next_prepared_id,
                "path": str(next_path),
            }
        },
    }

    result = RunStageTools(
        engine,
        artifact_root=tmp_path / "artifacts",
    ).start_run_from_prepared_bundle({"replaceActive": True}, workspace)

    assert result["ok"] is True
    assert result["runId"] != old_run_id
    assert result["preparedBundleArtifactId"] == next_prepared_id
    with session_scope(engine) as session:
        binding = get_napcat_binding_by_group(session, "100")
        assert binding.run_id == result["runId"]


def test_start_run_from_prepared_bundle_allows_concluded_bound_run(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'run-concluded-guard.db'}")
    create_tables(engine)
    concluded_path, concluded_manifest = write_prepared_session_package(
        tmp_path / "concluded-table.artifact-package.zip"
    )
    next_path, next_manifest = write_prepared_session_package(
        tmp_path / "next-table.artifact-package.zip"
    )
    concluded_prepared_id = add_prepared_package_artifact(
        engine,
        concluded_path,
        concluded_manifest,
        artifact_id="art_concluded_prepared",
    )
    next_prepared_id = add_prepared_package_artifact(
        engine,
        next_path,
        next_manifest,
        artifact_id="art_next_prepared",
    )
    with session_scope(engine) as session:
        table = create_table(
            session,
            name="Concluded table",
            prepared_bundle_artifact_id=concluded_prepared_id,
        )
        run = create_run(
            session,
            table_id=table.id,
            current_run_artifact_id=concluded_prepared_id,
        )
        run.status = "concluded"
        table.status = "concluded"
        upsert_napcat_binding(session, group_id="100", table_id=table.id, run_id=run.id)
        old_run_id = run.id
    workspace = {
        "_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"},
        "runWorkspace": {
            "sourcePreparedBundle": {
                "artifactId": next_prepared_id,
                "path": str(next_path),
            }
        },
    }

    result = RunStageTools(
        engine,
        artifact_root=tmp_path / "artifacts",
    ).start_run_from_prepared_bundle({}, workspace)

    assert result["ok"] is True
    assert result["runId"] != old_run_id
    assert result["preparedBundleArtifactId"] == next_prepared_id
    with session_scope(engine) as session:
        binding = get_napcat_binding_by_group(session, "100")
        assert binding.run_id == result["runId"]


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
    prepared_path, manifest = write_prepared_session_package(
        tmp_path / "dragon-gate.artifact-package.zip"
    )
    prepared_id = add_prepared_package_artifact(
        engine,
        prepared_path,
        manifest,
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
    prepared_path, manifest = write_prepared_session_package(
        tmp_path / "dragon-gate.artifact-package.zip"
    )
    prepared_id = add_prepared_package_artifact(
        engine,
        prepared_path,
        manifest,
        source={
            "type": "prepare-world-stage",
            "groupId": "100",
            "prepareSeatBindings": {"200": "s1"},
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
