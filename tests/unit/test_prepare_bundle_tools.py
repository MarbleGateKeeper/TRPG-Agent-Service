import json
from pathlib import Path
from zipfile import ZipFile

from sqlalchemy import select

from trpg_service.stage_sessions.prepare_bundle_tools import StagePrepareBundleTools
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import add_artifact


class BridgeResult:
    def __init__(self, ok: bool, command: list[str]):
        self.ok = ok
        self.stdout = "ok" if ok else "failed"
        self.stderr = "" if ok else "validation failed"
        self.returncode = 0 if ok else 1
        self.command = command


class RecordingValidationBridge:
    def __init__(self, ok: bool = True):
        self.ok = ok
        self.calls = []

    def validate(self, artifact_path: Path, schema=None):
        self.calls.append({"path": Path(artifact_path), "schema": schema})
        return BridgeResult(self.ok, ["validate", str(artifact_path)])


class RecordingBundleBridge:
    def __init__(self, ok: bool = True):
        self.ok = ok
        self.calls = []

    def verify(self, bundle_path: Path):
        self.calls.append(Path(bundle_path))
        return BridgeResult(self.ok, ["bundle", "verify", str(bundle_path)])


def write_scenario_bundle(path: Path) -> tuple[Path, dict]:
    manifest = {
        "bundleType": "scenario",
        "schemaVersion": "0.1",
        "scenarioId": "dragon-gate",
        "producedBy": "build",
        "handoffTo": "prepare",
        "primary": {"role": "scenario", "file": "dragon-gate.scn.json"},
    }
    scenario = {
        "meta": {"scenarioId": "dragon-gate", "contentMode": "authored-scenario"},
        "playerSetup": {"briefSpoilerFree": "A dragon gate waits."},
    }
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("dragon-gate.scn.json", json.dumps(scenario))
    return path, manifest


def write_toolkit_scenario_bundle(path: Path) -> tuple[Path, dict]:
    manifest = {
        "bundleType": "scenario",
        "schemaVersion": "0.1",
        "scenarioId": "dragon-gate",
        "producedBy": "build",
        "handoffTo": "prepare",
        "primary": {"role": "scenario", "file": "dragon-gate.scn.json"},
    }
    scenario = {
        "meta": {
            "scenarioId": "dragon-gate",
            "schemaVersion": "0.1",
            "contentMode": "toolkit-generator",
            "authorityDistribution": "GMless-distributed",
            "worldGenProtocol": {
                "genProcedure": [{"id": "home", "prompt": "What place feels safe?"}],
            },
        },
        "playerSetup": {"briefSpoilerFree": "A dragon gate waits."},
    }
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("dragon-gate.scn.json", json.dumps(scenario))
    return path, manifest


def write_hybrid_scenario_bundle(path: Path) -> tuple[Path, dict]:
    manifest = {
        "bundleType": "scenario",
        "schemaVersion": "0.1",
        "scenarioId": "dragon-gate",
        "producedBy": "build",
        "handoffTo": "prepare",
        "primary": {"role": "scenario", "file": "dragon-gate.scn.json"},
    }
    scenario = {
        "meta": {
            "scenarioId": "dragon-gate",
            "schemaVersion": "0.1",
            "contentMode": "hybrid",
            "worldGenProtocol": {
                "genProcedure": [{"id": "home", "prompt": "What place feels safe?"}],
            },
        },
        "playerSetup": {"briefSpoilerFree": "A dragon gate waits."},
    }
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("dragon-gate.scn.json", json.dumps(scenario))
    return path, manifest


def write_malformed_scenario_bundle(path: Path) -> tuple[Path, dict]:
    manifest = {
        "bundleType": "scenario",
        "schemaVersion": "0.1",
        "scenarioId": "dragon-gate",
        "producedBy": "build",
        "handoffTo": "prepare",
        "primary": {"role": "scenario", "file": "dragon-gate.scn.json"},
    }
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("dragon-gate.scn.json", b'{"meta": ')
    return path, manifest


def write_scenario_bundle_with_rule_package(path: Path) -> tuple[Path, dict]:
    rule_dir = "deps/obsidian-gate-core@0.1.0.ruleengine"
    rule_manifest_file = f"{rule_dir}/obsidian-gate-core.ruleengine.json"
    manifest = {
        "bundleType": "scenario",
        "schemaVersion": "0.1",
        "scenarioId": "dragon-gate",
        "producedBy": "build",
        "handoffTo": "prepare",
        "primary": {"role": "scenario", "file": "dragon-gate.scn.json"},
        "vendoredDependencies": [
            {
                "role": "rule-engine",
                "package": "obsidian-gate-core",
                "version": "0.1.0",
                "file": rule_manifest_file,
                "members": [
                    f"{rule_dir}/engine.py",
                    f"{rule_dir}/content-schema.json",
                ],
            }
        ],
    }
    scenario = {
        "meta": {"scenarioId": "dragon-gate", "contentMode": "authored-scenario"},
        "playerSetup": {"briefSpoilerFree": "A dragon gate waits."},
    }
    rule_manifest = {
        "meta": {"id": "obsidian-gate-core", "version": "0.1.0"},
        "entry": "engine.py",
        "contentSchema": "content-schema.json",
    }
    content_schema = {
        "types": {
            "background": {
                "shape": {
                    "required": ["name", "features"],
                    "fields": {
                        "name": {"type": "string"},
                        "features": {"type": "array", "minItems": 1},
                    },
                },
                "runtimeExtensible": {"stage": "prepare", "createGate": "can_create"},
            }
        }
    }
    engine = (
        "def validate_content(content_type, item):\n"
        "    if item.get('forbidden'):\n"
        "        return ['forbidden extension']\n"
        "    return []\n\n"
        "def can_create(item, state):\n"
        "    if item.get('name') == 'Banned':\n"
        "        return ['creation gate blocked']\n"
        "    return []\n"
    )
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("dragon-gate.scn.json", json.dumps(scenario))
        archive.writestr(rule_manifest_file, json.dumps(rule_manifest))
        archive.writestr(f"{rule_dir}/engine.py", engine)
        archive.writestr(f"{rule_dir}/content-schema.json", json.dumps(content_schema))
    return path, manifest


def add_scenario_artifact(engine, path: Path, manifest: dict) -> str:
    with session_scope(engine) as session:
        return add_artifact(
            session,
            ArtifactRecord(
                kind="scenario-bundle",
                project_id=None,
                path=str(path),
                sha256="9" * 64,
                size_bytes=path.stat().st_size,
                schema_name=None,
                validation_status="valid",
                validation_report=None,
                bundle_status="valid",
                bundle_manifest=manifest,
                source={"type": "test"},
            ),
        ).id


def prepared_artifacts(engine) -> list[dict]:
    with session_scope(engine) as session:
        records = session.scalars(
            select(ArtifactRecord).where(ArtifactRecord.kind == "prepared-bundle")
        )
        return [
            {
                "id": artifact.id,
                "kind": artifact.kind,
                "path": artifact.path,
                "bundle_status": artifact.bundle_status,
                "validation_status": artifact.validation_status,
                "source": artifact.source,
            }
            for artifact in records
        ]


def session_draft() -> dict:
    return {
        "meta": {"scenarioId": "dragon-gate", "schemaVersion": "0.1"},
        "playerCharacters": [{"id": "pc_drake", "name": "Drake", "stats": {}}],
        "selectedDifficulty": "normal",
        "selectedOptionalRules": [],
        "safety": {"stopSignal": "pause"},
    }


def confirmation_ledger() -> dict:
    return {
        "playerCharacters": [
            {
                "pcId": "pc_drake",
                "summary": "Drake's player confirmed the full card.",
                "sourceEventIds": ["sev_confirm_pc"],
            }
        ],
        "table": {
            "summary": "The table confirmed characters, difficulty, safety, and seats.",
            "sourceEventIds": ["sev_confirm_table"],
        },
    }


def incomplete_session_without_safety() -> dict:
    draft = session_draft()
    draft.pop("safety")
    return draft


def incomplete_session_without_difficulty() -> dict:
    draft = session_draft()
    draft.pop("selectedDifficulty")
    return draft


def incomplete_session_without_characters() -> dict:
    draft = session_draft()
    draft["playerCharacters"] = []
    return draft


def session_draft_with_extension(extension: dict) -> dict:
    draft = session_draft()
    draft["contentExtensions"] = [extension]
    return draft


def session_draft_with_seat() -> dict:
    draft = session_draft()
    draft["seats"] = [{"seatId": "s1", "pcId": "pc_drake"}]
    return draft


def toolkit_session_draft() -> dict:
    return {
        "meta": {"scenarioId": "dragon-gate", "schemaVersion": "0.1"},
        "playerCharacters": [],
        "tableGenSetup": {
            "relationshipSeeds": [{"from": "s1", "to": "s2", "text": "old friends"}],
            "toneAnswers": [{"promptId": "home", "answer": "the rain garden"}],
            "initialWorld": {"places": ["rain garden"]},
            "facilitatorAssignment": {"mode": "rotating"},
            "sourceEventIds": ["m_tablegen"],
        },
        "safety": {"stopSignal": "pause"},
    }


def test_seal_prepared_bundle_validates_writes_registers_and_updates_workspace(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal.db'}")
    create_tables(engine)
    scenario_path, scenario_manifest = write_scenario_bundle(
        tmp_path / "dragon-gate.scenario-bundle.zip"
    )
    scenario_artifact_id = add_scenario_artifact(engine, scenario_path, scenario_manifest)
    validator = RecordingValidationBridge(ok=True)
    bundle_bridge = RecordingBundleBridge(ok=True)
    tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=validator,
        bundle_bridge=bundle_bridge,
    )
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {"artifactId": scenario_artifact_id},
            "confirmationLedger": confirmation_ledger(),
        },
        "draftVersions": [
            {
                "id": "draft_session_1",
                "draftType": "session",
                "version": 1,
                "title": "Dragon Gate table",
                "content": session_draft(),
            }
        ],
        "_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"},
    }

    result = tools.seal_prepared_bundle(
        {"draftId": "draft_session_1", "bundleId": "dragon-gate"},
        workspace,
    )

    assert result["ok"] is True
    artifact_id = result["preparedBundle"]["artifactId"]
    assert "path" not in result["preparedBundle"]
    [artifact] = prepared_artifacts(engine)
    assert artifact["id"] == artifact_id
    assert artifact["kind"] == "prepared-bundle"
    assert artifact["bundle_status"] == "valid"
    assert artifact["validation_status"] == "valid"
    assert artifact["source"]["sourceArtifactId"] == scenario_artifact_id
    assert artifact["source"]["groupId"] == "100"
    assert artifact["source"]["userId"] == "200"
    assert workspace["prepareWorkspace"]["sealedPreparedBundle"]["artifactId"] == artifact_id

    bundle_path = Path(artifact["path"])
    assert bundle_path.exists()
    with ZipFile(bundle_path, "r") as archive:
        manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        sealed_session = json.loads(
            archive.read("dragon-gate.session.json").decode("utf-8")
        )
        run_state = json.loads(archive.read("dragon-gate.run.json").decode("utf-8"))
        carried_scenario = json.loads(
            archive.read("dragon-gate.scn.json").decode("utf-8")
        )

    assert manifest["bundleType"] == "prepared"
    assert manifest["producedBy"] == "prepare"
    assert manifest["handoffTo"] == "run"
    assert manifest["primary"] == {"role": "session", "file": "dragon-gate.session.json"}
    assert manifest["carriedScenario"] == {"file": "dragon-gate.scn.json"}
    assert manifest["liveSave"] == {"file": "dragon-gate.run.json"}
    assert sealed_session == session_draft()
    assert run_state["activeScenario"]["scenarioId"] == "dragon-gate"
    assert run_state["activeScenario"]["sessionRef"] == "dragon-gate.session.json"
    assert run_state["party"][0]["id"] == "pc_drake"
    assert carried_scenario["playerSetup"]["briefSpoilerFree"] == "A dragon gate waits."
    assert validator.calls[0]["path"].name == "dragon-gate.session.json"
    assert bundle_bridge.calls == [bundle_path]


def test_seal_prepared_bundle_rejects_missing_table_confirmation(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal-confirm.db'}")
    create_tables(engine)
    scenario_path, scenario_manifest = write_scenario_bundle(
        tmp_path / "dragon-gate.scenario-bundle.zip"
    )
    scenario_artifact_id = add_scenario_artifact(engine, scenario_path, scenario_manifest)
    tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        bundle_bridge=RecordingBundleBridge(ok=True),
    )
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {"artifactId": scenario_artifact_id},
            "confirmationLedger": {
                "playerCharacters": [
                    {
                        "pcId": "pc_drake",
                        "summary": "Drake confirmed.",
                        "sourceEventIds": ["sev_confirm_pc"],
                    }
                ],
            },
        },
        "draftVersions": [
            {
                "id": "draft_session_1",
                "draftType": "session",
                "version": 1,
                "content": session_draft(),
            }
        ],
    }

    result = tools.seal_prepared_bundle({"draftId": "draft_session_1"}, workspace)

    assert result == {"ok": False, "reason": "missing_table_confirmation"}
    assert prepared_artifacts(engine) == []
    assert "sealedPreparedBundle" not in workspace["prepareWorkspace"]


def test_seal_prepared_bundle_rejects_missing_private_safety_term(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal-private-safety.db'}")
    create_tables(engine)
    scenario_path, scenario_manifest = write_scenario_bundle(
        tmp_path / "dragon-gate.scenario-bundle.zip"
    )
    scenario_artifact_id = add_scenario_artifact(engine, scenario_path, scenario_manifest)
    tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        bundle_bridge=RecordingBundleBridge(ok=True),
    )
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {"artifactId": scenario_artifact_id},
            "confirmationLedger": confirmation_ledger(),
            "safetyDraft": {
                "stopSignal": "pause",
                "privateTerms": [
                    {
                        "seat": "s1",
                        "lines": ["memory erasure"],
                        "sourceEventIds": ["sev_private_safety"],
                    }
                ],
            },
        },
        "draftVersions": [
            {
                "id": "draft_session_1",
                "draftType": "session",
                "version": 1,
                "content": session_draft(),
            }
        ],
    }

    result = tools.seal_prepared_bundle({"draftId": "draft_session_1"}, workspace)

    assert result == {
        "ok": False,
        "reason": "missing_private_safety_term",
        "seat": "s1",
    }
    assert prepared_artifacts(engine) == []
    assert "sealedPreparedBundle" not in workspace["prepareWorkspace"]


def test_seal_prepared_bundle_rejects_incomplete_session_readiness(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal-incomplete.db'}")
    create_tables(engine)
    scenario_path, scenario_manifest = write_scenario_bundle(
        tmp_path / "dragon-gate.scenario-bundle.zip"
    )
    scenario_artifact_id = add_scenario_artifact(engine, scenario_path, scenario_manifest)
    tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        bundle_bridge=RecordingBundleBridge(ok=True),
    )

    cases = [
        (incomplete_session_without_safety(), "missing_safety"),
        (incomplete_session_without_difficulty(), "missing_selected_difficulty"),
        (incomplete_session_without_characters(), "missing_confirmed_player_characters"),
    ]

    for session_doc, reason in cases:
        workspace = {
            "prepareWorkspace": {
                "sourceScenario": {"artifactId": scenario_artifact_id},
                "confirmationLedger": confirmation_ledger(),
            },
            "draftVersions": [
                {
                    "id": f"draft_{reason}",
                    "draftType": "session",
                    "version": 1,
                    "content": session_doc,
                }
            ],
        }

        result = tools.seal_prepared_bundle({"draftId": f"draft_{reason}"}, workspace)

        assert result == {"ok": False, "reason": reason}
        assert prepared_artifacts(engine) == []
        assert "sealedPreparedBundle" not in workspace["prepareWorkspace"]


def test_seal_prepared_bundle_uses_source_mode_over_spoofed_workspace_lobby(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal-spoofed-mode.db'}")
    create_tables(engine)
    scenario_path, scenario_manifest = write_scenario_bundle(
        tmp_path / "dragon-gate.scenario-bundle.zip"
    )
    scenario_artifact_id = add_scenario_artifact(engine, scenario_path, scenario_manifest)
    tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        bundle_bridge=RecordingBundleBridge(ok=True),
    )
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {
                "artifactId": scenario_artifact_id,
                "lobby": {"contentMode": "toolkit-generator"},
            },
            "confirmationLedger": {
                "table": {
                    "summary": "The table confirmed the toolkit setup.",
                    "sourceEventIds": ["m_confirm"],
                },
            },
        },
        "draftVersions": [
            {
                "id": "draft_spoofed_toolkit",
                "draftType": "session",
                "version": 1,
                "content": toolkit_session_draft(),
            }
        ],
    }

    result = tools.seal_prepared_bundle({"draftId": "draft_spoofed_toolkit"}, workspace)

    assert result == {"ok": False, "reason": "missing_confirmed_player_characters"}
    assert prepared_artifacts(engine) == []
    assert "sealedPreparedBundle" not in workspace["prepareWorkspace"]


def test_seal_prepared_bundle_returns_unreadable_for_malformed_source_json(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal-malformed.db'}")
    create_tables(engine)
    scenario_path, scenario_manifest = write_malformed_scenario_bundle(
        tmp_path / "dragon-gate.scenario-bundle.zip"
    )
    scenario_artifact_id = add_scenario_artifact(engine, scenario_path, scenario_manifest)
    tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        bundle_bridge=RecordingBundleBridge(ok=True),
    )
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {"artifactId": scenario_artifact_id},
            "confirmationLedger": confirmation_ledger(),
        },
        "draftVersions": [
            {
                "id": "draft_malformed_source",
                "draftType": "session",
                "version": 1,
                "content": session_draft(),
            }
        ],
    }

    result = tools.seal_prepared_bundle({"draftId": "draft_malformed_source"}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "unreadable_source_scenario"
    assert result["artifactId"] == scenario_artifact_id
    assert prepared_artifacts(engine) == []
    assert "sealedPreparedBundle" not in workspace["prepareWorkspace"]


def test_seal_prepared_bundle_allows_toolkit_without_characters_or_difficulty(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal-toolkit.db'}")
    create_tables(engine)
    scenario_path, scenario_manifest = write_toolkit_scenario_bundle(
        tmp_path / "dragon-gate.scenario-bundle.zip"
    )
    scenario_artifact_id = add_scenario_artifact(engine, scenario_path, scenario_manifest)
    tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        bundle_bridge=RecordingBundleBridge(ok=True),
    )
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {
                "artifactId": scenario_artifact_id,
                "lobby": {"contentMode": "toolkit-generator"},
            },
            "confirmationLedger": {
                "table": {
                    "summary": "The table confirmed the toolkit setup.",
                    "sourceEventIds": ["m_confirm"],
                },
            },
        },
        "draftVersions": [
            {
                "id": "draft_toolkit",
                "draftType": "session",
                "version": 1,
                "content": toolkit_session_draft(),
            }
        ],
    }

    result = tools.seal_prepared_bundle({"draftId": "draft_toolkit"}, workspace)

    assert result["ok"] is True
    [artifact] = prepared_artifacts(engine)
    with ZipFile(Path(artifact["path"]), "r") as archive:
        sealed_session = json.loads(
            archive.read("dragon-gate.session.json").decode("utf-8")
        )
        run_state = json.loads(archive.read("dragon-gate.run.json").decode("utf-8"))
    assert sealed_session["tableGenSetup"]["initialWorld"]["places"] == ["rain garden"]
    assert sealed_session["playerCharacters"] == []
    assert "selectedDifficulty" not in sealed_session
    assert run_state["party"] == []


def test_seal_prepared_bundle_allows_hybrid_table_generation_without_authored_choices(
    tmp_path,
):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal-hybrid.db'}")
    create_tables(engine)
    scenario_path, scenario_manifest = write_hybrid_scenario_bundle(
        tmp_path / "dragon-gate.scenario-bundle.zip"
    )
    scenario_artifact_id = add_scenario_artifact(engine, scenario_path, scenario_manifest)
    tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        bundle_bridge=RecordingBundleBridge(ok=True),
    )
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {"artifactId": scenario_artifact_id},
            "confirmationLedger": {
                "table": {
                    "summary": "The table confirmed the hybrid setup.",
                    "sourceEventIds": ["m_confirm"],
                },
            },
        },
        "draftVersions": [
            {
                "id": "draft_hybrid",
                "draftType": "session",
                "version": 1,
                "content": toolkit_session_draft(),
            }
        ],
    }

    result = tools.seal_prepared_bundle({"draftId": "draft_hybrid"}, workspace)

    assert result["ok"] is True
    [artifact] = prepared_artifacts(engine)
    with ZipFile(Path(artifact["path"]), "r") as archive:
        sealed_session = json.loads(
            archive.read("dragon-gate.session.json").decode("utf-8")
        )
    assert sealed_session["tableGenSetup"]["initialWorld"]["places"] == ["rain garden"]
    assert sealed_session["playerCharacters"] == []
    assert "selectedDifficulty" not in sealed_session


def test_seal_prepared_bundle_rejects_toolkit_without_table_generation_setup(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal-toolkit-missing.db'}")
    create_tables(engine)
    scenario_path, scenario_manifest = write_toolkit_scenario_bundle(
        tmp_path / "dragon-gate.scenario-bundle.zip"
    )
    scenario_artifact_id = add_scenario_artifact(engine, scenario_path, scenario_manifest)
    tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        bundle_bridge=RecordingBundleBridge(ok=True),
    )
    session_doc = toolkit_session_draft()
    session_doc.pop("tableGenSetup")
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {
                "artifactId": scenario_artifact_id,
                "lobby": {"contentMode": "toolkit-generator"},
            },
            "confirmationLedger": {
                "table": {
                    "summary": "The table confirmed the toolkit setup.",
                    "sourceEventIds": ["m_confirm"],
                },
            },
        },
        "draftVersions": [
            {
                "id": "draft_toolkit",
                "draftType": "session",
                "version": 1,
                "content": session_doc,
            }
        ],
    }

    result = tools.seal_prepared_bundle({"draftId": "draft_toolkit"}, workspace)

    assert result == {"ok": False, "reason": "missing_table_gen_setup"}
    assert prepared_artifacts(engine) == []
    assert "sealedPreparedBundle" not in workspace["prepareWorkspace"]


def test_seal_prepared_bundle_validates_prepare_content_extensions(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal.db'}")
    create_tables(engine)
    scenario_path, scenario_manifest = write_scenario_bundle_with_rule_package(
        tmp_path / "dragon-gate.scenario-bundle.zip"
    )
    scenario_artifact_id = add_scenario_artifact(engine, scenario_path, scenario_manifest)
    tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        bundle_bridge=RecordingBundleBridge(ok=True),
    )
    extension = {
        "id": "custom.background.clockmaker",
        "type": "background",
        "rulePackage": "obsidian-gate-core",
        "stage": "prepare",
        "def": {"name": "Clockmaker", "features": ["Repair old gates"]},
    }
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {"artifactId": scenario_artifact_id},
            "confirmationLedger": confirmation_ledger(),
        },
        "draftVersions": [
            {
                "id": "draft_session_1",
                "draftType": "session",
                "version": 1,
                "title": "Dragon Gate table",
                "content": session_draft_with_extension(extension),
            }
        ],
    }

    result = tools.seal_prepared_bundle(
        {"draftId": "draft_session_1", "bundleId": "dragon-gate"},
        workspace,
    )

    assert result["ok"] is True
    assert result["contentExtensionValidation"] == {"ok": True, "errors": []}
    [artifact] = prepared_artifacts(engine)
    with ZipFile(Path(artifact["path"]), "r") as archive:
        sealed_session = json.loads(
            archive.read("dragon-gate.session.json").decode("utf-8")
        )
        run_state = json.loads(archive.read("dragon-gate.run.json").decode("utf-8"))
    assert sealed_session["contentExtensions"] == [extension]
    assert run_state["contentExtensions"] == [extension]


def test_seal_prepared_bundle_rejects_invalid_prepare_content_extensions(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal.db'}")
    create_tables(engine)
    scenario_path, scenario_manifest = write_scenario_bundle_with_rule_package(
        tmp_path / "dragon-gate.scenario-bundle.zip"
    )
    scenario_artifact_id = add_scenario_artifact(engine, scenario_path, scenario_manifest)
    tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        bundle_bridge=RecordingBundleBridge(ok=True),
    )
    extension = {
        "id": "custom.background.banned",
        "type": "background",
        "rulePackage": "obsidian-gate-core",
        "stage": "prepare",
        "def": {"name": "Banned", "features": ["Break gates"], "forbidden": True},
    }
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {"artifactId": scenario_artifact_id},
            "confirmationLedger": confirmation_ledger(),
        },
        "draftVersions": [
            {
                "id": "draft_session_1",
                "draftType": "session",
                "version": 1,
                "title": "Dragon Gate table",
                "content": session_draft_with_extension(extension),
            }
        ],
    }

    result = tools.seal_prepared_bundle(
        {"draftId": "draft_session_1", "bundleId": "dragon-gate"},
        workspace,
    )

    assert result["ok"] is False
    assert result["reason"] == "content_extension_validation_failed"
    messages = [
        error["message"]
        for error in result["contentExtensionValidation"]["errors"]
    ]
    assert any("forbidden extension" in message for message in messages)
    assert any("creation gate blocked" in message for message in messages)
    assert prepared_artifacts(engine) == []
    assert "sealedPreparedBundle" not in workspace["prepareWorkspace"]


def test_seal_prepared_bundle_records_prepare_seat_bindings_as_source_metadata(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal.db'}")
    create_tables(engine)
    scenario_path, scenario_manifest = write_scenario_bundle(
        tmp_path / "dragon-gate.scenario-bundle.zip"
    )
    scenario_artifact_id = add_scenario_artifact(engine, scenario_path, scenario_manifest)
    tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=True),
        bundle_bridge=RecordingBundleBridge(ok=True),
    )
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {"artifactId": scenario_artifact_id},
            "confirmationLedger": confirmation_ledger(),
            "seatBindings": [
                {"platform": "napcat", "userId": "200", "seatId": "s1"},
            ],
        },
        "draftVersions": [
            {
                "id": "draft_session_1",
                "draftType": "session",
                "version": 1,
                "title": "Dragon Gate table",
                "content": session_draft_with_seat(),
            }
        ],
    }

    result = tools.seal_prepared_bundle(
        {"draftId": "draft_session_1", "bundleId": "dragon-gate"},
        workspace,
    )

    assert result["ok"] is True
    [artifact] = prepared_artifacts(engine)
    assert artifact["source"]["prepareSeatBindings"] == {"200": "s1"}


def test_seal_prepared_bundle_rejects_missing_source_scenario_without_registering(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal.db'}")
    create_tables(engine)
    tools = StagePrepareBundleTools(engine=engine, artifact_root=tmp_path / "artifacts")
    workspace = {
        "draftVersions": [
            {
                "id": "draft_session_1",
                "draftType": "session",
                "version": 1,
                "content": session_draft(),
            }
        ],
    }

    result = tools.seal_prepared_bundle({"draftId": "draft_session_1"}, workspace)

    assert result == {"ok": False, "reason": "missing_source_scenario"}
    assert prepared_artifacts(engine) == []
    assert "prepareWorkspace" not in workspace


def test_seal_prepared_bundle_rejects_validation_failure_without_registering(tmp_path):
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'stage-seal.db'}")
    create_tables(engine)
    scenario_path, scenario_manifest = write_scenario_bundle(
        tmp_path / "dragon-gate.scenario-bundle.zip"
    )
    scenario_artifact_id = add_scenario_artifact(engine, scenario_path, scenario_manifest)
    tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=tmp_path / "artifacts",
        validation_bridge=RecordingValidationBridge(ok=False),
        bundle_bridge=RecordingBundleBridge(ok=True),
    )
    workspace = {
        "prepareWorkspace": {
            "sourceScenario": {"artifactId": scenario_artifact_id},
            "confirmationLedger": confirmation_ledger(),
        },
        "draftVersions": [
            {
                "id": "draft_session_1",
                "draftType": "session",
                "version": 1,
                "content": session_draft(),
            }
        ],
    }

    result = tools.seal_prepared_bundle({"draftId": "draft_session_1"}, workspace)

    assert result["ok"] is False
    assert result["reason"] == "prepared_output_validation_failed"
    assert result["validationReport"]["status"] == "invalid"
    assert prepared_artifacts(engine) == []
    assert "sealedPreparedBundle" not in workspace["prepareWorkspace"]
