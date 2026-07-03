import json
from pathlib import Path

import pytest

import trpg_service.artifact_packages.reader as reader_module
from trpg_service.ai.providers.base import ModelRequest, ModelResponse
from trpg_service.artifact_packages.reader import ArtifactPackageReader
from trpg_service.runners.rule_tools import resolve_rule_request
from trpg_service.runners.run_context import load_run_state
from trpg_service.runners.run_turn import RunTurnRunner
from trpg_service.stage_sessions.build_bundle_tools import StageBuildBundleTools
from trpg_service.stage_sessions.prepare_bundle_tools import StagePrepareBundleTools
from trpg_service.stage_sessions.run_tools import RunStageTools
from trpg_service.storage.artifact_repository import artifact_abs_path
from trpg_service.storage.db import create_sqlite_engine, create_tables, session_scope
from trpg_service.storage.models import ArtifactRecord
from tests.support.packages import write_v2_prepared_session_package


class BridgeResult:
    def __init__(self, ok: bool, command: list[str]):
        self.ok = ok
        self.stdout = "ok" if ok else "failed"
        self.stderr = "" if ok else "validation failed"
        self.returncode = 0 if ok else 1
        self.command = command


class RecordingValidationBridge:
    def validate(self, artifact_path: Path, schema=None):
        return BridgeResult(True, ["validate", str(artifact_path)])


class RecordingBundleBridge:
    def verify(self, bundle_path: Path):
        return BridgeResult(True, ["bundle", "verify", str(bundle_path)])


class PassingRulePackageVerificationBridge:
    def verify(self, bundle_dir: Path) -> dict:
        return {
            "ok": True,
            "summary": "Rule examples 1/1, content examples 0/0.",
            "examples": [{"desc": "resolve smoke", "passed": True}],
            "contentExamples": [],
            "errors": [],
        }


class RecordingProvider:
    def __init__(self, response_text: str | None = None):
        self.requests: list[ModelRequest] = []
        self.response_text = response_text or json.dumps(
            {"deliveries": [{"audience": "public", "text": "The gate opens."}]}
        )

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return ModelResponse(text=self.response_text)


def test_v2_build_prepare_run_start_keeps_rule_dependency_resolvable(tmp_path):
    prepared_path, run_state_path = _build_prepare_and_start_run_with_rule(tmp_path)

    loaded_run_state = load_run_state(run_state_path)
    assert loaded_run_state["party"][0]["seatId"] == "s1"

    resolved = resolve_rule_request(
        [prepared_path],
        {
            "id": "rule_1",
            "package": "obsidian-d6",
            "request": {"rollTotal": 12},
            "state": {"position": {"scene": "scene.gate"}},
        },
    )

    assert resolved["status"] == "ok"
    assert resolved["result"] == {
        "ok": True,
        "total": 12,
        "scene": "scene.gate",
    }


@pytest.mark.asyncio
async def test_single_run_turn_opens_prepared_package_zip_at_most_three_times(
    tmp_path,
    monkeypatch,
):
    prepared_path = write_v2_prepared_session_package(tmp_path / "prepared")
    zip_open_count = 0
    original_zip_file = reader_module.ZipFile

    class CountingZipFile(original_zip_file):
        def __init__(self, file, *args, **kwargs):
            nonlocal zip_open_count
            if Path(file) == prepared_path:
                zip_open_count += 1
            super().__init__(file, *args, **kwargs)

    monkeypatch.setattr(reader_module, "ZipFile", CountingZipFile)

    await RunTurnRunner(provider=RecordingProvider()).run_turn_output(
        run_id="run_zip_count",
        input_artifact_ids=["prepared.test-session"],
        messages=[{"seat": "s1", "channel": "public", "text": "Open the gate."}],
        prepared_bundle_paths=[prepared_path],
    )

    assert zip_open_count <= 3


@pytest.mark.asyncio
async def test_v2_prepared_run_full_members_enter_first_prompt(tmp_path):
    prepared_path = write_v2_prepared_session_package(tmp_path / "prepared")
    provider = RecordingProvider()

    await RunTurnRunner(provider=provider).run_turn_output(
        run_id="run_prompt_full_members",
        input_artifact_ids=["prepared.test-session"],
        messages=[{"seat": "s1", "channel": "public", "text": "Open the gate."}],
        prepared_bundle_paths=[prepared_path],
    )

    first_prompt = json.loads(provider.requests[0].messages[1]["content"])
    runtime_context = first_prompt["runtimeContext"]

    assert runtime_context["inlineMembers"]["session.public"]["tableName"] == "Test Table"
    assert runtime_context["inlineMembers"]["run.initial-gm"]["meta"]["campaignId"] == (
        "camp_test"
    )
    assert "scenario.carried" not in runtime_context["inlineMembers"]


def _build_prepare_and_start_run_with_rule(tmp_path) -> tuple[Path, Path]:
    engine = create_sqlite_engine(f"sqlite:///{tmp_path / 'v2-parity.db'}")
    create_tables(engine)
    artifact_root = tmp_path / "artifacts"
    build_tools = StageBuildBundleTools(
        engine=engine,
        artifact_root=artifact_root,
        validation_bridge=RecordingValidationBridge(),
        bundle_bridge=RecordingBundleBridge(),
        rule_package_verification_bridge=PassingRulePackageVerificationBridge(),
    )
    rule_result = build_tools.seal_rule_package(
        {"draftId": "draft_rule_1", "bundleId": "obsidian-d6"},
        _rule_workspace(),
    )
    assert rule_result["ok"] is True
    rule_artifact_id = rule_result["rulePackage"]["artifactId"]

    scenario_result = build_tools.seal_scenario_bundle(
        {
            "draftId": "draft_scn_1",
            "bundleId": "dragon-gate",
            "dependencyArtifactIds": [rule_artifact_id],
        },
        _scenario_workspace(),
    )
    assert scenario_result["ok"] is True
    scenario_artifact_id = scenario_result["scenarioBundle"]["artifactId"]

    prepare_tools = StagePrepareBundleTools(
        engine=engine,
        artifact_root=artifact_root,
        validation_bridge=RecordingValidationBridge(),
        bundle_bridge=RecordingBundleBridge(),
    )
    prepare_result = prepare_tools.seal_prepared_bundle(
        {"draftId": "draft_session_1", "bundleId": "dragon-gate"},
        _prepare_workspace(scenario_artifact_id),
    )
    assert prepare_result["ok"] is True
    prepared_artifact_id = prepare_result["preparedBundle"]["artifactId"]
    prepared_path = _artifact_path(engine, prepared_artifact_id, artifact_root)
    dependency_member_ids = [
        member.id
        for member in ArtifactPackageReader(prepared_path).all_members()
        if member.id.startswith("dependency.rule.1")
    ]
    assert {
        "dependency.rule.1",
        "dependency.rule.1.member.1",
        "dependency.rule.1.member.2",
        "dependency.rule.1.member.3",
    } <= set(dependency_member_ids)

    run_workspace = {
        "_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"},
        "runWorkspace": {
            "sourcePreparedBundle": {
                "artifactId": prepared_artifact_id,
                "path": str(prepared_path),
            }
        },
    }
    run_result = RunStageTools(
        engine,
        artifact_root=artifact_root,
    ).start_run_from_prepared_bundle({}, run_workspace)
    assert run_result["ok"] is True
    return prepared_path, _artifact_path(
        engine,
        run_result["currentRunArtifactId"],
        artifact_root,
    )


def _artifact_path(engine, artifact_id: str, artifact_root: Path) -> Path:
    with session_scope(engine) as session:
        artifact = session.get(ArtifactRecord, artifact_id)
        assert artifact is not None
        return artifact_abs_path(artifact, artifact_root)


def _rule_workspace() -> dict:
    return {
        "buildWorkspace": {"confirmationLedger": _rule_confirmation_ledger()},
        "draftVersions": [
            {
                "id": "draft_rule_1",
                "draftType": "rule-package",
                "version": 1,
                "title": "Obsidian D6",
                "content": {
                    "meta": {
                        "id": "obsidian-d6",
                        "version": "0.1.0",
                        "title": "Obsidian D6",
                    },
                    "entry": "engine.py",
                    "rulesDoc": "rules.md",
                    "engineSource": (
                        "def resolve(request, state):\n"
                        "    return {\n"
                        "        'ok': True,\n"
                        "        'total': request.get('rollTotal'),\n"
                        "        'scene': state.get('position', {}).get('scene'),\n"
                        "    }\n\n"
                        "def run_examples():\n"
                        "    return [{'desc': 'resolve smoke', 'passed': True}]\n"
                    ),
                    "rulesText": "# Obsidian D6\nRoll 2d6 at the gate.",
                    "resolveRequestSchema": {
                        "type": "object",
                        "properties": {"rollTotal": {"type": "integer"}},
                    },
                    "resolveResultSchema": {
                        "type": "object",
                        "properties": {
                            "ok": {"type": "boolean"},
                            "total": {"type": "integer"},
                            "scene": {"type": "string"},
                        },
                    },
                },
                "validation": {"ok": True, "schema": "rule-package", "errors": []},
            }
        ],
    }


def _scenario_workspace() -> dict:
    return {
        "buildWorkspace": {
            "confirmationLedger": _scenario_confirmation_ledger(),
            "canonFidelityReports": {"scenario": [_canon_fidelity_report()]},
        },
        "draftVersions": [
            {
                "id": "draft_scn_1",
                "draftType": "scenario",
                "version": 1,
                "title": "Dragon Gate",
                "content": {
                    "meta": {
                        "scenarioId": "dragon-gate",
                        "schemaVersion": "0.1",
                        "source": "request",
                    },
                    "arc": {"summary": "Open or seal the dragon gate."},
                    "hardConstraints": ["Do not move the gate."],
                    "defaultTimeline": [],
                    "endingConditions": ["The gate's fate is decided."],
                    "playerSetup": {"briefSpoilerFree": "A dragon gate waits."},
                    "scenes": [{"id": "scene.gate", "name": "Dragon Gate"}],
                    "npcs": [{"id": "npc.warden", "name": "Gate Warden"}],
                },
                "validation": {"ok": True, "schema": "scenario", "errors": []},
            }
        ],
        "_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"},
    }


def _prepare_workspace(scenario_artifact_id: str) -> dict:
    return {
        "prepareWorkspace": {
            "sourceScenario": {"artifactId": scenario_artifact_id},
            "playerCharacterDrafts": [
                {
                    "pcId": "pc_drake",
                    "character": {"id": "pc_drake", "name": "Drake", "stats": {}},
                    "reviewStatus": "confirmed",
                    "confirmation": {
                        "summary": "Drake's player confirmed the full card.",
                        "sourceEventIds": ["sev_confirm_pc"],
                    },
                }
            ],
            "seatDrafts": [{"seatId": "s1", "pcId": "pc_drake"}],
            "tableChoices": {"selectedDifficulty": "normal", "selectedOptionalRules": []},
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
            "confirmationLedger": {
                "playerCharacters": [
                    {
                        "pcId": "pc_drake",
                        "summary": "Drake's player confirmed the full card.",
                        "sourceEventIds": ["sev_confirm_pc"],
                    }
                ],
                "table": {
                    "summary": (
                        "The table confirmed characters, difficulty, safety, and seats."
                    ),
                    "sourceEventIds": ["sev_confirm_table"],
                },
            },
        },
        "draftVersions": [
            {
                "id": "draft_session_1",
                "draftType": "session",
                "version": 1,
                "title": "Dragon Gate table",
                "content": {
                    "meta": {"scenarioId": "dragon-gate", "schemaVersion": "0.1"},
                    "playerCharacters": [
                        {"id": "pc_drake", "name": "Drake", "stats": {}}
                    ],
                    "seats": [{"seatId": "s1", "pcId": "pc_drake"}],
                    "selectedDifficulty": "normal",
                    "selectedOptionalRules": [],
                    "safety": {
                        "stopSignal": "pause",
                        "perPlayer": [{"seat": "s1", "lines": ["memory erasure"]}],
                    },
                },
            }
        ],
        "_runtimeContext": {"scope": "group", "groupId": "100", "userId": "200"},
    }


def _scenario_confirmation_ledger() -> dict:
    def confirmation(kind: str, status: str = "confirmed") -> dict:
        return {
            "kind": kind,
            "status": status,
            "appliesToDraftId": "draft_scn_1",
            "summary": f"Author accepted {kind}.",
            "sourceEventIds": [f"sev_{kind}"],
        }

    return {
        "productType": "scenario",
        "milestones": {
            "scope_budget": confirmation("scope_budget"),
            "diverse_skeleton": confirmation("diverse_skeleton"),
            "default_timeline": confirmation("default_timeline"),
            "beats_details_sea": confirmation("beats_details_sea"),
            "player_packaging": confirmation("player_packaging"),
        },
        "requiredConfirmations": [
            confirmation("difficulty-presets"),
            confirmation("rules-full-mechanics"),
        ],
        "clearanceItems": [],
    }


def _rule_confirmation_ledger() -> dict:
    def confirmation(kind: str, status: str = "confirmed") -> dict:
        return {
            "kind": kind,
            "status": status,
            "appliesToDraftId": "draft_rule_1",
            "summary": f"Author accepted {kind}.",
            "sourceEventIds": [f"sev_{kind}"],
        }

    return {
        "productType": "rule-package",
        "milestones": {},
        "requiredConfirmations": [
            confirmation("rule-package-input-scope"),
            confirmation("rule-package-mechanics-full"),
            confirmation("rule-package-content-catalog-runtime-extensible"),
            confirmation("rule-package-worked-examples-coverage"),
            confirmation("rule-package-overrides-conflicts", status="not-applicable"),
        ],
        "clearanceItems": [],
    }


def _canon_fidelity_report() -> dict:
    return {
        "productType": "scenario",
        "draftId": "draft_scn_1",
        "draftVersion": 1,
        "status": "passed",
        "summary": "Core facts checked against author materials and confirmations.",
        "sourceEventIds": ["sev_canon_audit"],
        "checks": {
            "coreFactsChecklist": "passed",
            "sourceRecall": "passed",
            "claimPrecision": "passed",
            "generatedConfirmedBasis": "passed",
            "pendingReview": "passed",
        },
        "issues": [],
    }
