import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from trpg_service.artifact_packages import (
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageSpec,
    ArtifactPackageWriter,
    PackageStage,
    VisibilityPolicy,
    VisibilityRule,
)
from trpg_service.ai.providers.base import ModelRequest, ModelResponse
from trpg_service.adapters.napcat.onebot_events import normalize_event
from trpg_service.floor.audience import AudienceEnvelope
from trpg_service.floor.seat_authorization import SeatAuthorization
from trpg_service.floor.runtime import FloorRuntime
import trpg_service.runners.run_turn as run_turn_module
from trpg_service.runners.run_turn import RunTurnRunner
from trpg_service.runners.run_context import RunContextError, load_prepared_bundle_context
from trpg_service.runners.numeric_fallback import SeedMaterial, resolve_numeric
from trpg_service.runners.numeric_fallback_trace import (
    verified_numeric_fallback_trace_paths,
)
from trpg_service.runners.run_state_validation import (
    MISSING_MANDATORY_RULE_CALL,
    MISSING_NUMERIC_RESOLUTION,
    RunStatePatchValidator,
)
import trpg_service.runners.runtime_context as runtime_context_module
from trpg_service.runners.runtime_context import (
    BudgetedRuntimeContext,
    RuntimeContextBudget,
    RuntimeContextDiagnostics,
    estimate_tokens,
)
from trpg_service.runners.run_turn_output import RunTurnOutput
from trpg_service.runners.run_turn_parser import parse_run_turn_output
from trpg_service.runners.run_turn_prompt import RunTurnPromptBuilder
from trpg_service.runners.run_turn_safety import (
    SafetyTerms,
    apply_safety_gate,
    safety_terms_from_contexts,
)
from trpg_service.runners.safety_matching import nfkc_normalize, term_matches
from trpg_service.runners.run_turn_output import split_run_state_patch
from trpg_service.runners.rule_patch import merge_rule_tool_patch
from tests.unit.test_runtime_context_budget import (
    _current_run_state as current_artifact_package_run_state,
    _prepared_session_package,
)
from tests.unit.test_run_stage_tools import write_prepared_session_package
from tests.support.packages import write_v2_prepared_session_package


def _prompt_payload(messages: list[dict]) -> dict:
    return json.loads(messages[1]["content"])


def _runtime_context_payload(messages: list[dict]) -> dict:
    return _prompt_payload(messages)["runtimeContext"]


def _write_json(path: Path, value: dict) -> Path:
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def write_prepared_bundle(path: Path) -> Path:
    manifest = {
        "bundleType": "prepared",
        "schemaVersion": "0.1",
        "scenarioId": "demo",
        "producedBy": "prepare",
        "handoffTo": "run",
        "primary": {"role": "session", "file": "demo.session.json"},
        "carriedScenario": {"file": "demo.scn.json"},
        "liveSave": {"file": "demo.run.json"},
    }
    scenario = {
        "meta": {"scenarioId": "demo", "contentMode": "authored-scenario"},
        "playerSetup": {"briefSpoilerFree": "A locked observatory waits."},
    }
    session = {
        "meta": {"scenarioId": "demo", "schemaVersion": "0.1"},
        "playerCharacters": [{"id": "pc1", "name": "Lin", "stats": {"nerve": 2}}],
        "selectedDifficulty": "normal",
        "safety": {"stopSignal": "X"},
    }
    run_state = {
        "meta": {"campaignId": "camp1", "schemaVersion": "0.1"},
        "activeScenario": {"scenarioId": "demo"},
        "worldState": {"basePins": [], "overlay": {"clocks": []}},
        "position": {"scene": "opening", "location": "observatory"},
    }
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("demo.scn.json", json.dumps(scenario))
        archive.writestr("demo.session.json", json.dumps(session))
        archive.writestr("demo.run.json", json.dumps(run_state))
    return path


def write_rule_package_prepared_bundle(path: Path, engine_text: str | None = None) -> Path:
    rule_dir = "deps/obsidian-d6@0.1.0.ruleengine"
    rule_manifest_file = f"{rule_dir}/obsidian-d6.ruleengine.json"
    rule_doc_file = f"{rule_dir}/rules.md"
    engine_file = f"{rule_dir}/engine.py"
    risk_file = f"{rule_dir}/risk.py"
    content_file = f"{rule_dir}/content/moves.json"
    manifest = {
        "bundleType": "prepared",
        "schemaVersion": "0.1",
        "scenarioId": "demo",
        "producedBy": "prepare",
        "handoffTo": "run",
        "primary": {"role": "session", "file": "demo.session.json"},
        "carriedScenario": {"file": "demo.scn.json"},
        "liveSave": {"file": "demo.run.json"},
        "vendoredDependencies": [
            {
                "role": "rule-engine",
                "package": "obsidian-d6",
                "version": "0.1.0",
                "file": rule_manifest_file,
                "members": [engine_file, risk_file, rule_doc_file, content_file],
            }
        ],
    }
    scenario = {
        "meta": {
            "scenarioId": "demo",
            "contentMode": "authored-scenario",
            "rulePackages": [{"package": "obsidian-d6", "version": "0.1.0"}],
        },
        "playerSetup": {"briefSpoilerFree": "A locked observatory waits."},
    }
    session = {
        "meta": {"scenarioId": "demo", "schemaVersion": "0.1"},
        "playerCharacters": [{"id": "pc1", "name": "Lin", "stats": {"nerve": 2}}],
        "selectedDifficulty": "normal",
        "safety": {"stopSignal": "X"},
    }
    run_state = {
        "meta": {"campaignId": "camp1", "schemaVersion": "0.1"},
        "activeScenario": {"scenarioId": "demo"},
        "worldState": {"basePins": [], "overlay": {"clocks": []}},
        "position": {"scene": "opening", "location": "observatory"},
    }
    rule_manifest = {
        "meta": {"id": "obsidian-d6", "version": "0.1.0", "title": "Obsidian d6"},
        "entry": "engine.py",
        "rulesDoc": "rules.md",
        "modules": ["risk.py"],
        "content": ["content/moves.json"],
    }
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("demo.scn.json", json.dumps(scenario))
        archive.writestr("demo.session.json", json.dumps(session))
        archive.writestr("demo.run.json", json.dumps(run_state))
        archive.writestr(rule_manifest_file, json.dumps(rule_manifest))
        archive.writestr(
            rule_doc_file,
            "Resolve checks by rolling 2d6. 10+ is clean success; 7-9 has a cost.",
        )
        archive.writestr(
            engine_file,
            engine_text
            or (
                "def resolve(request, state):\n"
                "    return {\n"
                "        'ok': True,\n"
                "        'total': request.get('rollTotal'),\n"
                "        'outcome': 'clean-success' if request.get('rollTotal', 0) >= 10 else 'cost',\n"
                "        'scene': state.get('position', {}).get('scene'),\n"
                "    }\n"
            ),
        )
        archive.writestr(risk_file, "RISK = 'fixture'\n")
        archive.writestr(content_file, json.dumps([{"id": "pressure", "kind": "move"}]))
    return path


def write_rule_package_with_edits_prepared_bundle(path: Path) -> Path:
    return write_rule_package_prepared_bundle(
        path,
        engine_text=(
            "def resolve(request, state):\n"
            "    return {\n"
            "        'ok': True,\n"
            "        'outcome': 'clean-success',\n"
            "        'edits': [\n"
            "            {\n"
            "                'op': 'add',\n"
            "                'path': 'worldState.overlay.clocks',\n"
            "                'value': {'id': 'rule-clock', 'ticks': 1},\n"
            "            }\n"
            "        ],\n"
            "        'trace': {\n"
            "            'ruleRef': 'obsidian-d6.check',\n"
            "            'trace': {'total': request.get('rollTotal')},\n"
            "        },\n"
            "    }\n"
        ),
    )


def write_safety_lines_prepared_bundle(path: Path) -> Path:
    manifest = {
        "bundleType": "prepared",
        "schemaVersion": "0.1",
        "scenarioId": "demo",
        "producedBy": "prepare",
        "handoffTo": "run",
        "primary": {"role": "session", "file": "demo.session.json"},
        "carriedScenario": {"file": "demo.scn.json"},
        "liveSave": {"file": "demo.run.json"},
    }
    scenario = {
        "meta": {"scenarioId": "demo", "contentMode": "authored-scenario"},
        "playerSetup": {"briefSpoilerFree": "A locked observatory waits."},
    }
    session = {
        "meta": {"scenarioId": "demo", "schemaVersion": "0.1"},
        "playerCharacters": [{"id": "pc1", "name": "Lin", "stats": {"nerve": 2}}],
        "selectedDifficulty": "normal",
        "safety": {
            "stopSignal": "X",
            "lines": ["eye injury"],
            "veils": ["romance"],
        },
    }
    run_state = {
        "meta": {"campaignId": "camp1", "schemaVersion": "0.1"},
        "activeScenario": {"scenarioId": "demo"},
        "worldState": {"basePins": [], "overlay": {}},
        "position": {"scene": "opening", "location": "observatory"},
    }
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("demo.scn.json", json.dumps(scenario))
        archive.writestr("demo.session.json", json.dumps(session))
        archive.writestr("demo.run.json", json.dumps(run_state))
    return path


def write_secret_objective_prepared_bundle(path: Path) -> Path:
    manifest = {
        "bundleType": "prepared",
        "schemaVersion": "0.1",
        "scenarioId": "demo",
        "producedBy": "prepare",
        "handoffTo": "run",
        "primary": {"role": "session", "file": "demo.session.json"},
        "carriedScenario": {"file": "demo.scn.json"},
        "liveSave": {"file": "demo.run.json"},
    }
    scenario = {
        "meta": {"scenarioId": "demo", "contentMode": "authored-scenario"},
        "playerSetup": {"briefSpoilerFree": "A locked observatory waits."},
    }
    session = {
        "meta": {"scenarioId": "demo", "schemaVersion": "0.1"},
        "playerCharacters": [{"id": "pc1", "name": "Lin", "stats": {"nerve": 2}}],
        "seats": [
            {
                "seatId": "s1",
                "pcId": "pc1",
                "secretObjective": {
                    "goal": "Keep the sealed wing closed.",
                    "hiddenRole": "last keyholder",
                    "winsIf": "The wing stays shut.",
                },
            }
        ],
        "selectedDifficulty": "normal",
        "safety": {"stopSignal": "X"},
    }
    run_state = {
        "meta": {"campaignId": "camp1", "schemaVersion": "0.1"},
        "activeScenario": {"scenarioId": "demo"},
        "worldState": {
            "basePins": [],
            "overlay": {
                "secretObjectives": [
                    {
                        "seatId": "s1",
                        "pcId": "pc1",
                        "audience": ["pc1"],
                        "secretObjective": session["seats"][0]["secretObjective"],
                    }
                ]
            },
        },
    }
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("demo.scn.json", json.dumps(scenario))
        archive.writestr("demo.session.json", json.dumps(session))
        archive.writestr("demo.run.json", json.dumps(run_state))
    return path


def write_runtime_rule_package(path: Path) -> Path:
    manifest = ArtifactManifest(
        artifact_format_version="1.0",
        package_kind="artifact-package",
        domain_type="rule-package",
        schema_version="1.0",
        id="risk-die",
        title="Risk Die",
        stage=PackageStage(produced_by="build", handoff_to="run"),
        primary_member_id="rule.entry",
        created_at=datetime(2026, 6, 29, tzinfo=timezone.utc),
        source={"type": "unit-test"},
        capabilities={
            "ruleEngine": {
                "runtime": {
                    "language": "python",
                    "entryMemberId": "rule.entry",
                    "timeoutMs": 5000,
                    "network": "deny",
                    "filesystem": "package-readonly",
                },
                "exports": {
                    "resolve": {
                        "requestSchemaMemberId": "rule.request-schema",
                        "resultSchemaMemberId": "rule.result-schema",
                    }
                },
                "controlledPaths": ["party.*.stats.hp"],
            }
        },
        dependencies=[],
    )
    spec = ArtifactPackageSpec(
        manifest=manifest,
        members=[
            _runtime_rule_member("rule.entry", "content/engine.py", "rule-entry"),
            _runtime_rule_member(
                "rule.request-schema",
                "schemas/request.schema.json",
                "rule-schema",
            ),
            _runtime_rule_member(
                "rule.result-schema",
                "schemas/result.schema.json",
                "rule-schema",
            ),
        ],
        ai_index={"readProfiles": {"run": {"readFirst": ["rule.entry"]}}},
        visibility=VisibilityPolicy(
            default="deny",
            rules=[
                VisibilityRule(member="rule.*", audience="group"),
                VisibilityRule(member="rule.*", audience="service"),
                VisibilityRule(member="rule.*", audience="audit"),
            ],
        ),
        provenance={"type": "unit-test"},
        member_contents={
            "rule.entry": "def resolve(request, state):\n    return {'edits': [], 'trace': {}}\n",
            "rule.request-schema": {"type": "object", "properties": {}},
            "rule.result-schema": {"type": "object", "properties": {}},
        },
    )
    return ArtifactPackageWriter(path.parent).write(spec, file_name=path.name).path


def write_obsidian_runtime_rule_package(
    path: Path,
    *,
    include_edits: bool = False,
) -> Path:
    engine_body = (
        "def resolve(request, state):\n"
        "    result = {\n"
        "        'total': request.get('rollTotal'),\n"
        "        'outcome': 'clean-success' if request.get('rollTotal', 0) >= 10 else 'cost',\n"
        "    }\n"
        "    scene = state.get('position', {}).get('scene')\n"
        "    if scene is not None:\n"
        "        result['scene'] = scene\n"
    )
    if include_edits:
        engine_body += (
            "    result['edits'] = [\n"
            "        {\n"
            "            'op': 'add',\n"
            "            'path': 'worldState.overlay.clocks',\n"
            "            'value': {'id': 'rule-clock', 'ticks': 1},\n"
            "        }\n"
            "    ]\n"
            "    result['trace'] = {\n"
            "        'ruleRef': 'obsidian-d6.check',\n"
            "        'trace': {'total': request.get('rollTotal')},\n"
            "    }\n"
        )
    engine_body += "    return result\n"

    manifest = ArtifactManifest(
        artifact_format_version="1.0",
        package_kind="artifact-package",
        domain_type="rule-package",
        schema_version="1.0",
        id="obsidian-d6",
        title="Obsidian D6",
        stage=PackageStage(produced_by="build", handoff_to="run"),
        primary_member_id="rule.entry",
        created_at=datetime(2026, 6, 29, tzinfo=timezone.utc),
        source={"type": "unit-test"},
        capabilities={
            "ruleEngine": {
                "runtime": {
                    "language": "python",
                    "entryMemberId": "rule.entry",
                    "timeoutMs": 5000,
                    "network": "deny",
                    "filesystem": "package-readonly",
                },
                "exports": {
                    "resolve": {
                        "requestSchemaMemberId": "rule.request-schema",
                        "resultSchemaMemberId": "rule.result-schema",
                    }
                },
                "controlledPaths": ["worldState.overlay.clocks"],
            }
        },
        dependencies=[],
    )
    spec = ArtifactPackageSpec(
        manifest=manifest,
        members=[
            _runtime_rule_member("rule.entry", "content/engine.py", "rule-entry"),
            _runtime_rule_member(
                "rule.request-schema",
                "schemas/request.schema.json",
                "rule-schema",
            ),
            _runtime_rule_member(
                "rule.result-schema",
                "schemas/result.schema.json",
                "rule-schema",
            ),
        ],
        ai_index={"readProfiles": {"run": {"readFirst": ["rule.entry"]}}},
        visibility=VisibilityPolicy(
            default="deny",
            rules=[
                VisibilityRule(member="rule.*", audience="group"),
                VisibilityRule(member="rule.*", audience="service"),
                VisibilityRule(member="rule.*", audience="audit"),
            ],
        ),
        provenance={"type": "unit-test"},
        member_contents={
            "rule.entry": engine_body,
            "rule.request-schema": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string"},
                    "actor": {"type": "string"},
                    "stat": {"type": "string"},
                    "rollTotal": {"type": "integer"},
                },
            },
            "rule.result-schema": {
                "type": "object",
                "properties": {
                    "total": {"type": "integer"},
                    "outcome": {"type": "string"},
                    "scene": {"type": "string"},
                    "edits": {"type": "array"},
                    "trace": {
                        "type": "object",
                        "properties": {
                            "ruleRef": {"type": "string"},
                            "trace": {
                                "type": "object",
                                "properties": {"total": {"type": "integer"}},
                            },
                        },
                    },
                },
            },
        },
    )
    return ArtifactPackageWriter(path.parent).write(spec, file_name=path.name).path


def write_obsidian_prepared_session_rule_package(
    path: Path,
    *,
    include_edits: bool = False,
) -> Path:
    engine_body = (
        "def resolve(request, state):\n"
        "    result = {\n"
        "        'total': request.get('rollTotal'),\n"
        "        'outcome': 'clean-success' if request.get('rollTotal', 0) >= 10 else 'cost',\n"
        "    }\n"
        "    scene = state.get('position', {}).get('scene')\n"
        "    if scene is not None:\n"
        "        result['scene'] = scene\n"
    )
    if include_edits:
        engine_body += (
            "    result['edits'] = [\n"
            "        {\n"
            "            'op': 'add',\n"
            "            'path': 'worldState.overlay.clocks',\n"
            "            'value': {'id': 'rule-clock', 'ticks': 1},\n"
            "        }\n"
            "    ]\n"
            "    result['trace'] = {\n"
            "        'ruleRef': 'obsidian-d6.check',\n"
            "        'trace': {'total': request.get('rollTotal')},\n"
            "    }\n"
        )
    engine_body += "    return result\n"
    return write_prepared_session_rule_package(
        path,
        package_id="obsidian-d6",
        title="Obsidian D6",
        entry_text=engine_body,
        controlled_paths=["worldState.overlay.clocks"],
        request_schema={
            "type": "object",
            "properties": {
                "kind": {"type": "string"},
                "actor": {"type": "string"},
                "stat": {"type": "string"},
                "rollTotal": {"type": "integer"},
            },
        },
        result_schema={
            "type": "object",
            "properties": {
                "total": {"type": "integer"},
                "outcome": {"type": "string"},
                "scene": {"type": "string"},
                "edits": {"type": "array"},
                "trace": {
                    "type": "object",
                    "properties": {
                        "ruleRef": {"type": "string"},
                        "trace": {
                            "type": "object",
                            "properties": {"total": {"type": "integer"}},
                        },
                    },
                },
            },
        },
    )


def write_risk_die_prepared_session_rule_package(path: Path) -> Path:
    return write_prepared_session_rule_package(
        path,
        package_id="risk-die",
        title="Risk Die",
        entry_text="def resolve(request, state):\n    return {'edits': [], 'trace': {}}\n",
        controlled_paths=["party.*.stats.hp"],
        request_schema={"type": "object", "properties": {}},
        result_schema={
            "type": "object",
            "properties": {
                "edits": {"type": "array"},
                "trace": {"type": "object"},
            },
        },
    )


def write_prepared_session_rule_package(
    path: Path,
    *,
    package_id: str,
    title: str,
    entry_text: str,
    controlled_paths: list[str],
    request_schema: dict,
    result_schema: dict,
) -> Path:
    rule_root = f"rules/{package_id}"
    rule_manifest_path = f"{rule_root}/rule.json"
    rule_entry_path = f"{rule_root}/engine.py"
    request_schema_path = f"{rule_root}/schemas/request.schema.json"
    result_schema_path = f"{rule_root}/schemas/result.schema.json"
    rule_engine = {
        "runtime": {
            "language": "python",
            "entryMemberId": "rule.entry",
            "timeoutMs": 5000,
            "network": "deny",
            "filesystem": "package-readonly",
        },
        "exports": {
            "resolve": {
                "requestSchemaMemberId": "rule.request-schema",
                "resultSchemaMemberId": "rule.result-schema",
            }
        },
        "controlledPaths": controlled_paths,
    }
    manifest = ArtifactManifest(
        artifact_format_version="1.0",
        package_kind="artifact-package",
        domain_type="prepared-session",
        schema_version="1.0",
        id=f"prepared.{package_id}",
        title=f"{title} Prepared Session",
        stage=PackageStage(produced_by="prepare", handoff_to="run"),
        primary_member_id="session.public",
        created_at=datetime(2026, 6, 29, tzinfo=timezone.utc),
        source={"type": "unit-test", "groupId": "run"},
        capabilities={"canRun": True},
        dependencies=[
            {
                "role": "rule-engine",
                "package": package_id,
                "version": "1.0",
                "file": rule_manifest_path,
                "members": [
                    rule_manifest_path,
                    rule_entry_path,
                    request_schema_path,
                    result_schema_path,
                ],
                "ruleEngine": rule_engine,
            }
        ],
    )
    spec = ArtifactPackageSpec(
        manifest=manifest,
        members=[
            _prepared_member("session.public", "content/session-public.json", "session-public"),
            _prepared_member("scenario.carried", "content/scenario.json", "scenario"),
            _prepared_member("run.initial-public", "runtime/initial-public.json", "run-public"),
            _prepared_member("run.initial-gm", "runtime/initial-gm.json", "run-gm"),
            _prepared_member(
                "validation.prepared-session",
                "audit/validation-prepared-session.json",
                "validation-report",
            ),
            _runtime_rule_member("rule.manifest", rule_manifest_path, "rule-package-manifest"),
            _runtime_rule_member("rule.entry", rule_entry_path, "rule-entry"),
            _runtime_rule_member(
                "rule.request-schema",
                request_schema_path,
                "rule-schema",
            ),
            _runtime_rule_member(
                "rule.result-schema",
                result_schema_path,
                "rule-schema",
            ),
        ],
        ai_index={
            "readProfiles": {
                "run": {
                    "readFirst": [
                        "session.public",
                        "scenario.carried",
                        "run.initial-public",
                        "run.initial-gm",
                        "validation.prepared-session",
                    ],
                    "readOnDemand": [],
                }
            }
        },
        visibility=VisibilityPolicy(
            default="deny",
            rules=[
                VisibilityRule(member="session.public", audience="group"),
                VisibilityRule(member="scenario.carried", audience="group"),
                VisibilityRule(member="run.initial-public", audience="group"),
                VisibilityRule(member="run.initial-gm", audience="gm"),
                VisibilityRule(member="validation.prepared-session", audience="group"),
                VisibilityRule(member="rule.*", audience="group"),
                VisibilityRule(member="rule.*", audience="service"),
                VisibilityRule(member="rule.*", audience="audit"),
            ],
        ),
        provenance={"type": "unit-test"},
        member_contents={
            "session.public": {"sessionId": "sess_1", "summary": "Rule test session."},
            "scenario.carried": {"id": "scenario.rule-test"},
            "run.initial-public": {},
            "run.initial-gm": {},
            "validation.prepared-session": {"ok": True},
            "rule.manifest": {"meta": {"id": package_id, "version": "1.0", "title": title}},
            "rule.entry": entry_text,
            "rule.request-schema": request_schema,
            "rule.result-schema": result_schema,
        },
    )
    return ArtifactPackageWriter(path.parent).write(spec, file_name=path.name).path


def _prepared_member(member_id: str, path: str, role: str) -> ArtifactMember:
    return ArtifactMember(
        id=member_id,
        path=path,
        role=role,
        media_type="application/json",
        schema=None,
        sha256="",
        size_bytes=0,
        visibility="group",
        summary=member_id,
        read_priority="read-first",
    )


def _runtime_rule_member(member_id: str, path: str, role: str) -> ArtifactMember:
    return ArtifactMember(
        id=member_id,
        path=path,
        role=role,
        media_type="text/x-python" if path.endswith(".py") else "application/json",
        schema=None,
        sha256="",
        size_bytes=0,
        visibility="group",
        summary=member_id,
        read_priority="read-first",
    )


def _runner_validation_state() -> dict:
    return {
        "meta": {"campaignId": "camp1", "schemaVersion": "0.1"},
        "activeScenario": {"scenarioId": "demo"},
        "worldState": {"basePins": [], "overlay": {}},
        "party": [
            {
                "id": "pc1",
                "stats": {"hp": 5},
                "resourceRanges": {"hp": {"min": 0, "max": 10}},
            }
        ],
        "sessionLog": [],
    }


def test_load_prepared_bundle_context_reads_manifest_session_scenario_and_run(tmp_path):
    bundle = write_prepared_bundle(tmp_path / "demo.prepared-bundle.zip")

    context = load_prepared_bundle_context(bundle)

    assert context.bundle_type == "prepared"
    assert context.scenario["playerSetup"]["briefSpoilerFree"] == "A locked observatory waits."
    assert context.session["playerCharacters"][0]["name"] == "Lin"
    assert context.run_state["position"]["location"] == "observatory"


def test_load_prepared_bundle_context_resolves_renamed_package_members(tmp_path):
    bundle = write_v2_prepared_session_package(
        tmp_path / "demo-renamed",
        member_ids={
            "session": "sess.custom",
            "scenario": "scn.custom",
            "run_public": "state.public.custom",
            "run_gm": "state.gm.custom",
        },
    )

    context = load_prepared_bundle_context(bundle)

    assert context.session["tableName"] == "Test Table"
    assert context.scenario["meta"]["scenarioId"] == "scenario.test"
    assert context.run_state["meta"]["campaignId"] == "camp_test"


def test_load_prepared_bundle_context_indexes_vendored_rule_packages(tmp_path):
    bundle = write_rule_package_prepared_bundle(tmp_path / "demo.prepared-bundle.zip")

    context = load_prepared_bundle_context(bundle)

    assert context.rule_packages == [
        {
            "role": "rule-engine",
            "package": "obsidian-d6",
            "version": "0.1.0",
            "file": "deps/obsidian-d6@0.1.0.ruleengine/obsidian-d6.ruleengine.json",
            "members": [
                "deps/obsidian-d6@0.1.0.ruleengine/engine.py",
                "deps/obsidian-d6@0.1.0.ruleengine/risk.py",
                "deps/obsidian-d6@0.1.0.ruleengine/rules.md",
                "deps/obsidian-d6@0.1.0.ruleengine/content/moves.json",
            ],
            "manifest": {
                "meta": {"id": "obsidian-d6", "version": "0.1.0", "title": "Obsidian d6"},
                "entry": "engine.py",
                "rulesDoc": "rules.md",
                "modules": ["risk.py"],
                "content": ["content/moves.json"],
            },
            "rulesDocText": (
                "Resolve checks by rolling 2d6. 10+ is clean success; 7-9 has a cost."
            ),
        }
    ]


@pytest.mark.asyncio
async def test_run_turn_runner_v1_context_keeps_static_context_separate_from_current_state(
    tmp_path,
):
    package = _prepared_session_package(tmp_path)
    current_run = tmp_path / "current.run.json"
    current_run.write_text(
        json.dumps(
            {
                "meta": {"campaignId": "camp1", "schemaVersion": "0.1"},
                "activeScenario": {"scenarioId": "demo"},
                "worldState": {"overlay": {}},
                "position": {"scene": "later", "location": "sealed wing"},
            }
        ),
        encoding="utf-8",
    )
    provider = RecordingProvider()

    await RunTurnRunner(provider=provider).run_turn_output(
        run_id="run_1",
        input_artifact_ids=["art_1", "run_art_1"],
        messages=[{"seat": "s1", "channel": "public", "text": "I listen."}],
        prepared_bundle_paths=[package],
        current_run_state_path=current_run,
    )

    runtime_context = _runtime_context_payload(provider.requests[0].messages)
    source_artifact = runtime_context["sourceArtifacts"][0]
    source_text = json.dumps(source_artifact, ensure_ascii=False, sort_keys=True)
    assert source_artifact["artifactId"] == "prepared.storm-gate"
    assert source_artifact["domainType"] == "prepared-session"
    assert "sealed wing" not in source_text
    assert runtime_context["currentPosition"] == {
        "scene": "later",
        "location": "sealed wing",
    }
    assert runtime_context["toolResults"] == []


@pytest.mark.asyncio
async def test_run_turn_runner_v1_context_excludes_message_ids_from_prompt(tmp_path):
    package = _prepared_session_package(tmp_path)
    sentinel = "MSG_ID_SENTINEL_NEVER_PROMPT"
    provider = RecordingProvider()

    await RunTurnRunner(provider=provider).run_turn_output(
        run_id="run_1",
        input_artifact_ids=["art_1", "run_art_1"],
        messages=[
            {
                "seat": "s1",
                "channel": "public",
                "text": "I listen.",
                "messageId": sentinel,
            }
        ],
        prepared_bundle_paths=[package],
    )

    messages = provider.requests[0].messages
    prompt_text = "\n".join(message["content"] for message in messages)
    runtime_context = _runtime_context_payload(messages)
    assert sentinel not in prompt_text
    assert runtime_context["runStateView"]["messages"] == [
        {"seat": "s1", "channel": "public", "text": "I listen."}
    ]


def test_run_turn_prompt_builder_consumes_budgeted_runtime_context():
    builder = RunTurnPromptBuilder()
    budgeted_context = BudgetedRuntimeContext(
        run_id="run_1",
        current_position={"scene": "scene_gate", "location": "Storm Gate"},
        table_state={"party": [{"pcId": "pc1", "seatId": "s1"}]},
        recent_history=({"summary": "Rain began falling."},),
        tool_results=({"tool": "read_material", "status": "ok"},),
        diagnostics=RuntimeContextDiagnostics(
            budget=RuntimeContextBudget(max_tool_rounds=2),
            token_estimate=128,
            selected_member_ids=("session.public",),
            omitted_members=(),
        ),
    )

    messages = builder.prompt_messages(budgeted_context=budgeted_context)

    assert len(messages) == 2
    assert messages[0]["role"] == "system"
    assert "runStatePatch" in messages[0]["content"]
    assert "resolve_rule" in messages[0]["content"]
    user_payload = _prompt_payload(messages)
    assert set(user_payload) == {"runtimeContext"}
    runtime_context = user_payload["runtimeContext"]
    assert runtime_context["runId"] == "run_1"
    assert runtime_context["currentPosition"] == {
        "scene": "scene_gate",
        "location": "Storm Gate",
    }
    assert runtime_context["toolResults"] == [
        {"tool": "read_material", "status": "ok"}
    ]
    assert "preparedBundleStaticContext" not in messages[1]["content"]


def test_run_turn_prompt_builder_does_not_serialize_full_prepared_session_json():
    builder = RunTurnPromptBuilder()
    large_unrelated_sentinel = "FULL_PREPARED_SESSION_SENTINEL_SHOULD_NOT_APPEAR"
    budgeted_context = BudgetedRuntimeContext(
        run_id="run_1",
        current_position={"scene": "scene_gate"},
        current_scene={"id": "scene_gate", "summary": "Storm Gate current scene"},
        run_state_view={"members": {"session.public": {"summary": "bounded only"}}},
        diagnostics=RuntimeContextDiagnostics(
            budget=RuntimeContextBudget(),
            token_estimate=96,
            selected_member_ids=("session.public", "scenario.carried"),
            omitted_members=(),
        ),
    )

    messages = builder.prompt_messages(budgeted_context=budgeted_context)
    prompt_text = json.dumps(messages, ensure_ascii=False, sort_keys=True)

    assert "runtimeContext" in messages[1]["content"]
    assert "preparedBundleStaticContext" not in prompt_text
    assert "rulePackages" not in prompt_text
    assert "currentRunStates" not in prompt_text
    assert large_unrelated_sentinel not in prompt_text


def test_parse_run_turn_output_maps_structured_pc_targets_to_seats():
    context = SimpleNamespace(
        session={"seats": [{"seatId": "s1", "pcId": "pc1"}]},
    )

    output = parse_run_turn_output(
        json.dumps(
            {
                "deliveries": [
                    {
                        "audience": ["pc1"],
                        "text": "Only Lin sees the keyhole answer.",
                    }
                ]
            }
        ),
        prepared_contexts=[context],
        tool_results=[],
    )

    assert output.envelopes[0].kind == "private"
    assert output.envelopes[0].seat_keys == ["s1"]
    assert output.envelopes[0].text == "Only Lin sees the keyhole answer."


def test_parse_run_turn_output_carries_seat_authorization():
    context = SimpleNamespace(
        session={
            "seats": [
                {
                    "seatId": "s1",
                    "pcId": "pc1",
                    "secretObjective": {"goal": "keep it hidden"},
                },
                {"seatId": "s2", "pcId": "pc2"},
            ],
            "safety": {"perPlayer": [{"seat": "s2", "lines": ["private line"]}]},
        },
    )

    output = parse_run_turn_output(
        json.dumps(
            {
                "deliveries": [
                    {
                        "audience": "public",
                        "text": "The room answers.",
                    }
                ]
            }
        ),
        prepared_contexts=[context],
        tool_results=[],
    )

    assert output.seat_authorization is not None
    assert output.seat_authorization.known_seats == {"s1", "s2"}
    assert output.seat_authorization.owner_seats("secretObjective") == {"s1"}
    assert output.seat_authorization.owner_seats("privateSafety") == {"s2"}


def test_parse_run_turn_output_does_not_extend_authoritative_roster_with_owner_seat():
    context = SimpleNamespace(
        session={
            "seats": [
                {
                    "seatId": "s1",
                    "pcId": "pc1",
                }
            ],
        },
    )

    output = parse_run_turn_output(
        json.dumps(
            {
                "deliveries": [
                    {
                        "audience": "private",
                        "seatKeys": ["s2"],
                        "text": "Wrong roster target.",
                    }
                ]
            }
        ),
        prepared_contexts=[context],
        tool_results=[],
        private_owner_seat_id="s2",
    )

    assert output.envelopes[0].owner_seat_id == "s2"
    assert output.seat_authorization is not None
    assert output.seat_authorization.known_seats == {"s1"}


def test_parse_run_turn_output_extends_empty_legacy_authorization_with_owner_seat():
    context = SimpleNamespace(session={})

    output = parse_run_turn_output(
        json.dumps(
            {
                "deliveries": [
                    {
                        "audience": "private",
                        "seatKeys": ["s2"],
                        "text": "Legacy runtime target.",
                    }
                ]
            }
        ),
        prepared_contexts=[context],
        tool_results=[],
        private_owner_seat_id="s2",
    )

    assert output.seat_authorization is not None
    assert output.seat_authorization.known_seats == {"s2"}


def test_apply_safety_gate_drops_patch_when_line_is_hit():
    output = apply_safety_gate(
        RunTurnOutput(
            envelopes=[
                AudienceEnvelope(
                    kind="public",
                    text="The lens shows an eye injury in detail.",
                )
            ],
            run_state_patch={"edits": [{"op": "set", "path": "position.scene"}]},
            numeric_fallback_trace=[
                resolve_numeric(
                    "uniform(1,100)",
                    SeedMaterial(
                        run_id="run_1",
                        turn_seq=1,
                        edit_path="party.0.stats.gold",
                        nonce_index=0,
                    ),
                ).to_trace()
            ],
        ),
        SafetyTerms(lines=["eye injury"]),
    )

    assert output.safety_blocked is True
    assert output.safety_reason == "session-safety-line"
    assert output.run_state_patch is None
    assert output.numeric_fallback_trace == []
    assert "eye injury" not in output.envelopes[0].text.lower()


def test_apply_safety_gate_rebuild_preserves_seat_authorization():
    auth = SeatAuthorization(
        known_seats=frozenset({"s1"}),
        owners_by_content={"secretObjective": frozenset({"s1"})},
    )
    output = RunTurnOutput(
        envelopes=[
            AudienceEnvelope(
                kind="public",
                text="The lens shows an eye injury in detail.",
            )
        ],
        run_state_patch={"edits": [{"op": "set", "path": "position.scene"}]},
        seat_authorization=auth,
    )

    allowed = apply_safety_gate(output, SafetyTerms(lines=["unmatched line"]))
    blocked = apply_safety_gate(output, SafetyTerms(lines=["eye injury"]))

    assert allowed.seat_authorization is auth
    assert blocked.seat_authorization is auth
    assert blocked.safety_blocked is True


def test_apply_safety_gate_catches_declared_paraphrase_and_nfkc_variant():
    terms = SafetyTerms(lines=["处刑"], patterns=[{"target": "line", "alias": ["了结"]}])
    paraphrase = apply_safety_gate(
        RunTurnOutput(envelopes=[AudienceEnvelope(kind="public", text="干脆把他了结掉。")]),
        terms,
    )
    assert paraphrase.safety_blocked is True
    assert paraphrase.safety_reason == "session-safety-line"

    fullwidth = apply_safety_gate(
        RunTurnOutput(envelopes=[AudienceEnvelope(kind="public", text="现场是 处 刑。")]),
        terms,
    )
    assert fullwidth.safety_blocked is True

    private = apply_safety_gate(
        RunTurnOutput(
            envelopes=[
                AudienceEnvelope(
                    kind="private",
                    text="现场是 处 刑。",
                    seat_keys=["s1"],
                    owner_content="secretObjective",
                    owner_seat_id="s1",
                )
            ]
        ),
        terms,
    )
    assert private.envelopes[0].owner_content == "secretObjective"
    assert private.envelopes[0].owner_seat_id == "s1"


def test_apply_safety_gate_catches_declared_pattern_field():
    terms = SafetyTerms(patterns=[{"target": "line", "pattern": "处刑|处决|了结"}])

    blocked = apply_safety_gate(
        RunTurnOutput(envelopes=[AudienceEnvelope(kind="public", text="干脆把他了结掉。")]),
        terms,
    )

    assert blocked.safety_blocked is True
    assert blocked.safety_reason == "session-safety-line"


def test_run_turn_runner_rebuilds_preserve_seat_authorization():
    auth = SeatAuthorization(
        known_seats=frozenset({"s1"}),
        owners_by_content={"secretObjective": frozenset({"s1"})},
    )
    runner = RunTurnRunner(provider=RecordingProvider())
    output = RunTurnOutput(
        envelopes=[AudienceEnvelope(kind="public", text="The room answers.")],
        seat_authorization=auth,
    )

    with_invariants = runner._with_rule_invariant_context(
        output,
        prepared_paths=[],
        tool_results=[],
    )
    with_diagnostics = runner._with_runtime_context_diagnostics(
        with_invariants,
        {"budget": {"max_prompt_tokens": 12000}},
    )

    assert with_invariants.seat_authorization is auth
    assert with_diagnostics.seat_authorization is auth


def test_merge_rule_tool_patch_preserves_model_trace_and_rule_outputs():
    patch = merge_rule_tool_patch(
        {
            "ruleTrace": [
                {
                    "ruleRef": "model.visible-consequence",
                    "trace": {"narrated": "lock opens"},
                }
            ]
        },
        [
            {
                "tool": "resolve_rule",
                "status": "ok",
                "requestId": "req_rule",
                "package": "obsidian-d6",
                "result": {
                    "edits": [
                        {
                            "op": "add",
                            "path": "worldState.overlay.clocks",
                            "value": {"id": "rule-clock", "ticks": 1},
                        }
                    ],
                    "trace": {
                        "ruleRef": "obsidian-d6.check",
                        "trace": {"total": 12},
                    },
                },
            }
        ],
    )

    assert patch == {
        "ruleTrace": [
            {
                "ruleRef": "model.visible-consequence",
                "trace": {"narrated": "lock opens"},
            },
            {
                "requestId": "req_rule",
                "rulePackId": "obsidian-d6",
                "ruleRef": "obsidian-d6.check",
                "trace": {"total": 12},
                "paths": ["worldState.overlay.clocks"],
            },
        ],
        "edits": [
            {
                "op": "add",
                "path": "worldState.overlay.clocks",
                "value": {"id": "rule-clock", "ticks": 1},
            }
        ],
    }


class RecordingProvider:
    def __init__(self, response_text: str = "〔公开〕The observatory door opens."):
        self.requests: list[ModelRequest] = []
        self.response_text = response_text

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return ModelResponse(text=self.response_text)


class SequencedProvider:
    def __init__(self, response_texts: list[str]):
        self.requests: list[ModelRequest] = []
        self.response_texts = response_texts

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        response_index = min(len(self.requests) - 1, len(self.response_texts) - 1)
        return ModelResponse(text=self.response_texts[response_index])


@pytest.mark.asyncio
async def test_run_turn_runner_sends_budget_diagnostics_in_request_metadata(tmp_path):
    package = _prepared_session_package(tmp_path)
    provider = RecordingProvider()
    runner = RunTurnRunner(provider=provider)

    await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=["prepared.storm-gate"],
        messages=[
            {
                "seatKey": "s1",
                "channel": "public",
                "text": "I ask npc_warden about scene_tower.",
            }
        ],
        prepared_bundle_paths=[package],
    )

    metadata = provider.requests[0].metadata
    diagnostics = metadata["runtimeContextDiagnostics"]
    json.dumps(diagnostics, ensure_ascii=False, sort_keys=True)
    assert metadata["runId"] == "run_1"
    assert diagnostics["token_estimate"] > 0
    assert diagnostics["selected_member_ids"]
    assert "selected_chunk_ids" in diagnostics
    assert "omitted_members" in diagnostics
    assert diagnostics["budget"]["max_tool_rounds"] == 3


@pytest.mark.asyncio
async def test_run_turn_runner_keeps_current_state_in_budgeted_context(tmp_path):
    package = _prepared_session_package(tmp_path)
    current_run_state = current_artifact_package_run_state()
    current_run_state["position"] = {
        "scene": "scene_gate",
        "location": "CURRENT_STATE_LOCATION_SENTINEL",
    }
    current_run = tmp_path / "current.run.json"
    current_run.write_text(json.dumps(current_run_state), encoding="utf-8")
    provider = RecordingProvider()
    runner = RunTurnRunner(provider=provider)

    await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=["prepared.storm-gate", "run.current"],
        messages=[{"seat": "s1", "channel": "public", "text": "I inspect the gate."}],
        prepared_bundle_paths=[package],
        current_run_state_path=current_run,
    )

    runtime_context = _runtime_context_payload(provider.requests[0].messages)
    assert runtime_context["currentPosition"] == {
        "scene": "scene_gate",
        "location": "CURRENT_STATE_LOCATION_SENTINEL",
    }
    assert provider.requests[0].metadata["runtimeContextDiagnostics"][
        "selected_member_ids"
    ]


@pytest.mark.asyncio
async def test_run_turn_runner_does_not_serialize_full_prepared_session_json(tmp_path):
    package = _prepared_session_package(tmp_path)
    current_run = tmp_path / "current.run.json"
    current_run.write_text(
        json.dumps(current_artifact_package_run_state()),
        encoding="utf-8",
    )
    provider = RecordingProvider()
    runner = RunTurnRunner(provider=provider)

    await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=["prepared.storm-gate"],
        messages=[{"seat": "s1", "channel": "public", "text": "I inspect scene_gate."}],
        prepared_bundle_paths=[package],
        current_run_state_path=current_run,
    )

    prompt_text = json.dumps(
        provider.requests[0].messages,
        ensure_ascii=False,
        sort_keys=True,
    )
    runtime_context = _runtime_context_payload(provider.requests[0].messages)
    assert "runtimeContext" in provider.requests[0].messages[1]["content"]
    assert "preparedBundleStaticContext" not in prompt_text
    assert "VERY_LARGE_TOWER_SENTINEL" not in prompt_text
    assert runtime_context["currentPosition"]["scene"] == "scene_gate"


@pytest.mark.asyncio
async def test_run_turn_runner_maps_v1_private_pc_target_to_seat(tmp_path):
    package = _prepared_session_package(tmp_path)
    provider = RecordingProvider(
        json.dumps(
            {
                "deliveries": [
                    {
                        "audience": "private",
                        "pcId": "pc1",
                        "text": "Only Lin hears the warden.",
                    }
                ]
            }
        )
    )
    runner = RunTurnRunner(provider=provider)

    output = await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=["prepared.storm-gate"],
        messages=[{"seat": "s1", "channel": "public", "text": "I listen."}],
        prepared_bundle_paths=[package],
        current_run_state_path=_write_json(
            tmp_path / "current.run.json",
            current_artifact_package_run_state(),
        ),
    )

    assert output.envelopes[0].kind == "private"
    assert output.envelopes[0].seat_keys == ["s1"]
    assert output.envelopes[0].text == "Only Lin hears the warden."


@pytest.mark.asyncio
async def test_run_turn_runner_maps_v1_private_pc_target_to_seat_from_fallback_initial_state(
    tmp_path,
    monkeypatch,
):
    package = _prepared_session_package(
        tmp_path,
        initial_gm_run_state=current_artifact_package_run_state(),
    )

    def fail_build(self, **kwargs):
        raise runtime_context_module.RuntimeContextBudgetError(
            token_estimate=10,
            max_context_tokens=1,
        )

    monkeypatch.setattr(runtime_context_module.RuntimeContextBuilder, "build", fail_build)
    provider = RecordingProvider(
        json.dumps(
            {
                "deliveries": [
                    {
                        "audience": "private",
                        "pcId": "pc1",
                        "text": "Only Lin hears this during fallback.",
                    }
                ]
            }
        )
    )
    runner = RunTurnRunner(provider=provider)

    output = await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=["prepared.storm-gate"],
        messages=[{"seat": "s1", "channel": "public", "text": "I listen."}],
        prepared_bundle_paths=[package],
    )

    assert output.envelopes[0].kind == "private"
    assert output.envelopes[0].seat_keys == ["s1"]


@pytest.mark.asyncio
async def test_run_turn_runner_ignores_inbound_message_pc_seat_conflict_in_v1_fallback(
    tmp_path,
    monkeypatch,
):
    package = _prepared_session_package(
        tmp_path,
        initial_gm_run_state=current_artifact_package_run_state(),
    )

    def fail_build(self, **kwargs):
        raise runtime_context_module.RuntimeContextBudgetError(
            token_estimate=10,
            max_context_tokens=1,
        )

    monkeypatch.setattr(runtime_context_module.RuntimeContextBuilder, "build", fail_build)
    provider = RecordingProvider(
        json.dumps(
            {
                "deliveries": [
                    {
                        "audience": "private",
                        "pcId": "pc1",
                        "text": "Only the authoritative seat receives this.",
                    }
                ]
            }
        )
    )
    runner = RunTurnRunner(provider=provider)

    output = await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=["prepared.storm-gate"],
        messages=[
            {
                "seat": "s2",
                "pcId": "pc1",
                "channel": "public",
                "text": "Conflicting client-supplied routing.",
            }
        ],
        prepared_bundle_paths=[package],
    )

    assert output.envelopes[0].kind == "private"
    assert output.envelopes[0].seat_keys == ["s1"]


@pytest.mark.asyncio
async def test_run_turn_runner_applies_v1_session_safety_lines(tmp_path):
    package = _prepared_session_package(
        tmp_path,
        session_safety={"lines": ["eye injury"], "veils": ["romance"]},
    )
    provider = RecordingProvider(
        "〔公开〕The lens shows an eye injury in detail.\n"
        "```trpg-run-state-patch\n"
        '{"edits":[{"op":"add","path":"worldState.overlay.events",'
        '"value":{"id":"evt_unsafe","summary":"Eye injury revealed."}}]}\n'
        "```"
    )
    runner = RunTurnRunner(provider=provider)

    output = await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=["prepared.storm-gate"],
        messages=[{"seat": "s1", "channel": "public", "text": "I inspect the lens."}],
        prepared_bundle_paths=[package],
        current_run_state_path=_write_json(
            tmp_path / "current.run.json",
            current_artifact_package_run_state(),
        ),
    )

    assert output.safety_blocked is True
    assert output.safety_reason == "session-safety-line"
    assert output.envelopes[0].kind == "public"
    assert "eye injury" not in output.envelopes[0].text.lower()
    assert output.run_state_patch is None


@pytest.mark.asyncio
async def test_run_turn_runner_applies_v1_session_safety_patterns(tmp_path):
    package = _prepared_session_package(
        tmp_path,
        session_safety={
            "lines": ["处刑"],
            "patterns": [{"target": "line", "alias": ["了结"]}],
        },
    )
    provider = RecordingProvider(
        "〔公开〕干脆把他了结掉。\n"
        "```trpg-run-state-patch\n"
        '{"edits":[{"op":"add","path":"worldState.overlay.events",'
        '"value":{"id":"evt_unsafe","summary":"paraphrase revealed."}}]}\n'
        "```"
    )
    output = await RunTurnRunner(provider=provider).run_turn_output(
        run_id="run_1",
        input_artifact_ids=["prepared.storm-gate"],
        messages=[{"seat": "s1", "channel": "public", "text": "I inspect."}],
        prepared_bundle_paths=[package],
        current_run_state_path=_write_json(
            tmp_path / "current.run.json",
            current_artifact_package_run_state(),
        ),
    )
    assert output.safety_blocked is True
    assert output.safety_reason == "session-safety-line"
    assert output.run_state_patch is None


def test_safety_terms_from_contexts_prefers_run_state_safety_block():
    context = SimpleNamespace(
        run_state={
            "safety": {
                "lines": ["活体解剖"],
                "patterns": [{"target": "veil", "alias": ["刑讯细节"]}],
            }
        },
        session={"safety": {"lines": ["legacy-only"]}},
    )

    terms = safety_terms_from_contexts([context])

    assert any(
        term_matches(nfkc_normalize("这是活体解剖过程"), term)
        for term in terms.lines
    )
    assert not any(
        term_matches(nfkc_normalize("legacy-only"), term)
        for term in terms.lines
    )
    assert any(
        term_matches(nfkc_normalize("刑讯细节被描述"), term)
        for term in terms.veils
    )


def test_safety_terms_from_contexts_ignores_run_state_safety_per_player():
    context = SimpleNamespace(
        run_state={
            "safety": {
                "lines": ["public line"],
                "perPlayer": [{"seat": "s1", "lines": ["private-only"]}],
            }
        },
        session={"safety": {"lines": ["legacy-only"]}},
    )

    terms = safety_terms_from_contexts([context])

    assert any(
        term_matches(nfkc_normalize("A public line appears."), term)
        for term in terms.lines
    )
    assert not any(
        term_matches(nfkc_normalize("private-only"), term)
        for term in terms.lines
    )
    assert not any(
        term_matches(nfkc_normalize("legacy-only"), term)
        for term in terms.lines
    )


def test_safety_terms_from_contexts_preserves_legacy_per_player_fallback():
    context = SimpleNamespace(
        session={
            "safety": {
                "perPlayer": [{"seat": "s1", "lines": ["legacy private"]}]
            }
        }
    )

    terms = safety_terms_from_contexts([context])

    assert any(
        term_matches(nfkc_normalize("legacy private"), term)
        for term in terms.lines
    )


def test_safety_terms_from_contexts_uses_legacy_per_player_when_run_state_stop_signal_only():
    context = SimpleNamespace(
        run_state={"safety": {"stopSignal": "X"}},
        session={
            "safety": {
                "perPlayer": [{"seat": "s1", "lines": ["private-only"]}]
            }
        },
    )

    terms = safety_terms_from_contexts([context])

    assert any(
        term_matches(nfkc_normalize("private-only"), term)
        for term in terms.lines
    )


def test_safety_terms_from_contexts_uses_legacy_when_invalid_root_pattern_nongateable():
    context = SimpleNamespace(
        run_state={"safety": {"patterns": [{"target": "note", "alias": ["x"]}]}},
        session={
            "safety": {
                "lines": ["legacy public"],
                "perPlayer": [{"seat": "s1", "lines": ["legacy private"]}],
            }
        },
    )

    terms = safety_terms_from_contexts([context])

    assert any(
        term_matches(nfkc_normalize("legacy public"), term)
        for term in terms.lines
    )
    assert any(
        term_matches(nfkc_normalize("legacy private"), term)
        for term in terms.lines
    )
    assert not any(term_matches(nfkc_normalize("x"), term) for term in terms.lines)
    assert not any(term_matches(nfkc_normalize("x"), term) for term in terms.veils)


def test_safety_terms_from_contexts_combines_run_state_public_with_legacy_per_player():
    context = SimpleNamespace(
        run_state={"safety": {"lines": ["public line"]}},
        session={
            "safety": {
                "lines": ["legacy-only"],
                "perPlayer": [{"seat": "s1", "lines": ["private-only"]}],
            }
        },
    )

    terms = safety_terms_from_contexts([context])

    assert any(
        term_matches(nfkc_normalize("A public line appears."), term)
        for term in terms.lines
    )
    assert any(
        term_matches(nfkc_normalize("private-only"), term)
        for term in terms.lines
    )
    assert not any(
        term_matches(nfkc_normalize("legacy-only"), term)
        for term in terms.lines
    )


def test_runtime_resolver_uses_legacy_per_player_when_run_state_stop_signal_only(
    tmp_path,
):
    package = _prepared_session_package(
        tmp_path,
        session_safety={
            "perPlayer": [{"seat": "s1", "lines": ["private-only"]}]
        },
    )
    current_run_state = current_artifact_package_run_state()
    current_run_state["safety"] = {"stopSignal": "X"}

    resolved = runtime_context_module.RuntimeContextResolver().resolve(
        request=runtime_context_module.RuntimeContextRequest(
            run_id="run_1",
            input_artifact_ids=("prepared.storm-gate",),
            current_seat_id="s1",
        ),
        prepared_package_paths=[package],
        current_run_state=current_run_state,
        messages=(),
    )

    assert "private-only" in resolved.safety_lines


def test_runtime_resolver_uses_legacy_public_when_root_line_is_nongateable(tmp_path):
    package = _prepared_session_package(
        tmp_path,
        session_safety={"lines": ["legacy public"]},
    )
    current_run_state = current_artifact_package_run_state()
    current_run_state["safety"] = {"lines": [""]}

    resolved = runtime_context_module.RuntimeContextResolver().resolve(
        request=runtime_context_module.RuntimeContextRequest(
            run_id="run_1",
            input_artifact_ids=("prepared.storm-gate",),
            current_seat_id="s1",
        ),
        prepared_package_paths=[package],
        current_run_state=current_run_state,
        messages=(),
    )

    assert resolved.safety_lines == ("legacy public",)


def test_runtime_resolver_combines_run_state_public_with_legacy_per_player(tmp_path):
    package = _prepared_session_package(
        tmp_path,
        session_safety={
            "lines": ["legacy-only"],
            "perPlayer": [{"seat": "s1", "lines": ["private-only"]}],
        },
    )
    current_run_state = current_artifact_package_run_state()
    current_run_state["safety"] = {"lines": ["public line"]}

    resolved = runtime_context_module.RuntimeContextResolver().resolve(
        request=runtime_context_module.RuntimeContextRequest(
            run_id="run_1",
            input_artifact_ids=("prepared.storm-gate",),
            current_seat_id="s1",
        ),
        prepared_package_paths=[package],
        current_run_state=current_run_state,
        messages=(),
    )

    assert resolved.safety_lines == ("public line", "private-only")


@pytest.mark.asyncio
async def test_run_turn_runner_applies_current_run_state_safety_patterns(tmp_path):
    package = _prepared_session_package(tmp_path)
    current_run_state = current_artifact_package_run_state()
    current_run_state["safety"] = {
        "lines": ["活体解剖"],
        "patterns": [{"target": "line", "alias": ["刑讯细节"]}],
    }
    provider = RecordingProvider(
        "〔公开〕这些刑讯细节被完整描述。\n"
        "```trpg-run-state-patch\n"
        '{"edits":[{"op":"add","path":"worldState.overlay.events",'
        '"value":{"id":"evt_unsafe","summary":"unsafe paraphrase revealed."}}]}\n'
        "```"
    )

    output = await RunTurnRunner(provider=provider).run_turn_output(
        run_id="run_1",
        input_artifact_ids=["prepared.storm-gate"],
        messages=[{"seat": "s1", "channel": "public", "text": "I inspect."}],
        prepared_bundle_paths=[package],
        current_run_state_path=_write_json(
            tmp_path / "current.run.json",
            current_run_state,
        ),
    )

    assert output.safety_blocked is True
    assert output.safety_reason == "session-safety-line"
    assert output.run_state_patch is None


@pytest.mark.asyncio
async def test_run_turn_runner_ignores_current_run_state_safety_per_player_terms(tmp_path):
    package = _prepared_session_package(tmp_path)
    current_run_state = current_artifact_package_run_state()
    current_run_state["safety"] = {
        "perPlayer": [{"seat": "s1", "lines": ["private-only"]}],
    }
    provider = RecordingProvider("〔公开〕The narration says private-only aloud.")

    output = await RunTurnRunner(provider=provider).run_turn_output(
        run_id="run_1",
        input_artifact_ids=["prepared.storm-gate"],
        messages=[{"seat": "s1", "channel": "public", "text": "I inspect."}],
        prepared_bundle_paths=[package],
        current_run_state_path=_write_json(
            tmp_path / "current.run.json",
            current_run_state,
        ),
    )

    assert output.safety_blocked is False
    assert output.safety_reason is None


@pytest.mark.asyncio
async def test_run_turn_runner_keeps_current_run_state_safety_public_lines_with_per_player(
    tmp_path,
):
    package = _prepared_session_package(tmp_path)
    current_run_state = current_artifact_package_run_state()
    current_run_state["safety"] = {
        "lines": ["public line"],
        "perPlayer": [{"seat": "s1", "lines": ["private-only"]}],
    }
    provider = RecordingProvider("〔公开〕The narration says public line aloud.")

    output = await RunTurnRunner(provider=provider).run_turn_output(
        run_id="run_1",
        input_artifact_ids=["prepared.storm-gate"],
        messages=[{"seat": "s1", "channel": "public", "text": "I inspect."}],
        prepared_bundle_paths=[package],
        current_run_state_path=_write_json(
            tmp_path / "current.run.json",
            current_run_state,
        ),
    )

    assert output.safety_blocked is True
    assert output.safety_reason == "session-safety-line"


@pytest.mark.asyncio
async def test_run_turn_runner_uses_legacy_public_when_root_line_is_nongateable(
    tmp_path,
):
    package = _prepared_session_package(
        tmp_path,
        session_safety={"lines": ["legacy public"]},
    )
    current_run_state = current_artifact_package_run_state()
    current_run_state["safety"] = {"lines": [""]}
    provider = RecordingProvider(
        "〔公开〕The narration says legacy public aloud.\n"
        "```trpg-run-state-patch\n"
        '{"edits":[{"op":"add","path":"worldState.overlay.events",'
        '"value":{"id":"evt_unsafe","summary":"unsafe fallback text."}}]}\n'
        "```"
    )

    output = await RunTurnRunner(provider=provider).run_turn_output(
        run_id="run_1",
        input_artifact_ids=["prepared.storm-gate"],
        messages=[{"seat": "s1", "channel": "public", "text": "I inspect."}],
        prepared_bundle_paths=[package],
        current_run_state_path=_write_json(
            tmp_path / "current.run.json",
            current_run_state,
        ),
    )

    assert output.safety_blocked is True
    assert output.safety_reason == "session-safety-line"
    assert output.run_state_patch is None


@pytest.mark.asyncio
async def test_run_turn_runner_uses_legacy_per_player_when_run_state_stop_signal_only(
    tmp_path,
):
    package = _prepared_session_package(
        tmp_path,
        session_safety={
            "perPlayer": [{"seat": "s1", "lines": ["private-only"]}]
        },
    )
    current_run_state = current_artifact_package_run_state()
    current_run_state["safety"] = {"stopSignal": "X"}
    provider = RecordingProvider(
        "〔公开〕The narration says private-only aloud.\n"
        "```trpg-run-state-patch\n"
        '{"edits":[{"op":"add","path":"worldState.overlay.events",'
        '"value":{"id":"evt_unsafe","summary":"unsafe fallback text."}}]}\n'
        "```"
    )

    output = await RunTurnRunner(provider=provider).run_turn_output(
        run_id="run_1",
        input_artifact_ids=["prepared.storm-gate"],
        messages=[{"seat": "s1", "channel": "public", "text": "I inspect."}],
        prepared_bundle_paths=[package],
        current_run_state_path=_write_json(
            tmp_path / "current.run.json",
            current_run_state,
        ),
    )

    assert output.safety_blocked is True
    assert output.safety_reason == "session-safety-line"
    assert output.run_state_patch is None


def test_v1_safety_terms_extracts_declared_patterns(tmp_path):
    package = _prepared_session_package(
        tmp_path,
        session_safety={
            "lines": ["hard line"],
            "veils": ["soft veil"],
            "patterns": [
                {"target": "line", "alias": ["paraphrase"]},
                "malformed",
            ],
            "perPlayer": [
                {
                    "seat": "s1",
                    "patterns": [{"target": "veil", "aliases": ["fade out"]}],
                },
                "malformed",
            ],
        },
    )

    lines, veils, patterns = runtime_context_module.v1_safety_terms([package])

    assert lines == ("hard line",)
    assert veils == ("soft veil",)
    assert patterns == (
        {"target": "line", "alias": ["paraphrase"]},
        {"target": "veil", "aliases": ["fade out"]},
    )


@pytest.mark.asyncio
async def test_run_turn_runner_keeps_v1_builder_failure_on_runtime_context_prompt(
    tmp_path,
    monkeypatch,
):
    package = _prepared_session_package(tmp_path)

    def fail_build(self, **kwargs):
        raise runtime_context_module.RuntimeContextBudgetError(
            token_estimate=10,
            max_context_tokens=1,
        )

    monkeypatch.setattr(runtime_context_module.RuntimeContextBuilder, "build", fail_build)
    provider = RecordingProvider()
    runner = RunTurnRunner(provider=provider)

    await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=["prepared.v1"],
        messages=[{"seat": "s1", "channel": "public", "text": "I listen."}],
        prepared_bundle_paths=[package],
    )

    prompt_text = json.dumps(
        provider.requests[0].messages,
        ensure_ascii=False,
        sort_keys=True,
    )
    assert "runtimeContext" in provider.requests[0].messages[1]["content"]
    assert "preparedBundleStaticContext" not in prompt_text
    assert "rulePackages" not in prompt_text
    assert provider.requests[0].metadata["runtimeContextDiagnostics"]


@pytest.mark.asyncio
async def test_run_turn_runner_rejects_mixed_v1_and_non_v1_prepared_paths(
    tmp_path,
):
    v1_package = _prepared_session_package(tmp_path)
    non_v1_bundle = write_prepared_bundle(tmp_path / "legacy.prepared-bundle.zip")
    provider = RecordingProvider()
    runner = RunTurnRunner(provider=provider)

    with pytest.raises(RunContextError, match="artifact-package-v1"):
        await runner.run_turn_output(
            run_id="run_1",
            input_artifact_ids=[],
            messages=[{"seat": "s1", "channel": "public", "text": "I listen."}],
            prepared_bundle_paths=[v1_package, non_v1_bundle],
        )

    assert provider.requests == []


@pytest.mark.asyncio
async def test_run_turn_runner_v1_fallback_context_stays_within_budget(
    tmp_path,
    monkeypatch,
):
    import trpg_service.runners.run_turn as run_turn_module

    package = _prepared_session_package(tmp_path)
    oversized_sentinel = "OVERSIZED_V1_FALLBACK_SENTINEL_SHOULD_NOT_APPEAR"
    oversized_text = " ".join([oversized_sentinel] * 400)

    def fail_build(self, **kwargs):
        raise runtime_context_module.RuntimeContextBudgetError(
            token_estimate=100_000,
            max_context_tokens=180,
        )

    monkeypatch.setattr(runtime_context_module.RuntimeContextBuilder, "build", fail_build)
    budget = RuntimeContextBudget(
        max_context_tokens=180,
        max_member_tokens=32,
        max_recent_log_entries=4,
        max_tool_rounds=2,
    )
    monkeypatch.setattr(run_turn_module, "RuntimeContextBudget", lambda: budget)
    provider = RecordingProvider()
    runner = RunTurnRunner(provider=provider)

    current_run = tmp_path / "current.run.json"
    current_run.write_text(
        json.dumps(
            {
                "position": {"scene": "scene_gate", "description": oversized_text},
                "tableState": {"notes": oversized_text},
                "sessionLog": [
                    {"summary": oversized_text},
                    {"summary": oversized_text},
                    {"summary": oversized_text},
                    {"summary": oversized_text},
                ],
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(runtime_context_module.RuntimeContextBudgetError):
        await runner.run_turn_output(
            run_id="run_1",
            input_artifact_ids=["prepared.v1"],
            messages=[
                {"seat": "s1", "channel": "public", "text": oversized_text},
                {"seat": "s1", "channel": "public", "text": oversized_text},
            ],
            prepared_bundle_paths=[package],
            current_run_state_path=current_run,
        )

    assert provider.requests == []


def test_run_turn_runner_v1_fallback_compacts_rich_context_to_budget(
    tmp_path,
    monkeypatch,
):
    package = _prepared_session_package(tmp_path)
    oversized_sentinel = "OVERSIZED_V1_FALLBACK_SENTINEL_SHOULD_NOT_APPEAR"
    oversized_text = " ".join([oversized_sentinel] * 400)

    def fail_build(self, **kwargs):
        raise runtime_context_module.RuntimeContextBudgetError(
            token_estimate=100_000,
            max_context_tokens=420,
        )

    monkeypatch.setattr(runtime_context_module.RuntimeContextBuilder, "build", fail_build)
    budget = RuntimeContextBudget(
        max_context_tokens=420,
        max_member_tokens=32,
        max_recent_log_entries=4,
        max_tool_rounds=2,
    )

    resolved = runtime_context_module.RuntimeContextResolver().resolve(
        request=runtime_context_module.RuntimeContextRequest(
            run_id="run_1",
            input_artifact_ids=("prepared.v1",),
            budget=budget,
        ),
        prepared_package_paths=[package],
        current_run_state={
            "position": {"scene": "scene_gate", "description": oversized_text},
            "tableState": {"notes": oversized_text},
            "sessionLog": [{"summary": oversized_text}],
        },
        messages=[{"seat": "s1", "channel": "public", "text": oversized_text}],
        tool_results=[{"tool": "read_material", "text": oversized_text}],
    )
    context = resolved.context

    payload = context.to_prompt_payload()
    payload_text = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    assert estimate_tokens(payload) <= budget.max_context_tokens
    assert oversized_sentinel not in payload_text
    assert payload["runId"] == "run_1"
    assert "runtimeContext" in json.dumps({"runtimeContext": payload}, sort_keys=True)
    assert "preparedBundleStaticContext" not in payload_text


@pytest.mark.asyncio
async def test_run_turn_runner_includes_prepared_bundle_context_in_prompt(tmp_path):
    package = _prepared_session_package(tmp_path)
    provider = RecordingProvider()
    runner = RunTurnRunner(provider=provider)

    await runner.run_turn(
        run_id="run_1",
        input_artifact_ids=["prepared.storm-gate"],
        messages=[{"seat": "s1", "channel": "public", "text": "I inspect scene_gate."}],
        prepared_bundle_paths=[package],
        current_run_state_path=_write_json(
            tmp_path / "current.run.json",
            current_artifact_package_run_state(),
        ),
    )

    runtime_context = _runtime_context_payload(provider.requests[0].messages)
    assert runtime_context["sourceArtifacts"][0]["artifactId"] == "prepared.storm-gate"
    assert runtime_context["currentScene"]["summary"] == "Storm Gate current scene"
    assert runtime_context["selectedEntities"][0]["id"] == "scene_gate"


@pytest.mark.asyncio
async def test_run_turn_runner_keeps_prepared_context_as_stable_prompt_prefix(tmp_path):
    package = _prepared_session_package(tmp_path)
    first_run = tmp_path / "first.run.json"
    first_run.write_text(
        json.dumps(
            {
                "meta": {"campaignId": "camp1", "schemaVersion": "0.1"},
                "activeScenario": {"scenarioId": "demo"},
                "worldState": {"overlay": {}},
                "position": {"scene": "first", "location": "first chamber"},
            }
        ),
        encoding="utf-8",
    )
    second_run = tmp_path / "second.run.json"
    second_run.write_text(
        json.dumps(
            {
                "meta": {"campaignId": "camp1", "schemaVersion": "0.1"},
                "activeScenario": {"scenarioId": "demo"},
                "worldState": {"overlay": {}},
                "position": {"scene": "second", "location": "second chamber"},
            }
        ),
        encoding="utf-8",
    )
    provider = RecordingProvider()
    runner = RunTurnRunner(provider=provider)

    await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=["prepared.storm-gate", "run_art_1"],
        messages=[{"seat": "s1", "channel": "public", "text": "I listen."}],
        prepared_bundle_paths=[package],
        current_run_state_path=first_run,
    )
    await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=["prepared.storm-gate", "run_art_2"],
        messages=[{"seat": "s1", "channel": "public", "text": "I move."}],
        prepared_bundle_paths=[package],
        current_run_state_path=second_run,
    )

    first_messages = provider.requests[0].messages
    second_messages = provider.requests[1].messages
    assert len(first_messages) == 2
    assert first_messages[0] == second_messages[0]
    first_context = _runtime_context_payload(first_messages)
    second_context = _runtime_context_payload(second_messages)
    source_text = json.dumps(
        first_context["sourceArtifacts"],
        ensure_ascii=False,
        sort_keys=True,
    )
    assert first_context["sourceArtifacts"] == second_context["sourceArtifacts"]
    assert first_context["runId"] == "run_1"
    assert "preparedBundleStaticContext" not in first_messages[1]["content"]
    assert "prepared.storm-gate" in source_text
    assert "prepared-session" in source_text
    assert "first chamber" not in source_text
    assert "second chamber" not in source_text
    assert first_context["currentPosition"]["location"] == "first chamber"
    assert second_context["currentPosition"]["location"] == "second chamber"
    assert first_context["currentPosition"] != second_context["currentPosition"]


@pytest.mark.asyncio
async def test_run_turn_runner_includes_vendored_rule_package_index_in_prompt(tmp_path):
    package = _prepared_session_package(tmp_path, read_first_rule_only=True)
    provider = RecordingProvider()
    runner = RunTurnRunner(provider=provider)

    await runner.run_turn(
        run_id="run_1",
        input_artifact_ids=["prepared.storm-gate"],
        messages=[{"seat": "s1", "channel": "public", "text": "I test the lock."}],
        prepared_bundle_paths=[package],
    )

    runtime_context = _runtime_context_payload(provider.requests[0].messages)
    assert runtime_context["ruleContext"]["packageId"] == "obsidian-d6"
    assert runtime_context["ruleContext"]["controlledPaths"] == ["party.*.stats.hp"]
    assert runtime_context["ruleContext"]["memberId"] == "rule.manifest"


@pytest.mark.asyncio
async def test_run_turn_runner_prompt_treats_private_seat_context_as_private_by_seat(
    tmp_path,
):
    package = _prepared_session_package(tmp_path)
    provider = RecordingProvider()
    runner = RunTurnRunner(provider=provider)

    await runner.run_turn(
        run_id="run_1",
        input_artifact_ids=["prepared.storm-gate"],
        messages=[{"seat": "s1", "channel": "public", "text": "I listen."}],
        prepared_bundle_paths=[package],
    )

    system_content = provider.requests[0].messages[0]["content"]
    user_content = provider.requests[0].messages[1]["content"]
    assert "PRIVATE_S1_SENTINEL" in user_content
    assert "Secret objectives are private per seat" in system_content
    assert "〔私·sN〕" in system_content
    assert "Do not reveal private seat content in public output" in system_content


@pytest.mark.asyncio
async def test_run_turn_runner_stamps_private_output_with_selected_owner_seat(
    tmp_path,
):
    package = _prepared_session_package(tmp_path)
    provider = RecordingProvider(
        json.dumps(
            {
                "deliveries": [
                    {
                        "audience": "private",
                        "seatKeys": ["s2"],
                        "text": "This came from the s1 private context.",
                    }
                ]
            },
            ensure_ascii=False,
        )
    )
    runner = RunTurnRunner(provider=provider)

    output = await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=["prepared.storm-gate"],
        messages=[{"seat": "s1", "channel": "public", "text": "I listen."}],
        prepared_bundle_paths=[package],
    )

    private = output.envelopes[0]
    assert private.kind == "private"
    assert private.seat_keys == ["s2"]
    assert private.owner_seat_id == "s1"
    assert output.seat_authorization is not None
    assert "s1" in output.seat_authorization.known_seats


@pytest.mark.asyncio
async def test_run_turn_runner_stamps_visibility_authorized_private_output_without_payload_seat_id(
    tmp_path,
):
    package = _prepared_session_package(
        tmp_path,
        private_s1_member_id="private.s1.notes",
        read_first_private_seats=True,
        private_s1_missing_seat_id=True,
    )
    provider = RecordingProvider(
        json.dumps(
            {
                "deliveries": [
                    {
                        "audience": "private",
                        "seatKeys": ["s2"],
                        "text": "This came from a seat-visible s1 private context.",
                    }
                ]
            },
            ensure_ascii=False,
        )
    )
    runner = RunTurnRunner(provider=provider)

    output = await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=["prepared.storm-gate"],
        messages=[{"seat": "s1", "channel": "public", "text": "I listen."}],
        prepared_bundle_paths=[package],
    )

    private = output.envelopes[0]
    assert private.kind == "private"
    assert private.seat_keys == ["s2"]
    assert private.owner_seat_id == "s1"


@pytest.mark.asyncio
async def test_run_turn_runner_withholds_public_output_that_reveals_private_context(
    tmp_path,
):
    package = _prepared_session_package(tmp_path)
    provider = RecordingProvider(
        json.dumps(
            {
                "deliveries": [
                    {
                        "audience": "public",
                        "text": "PRIVATE_S1_SENTINEL",
                    }
                ],
                "runStatePatch": {
                    "edits": [
                        {
                            "op": "set",
                            "path": "position.location",
                            "value": "leaked-private-location",
                        }
                    ]
                },
            },
            ensure_ascii=False,
        )
    )
    runner = RunTurnRunner(provider=provider)

    output = await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=["prepared.storm-gate"],
        messages=[{"seat": "s1", "channel": "public", "text": "I listen."}],
        prepared_bundle_paths=[package],
    )

    assert [envelope.kind for envelope in output.envelopes] == ["gm-only"]
    assert "PRIVATE_S1_SENTINEL" not in output.envelopes[0].text
    assert output.run_state_patch is None
    assert output.numeric_fallback_trace == []


@pytest.mark.asyncio
async def test_run_turn_runner_withholds_patch_that_reveals_private_context(
    tmp_path,
):
    package = _prepared_session_package(tmp_path)
    provider = RecordingProvider(
        json.dumps(
            {
                "deliveries": [
                    {
                        "audience": "public",
                        "text": "No visible leak.",
                    }
                ],
                "runStatePatch": {
                    "edits": [
                        {
                            "op": "set",
                            "path": "worldState.overlay.secret",
                            "value": "PRIVATE_S1_SENTINEL",
                        }
                    ]
                },
            },
            ensure_ascii=False,
        )
    )
    runner = RunTurnRunner(provider=provider)

    output = await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=["prepared.storm-gate"],
        messages=[{"seat": "s1", "channel": "public", "text": "I listen."}],
        prepared_bundle_paths=[package],
    )

    assert [envelope.kind for envelope in output.envelopes] == ["gm-only"]
    assert "PRIVATE_S1_SENTINEL" not in output.envelopes[0].text
    assert output.run_state_patch is None
    assert output.numeric_fallback_trace == []


@pytest.mark.asyncio
async def test_run_turn_runner_prompt_describes_internal_patch_contract(tmp_path):
    provider = RecordingProvider()
    runner = RunTurnRunner(provider=provider)

    await runner.run_turn(
        run_id="run_1",
        input_artifact_ids=["art_1"],
        messages=[{"seat": "s1", "channel": "public", "text": "I listen."}],
    )

    system_content = provider.requests[0].messages[0]["content"]
    assert "trpg-run-state-patch" in system_content
    assert "worldState.overlay" in system_content
    assert "ruleTrace" in system_content
    assert "append one internal ```trpg-run-state-patch fenced JSON object" in system_content
    assert "resolve_numeric" in system_content
    assert "authoritative state to resolve_rule automatically" in system_content
    assert "Do not invent random numbers" in system_content
    assert "Do not include the patch text in player-facing narration" in system_content
    assert "Do not patch activeScenario, meta, manifest, scenario, or session" in system_content


@pytest.mark.asyncio
async def test_run_turn_runner_prompt_includes_source_profile_run_discipline(tmp_path):
    provider = RecordingProvider()
    runner = RunTurnRunner(provider=provider)

    await runner.run_turn(
        run_id="run_1",
        input_artifact_ids=["art_1"],
        messages=[{"seat": "s1", "channel": "public", "text": "I wait."}],
    )

    system_content = provider.requests[0].messages[0]["content"]
    assert "先模拟，后呈现" in system_content or "simulate before presenting" in system_content
    assert "resolve_rule" in system_content
    assert "Do not calculate heavy rule outcomes yourself" in system_content
    assert "public/private/audit" in system_content


@pytest.mark.asyncio
async def test_run_turn_runner_persists_world_tick_patch_without_private_leak(tmp_path):
    provider = RecordingProvider(
        json.dumps(
            {
                "deliveries": [{"audience": "public", "text": "The clock advances."}],
                "runStatePatch": {
                    "edits": [
                        {
                            "op": "add",
                            "path": "worldState.overlay.clocks",
                            "value": {"id": "storm", "ticks": 1},
                        },
                        {
                            "op": "add",
                            "path": "sessionLog",
                            "value": {"recap": "The storm clock advanced."},
                        },
                    ]
                },
            },
            ensure_ascii=False,
        )
    )
    output = await RunTurnRunner(provider=provider).run_turn_output(
        run_id="run_1",
        input_artifact_ids=[],
        messages=[{"seat": None, "channel": "public", "text": "I wait."}],
    )

    assert output.envelopes[0].kind == "public"
    assert output.run_state_patch["edits"][0]["path"] == "worldState.overlay.clocks"
    assert "private" not in output.envelopes[0].text.casefold()


@pytest.mark.asyncio
async def test_run_turn_runner_lets_model_request_material_before_narrating(tmp_path):
    package = _prepared_session_package(tmp_path)
    provider = SequencedProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "req_1",
                            "tool": "read_material",
                            "materialRef": {
                                "kind": "artifact",
                                "artifactId": "art_source",
                            },
                            "reason": "Need the referenced rule note before resolving the action.",
                        }
                    ]
                }
            ),
            "The lens follows the eclipse rule from the note.",
        ]
    )
    tool_calls = []

    def read_material(request: dict) -> dict:
        tool_calls.append(request)
        return {
            "requestId": request["id"],
            "status": "readable",
            "artifactId": request["materialRef"]["artifactId"],
            "text": "When the lens is raised during an eclipse, shadows answer first.",
        }

    runner = RunTurnRunner(provider=provider, material_reader=read_material)

    output = await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=["prepared.storm-gate", "art_source"],
        messages=[{"seat": "s1", "channel": "public", "text": "I raise the lens."}],
        prepared_bundle_paths=[package],
    )

    assert len(provider.requests) == 2
    assert tool_calls == [
        {
            "id": "req_1",
            "tool": "read_material",
            "materialRef": {
                "kind": "artifact",
                "artifactId": "art_source",
            },
            "reason": "Need the referenced rule note before resolving the action.",
        }
    ]
    second_prompt = provider.requests[1].messages[1]["content"]
    assert "toolResults" in second_prompt
    assert "shadows answer first" in second_prompt
    assert output.envelopes[0].kind == "public"
    assert output.envelopes[0].text == "The lens follows the eclipse rule from the note."


@pytest.mark.asyncio
async def test_run_turn_runner_lets_model_request_web_search_before_narrating(tmp_path):
    package = _prepared_session_package(tmp_path)
    provider = SequencedProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "req_search",
                            "tool": "search_web",
                            "query": "lunar eclipse omen folklore clocktower",
                            "reason": "Need a reference before resolving the improvised action.",
                        }
                    ]
                }
            ),
            "The clocktower omen resolves into three delayed chimes.",
        ]
    )
    search_calls = []

    def search_web(request: dict) -> dict:
        search_calls.append(request)
        return {
            "requestId": request["id"],
            "tool": "search_web",
            "status": "ok",
            "query": request["query"],
            "results": [
                {
                    "title": "Eclipse Omens",
                    "url": "https://example.test/eclipse-omens",
                    "snippet": "Eclipse folklore often frames delayed bells as warnings.",
                }
            ],
        }

    runner = RunTurnRunner(provider=provider, web_searcher=search_web)

    output = await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=["prepared.storm-gate"],
        messages=[
            {
                "seat": "s1",
                "channel": "public",
                "text": "我按某个民俗里的月食钟楼传说去敲钟。",
            }
        ],
        prepared_bundle_paths=[package],
    )

    assert len(provider.requests) == 2
    assert search_calls == [
        {
            "id": "req_search",
            "tool": "search_web",
            "query": "lunar eclipse omen folklore clocktower",
            "reason": "Need a reference before resolving the improvised action.",
        }
    ]
    second_prompt = provider.requests[1].messages[1]["content"]
    assert "我按某个民俗里的月食钟楼传说去敲钟" in second_prompt
    assert "toolResults" in second_prompt
    assert "Eclipse folklore often frames delayed bells" in second_prompt
    assert output.envelopes[0].kind == "public"
    assert output.envelopes[0].text == "The clocktower omen resolves into three delayed chimes."


@pytest.mark.asyncio
async def test_run_turn_runner_lets_model_request_rule_resolution_before_narrating(tmp_path):
    package = write_obsidian_prepared_session_rule_package(
        tmp_path / "obsidian-d6-prepared.artifact-package.zip"
    )
    provider = SequencedProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "req_rule",
                            "tool": "resolve_rule",
                            "package": "obsidian-d6",
                            "request": {
                                "kind": "check",
                                "actor": "pc1",
                                "stat": "nerve",
                                "rollTotal": 11,
                            },
                            "state": {
                                "position": {"scene": "opening"},
                                "worldState": {"overlay": {}},
                            },
                            "reason": "Need the rule package result before narrating the lock test.",
                        }
                    ]
                }
            ),
            "The lock gives way cleanly.",
        ]
    )
    runner = RunTurnRunner(provider=provider)

    output = await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=["obsidian-d6"],
        messages=[{"seat": "s1", "channel": "public", "text": "I test the lock."}],
        prepared_bundle_paths=[package],
    )

    assert len(provider.requests) == 2
    second_prompt = provider.requests[1].messages[1]["content"]
    assert "toolResults" in second_prompt
    assert "req_rule" in second_prompt
    assert "clean-success" in second_prompt
    assert "opening" not in second_prompt
    assert output.envelopes[0].kind == "public"
    assert output.envelopes[0].text == "The lock gives way cleanly."


@pytest.mark.asyncio
async def test_rule_resolver_state_comes_from_service_not_model(tmp_path):
    package = write_prepared_session_rule_package(
        tmp_path / "echo-state-prepared.artifact-package.zip",
        package_id="echo-state",
        title="Echo State",
        entry_text=(
            "def resolve(request, state):\n"
            "    return {\n"
            "        'summary': 'echo',\n"
            "        'echo_state_keys': sorted(state.keys()),\n"
            "        'echo_hp': state.get('party', [{}])[0].get('stats', {}).get('hp'),\n"
            "    }\n"
        ),
        controlled_paths=["party.*.stats.hp"],
        request_schema={"type": "object", "properties": {"kind": {"type": "string"}}},
        result_schema={
            "type": "object",
            "properties": {
                "summary": {"type": "string"},
                "echo_state_keys": {"type": "array", "items": {"type": "string"}},
                "echo_hp": {"type": "integer"},
            },
        },
    )
    current_run = _write_json(
        tmp_path / "current.run.json",
        {
            **_runner_validation_state(),
            "privateLog": [{"text": "keep private"}],
            "sessionLog": [{"seq": 1, "summary": "A prior public beat."}],
        },
    )
    provider = SequencedProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "req_rule",
                            "tool": "resolve_rule",
                            "package": "echo-state",
                            "request": {"kind": "check"},
                            "state": {
                                "party": [{"stats": {"hp": 99}}],
                                "privateLog": [{"text": "model leak"}],
                                "sessionLog": [{"seq": 999}],
                            },
                        }
                    ]
                }
            ),
            "The service-resolved rule result is ready.",
        ]
    )

    output = await RunTurnRunner(provider=provider).run_turn_output(
        run_id="run_1",
        input_artifact_ids=["echo-state"],
        messages=[{"seat": "s1", "channel": "public", "text": "Resolve the check."}],
        prepared_bundle_paths=[package],
        current_run_state_path=current_run,
    )

    tool_results = _runtime_context_payload(provider.requests[1].messages)["toolResults"]
    result = tool_results[0]["result"]
    assert result["echo_hp"] == 5
    assert "privateLog" not in result["echo_state_keys"]
    assert "sessionLog" not in result["echo_state_keys"]
    assert output.envelopes[0].text == "The service-resolved rule result is ready."


@pytest.mark.asyncio
async def test_run_turn_runner_allows_chained_model_tool_requests(tmp_path):
    package = write_obsidian_prepared_session_rule_package(
        tmp_path / "obsidian-d6-prepared.artifact-package.zip",
        include_edits=True,
    )
    provider = SequencedProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "req_search",
                            "tool": "search_web",
                            "query": "rusted observatory lock omen",
                        }
                    ]
                }
            ),
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "req_rule",
                            "tool": "resolve_rule",
                            "package": "obsidian-d6",
                            "request": {
                                "kind": "check",
                                "actor": "pc1",
                                "stat": "nerve",
                                "rollTotal": 12,
                            },
                            "state": {
                                "position": {"scene": "opening"},
                                "worldState": {"overlay": {}},
                            },
                        }
                    ]
                }
            ),
            "The searched omen and clean check open the lock.",
        ]
    )
    search_calls = []

    def search_web(request: dict) -> dict:
        search_calls.append(request)
        return {
            "requestId": request["id"],
            "tool": "search_web",
            "status": "ok",
            "results": [
                {
                    "title": "Rusted Locks",
                    "url": "https://example.test/locks",
                    "snippet": "Rusted observatory locks are read as delayed warnings.",
                }
            ],
        }

    runner = RunTurnRunner(provider=provider, web_searcher=search_web)

    output = await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=["obsidian-d6"],
        messages=[{"seat": "s1", "channel": "public", "text": "I test the lock."}],
        prepared_bundle_paths=[package],
    )

    assert len(provider.requests) == 3
    assert search_calls == [
        {
            "id": "req_search",
            "tool": "search_web",
            "query": "rusted observatory lock omen",
        }
    ]
    third_prompt = provider.requests[2].messages[1]["content"]
    assert "Rusted observatory locks are read as delayed warnings" in third_prompt
    assert "toolResults" in third_prompt
    assert "clean-success" in third_prompt
    assert output.envelopes[0].text == "The searched omen and clean check open the lock."
    assert output.run_state_patch == {
        "edits": [
            {
                "op": "add",
                "path": "worldState.overlay.clocks",
                "value": {"id": "rule-clock", "ticks": 1},
            }
        ],
        "ruleTrace": [
            {
                "requestId": "req_rule",
                "rulePackId": "obsidian-d6",
                "ruleRef": "obsidian-d6.check",
                "trace": {"total": 12},
                "paths": ["worldState.overlay.clocks"],
            }
        ],
    }


@pytest.mark.asyncio
async def test_run_turn_runner_merges_rule_engine_edits_and_trace_into_patch(tmp_path):
    package = write_obsidian_prepared_session_rule_package(
        tmp_path / "obsidian-d6-prepared.artifact-package.zip",
        include_edits=True,
    )
    provider = SequencedProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "req_rule",
                            "tool": "resolve_rule",
                            "package": "obsidian-d6",
                            "request": {
                                "kind": "check",
                                "actor": "pc1",
                                "stat": "nerve",
                                "rollTotal": 12,
                            },
                            "state": {
                                "position": {"scene": "opening"},
                                "worldState": {"overlay": {}},
                            },
                            "reason": "Need the rule package result before narration.",
                        }
                    ]
                }
            ),
            "The lock gives way cleanly.",
        ]
    )
    runner = RunTurnRunner(provider=provider)

    output = await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=["obsidian-d6"],
        messages=[{"seat": "s1", "channel": "public", "text": "I test the lock."}],
        prepared_bundle_paths=[package],
    )

    assert output.envelopes[0].text == "The lock gives way cleanly."
    assert output.run_state_patch == {
        "edits": [
            {
                "op": "add",
                "path": "worldState.overlay.clocks",
                "value": {"id": "rule-clock", "ticks": 1},
            }
        ],
        "ruleTrace": [
            {
                "requestId": "req_rule",
                "rulePackId": "obsidian-d6",
                "ruleRef": "obsidian-d6.check",
                "trace": {"total": 12},
                "paths": ["worldState.overlay.clocks"],
            }
        ],
    }


@pytest.mark.asyncio
async def test_run_turn_runner_preserves_model_rule_trace_when_merging_rule_engine_trace(
    tmp_path,
):
    package = write_obsidian_prepared_session_rule_package(
        tmp_path / "obsidian-d6-prepared.artifact-package.zip",
        include_edits=True,
    )
    provider = SequencedProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "req_rule",
                            "tool": "resolve_rule",
                            "package": "obsidian-d6",
                            "request": {
                                "kind": "check",
                                "actor": "pc1",
                                "stat": "nerve",
                                "rollTotal": 12,
                            },
                            "state": {
                                "position": {"scene": "opening"},
                                "worldState": {"overlay": {}},
                            },
                            "reason": "Need the rule package result before narration.",
                        }
                    ]
                }
            ),
            json.dumps(
                {
                    "deliveries": [
                        {"audience": "public", "text": "The lock gives way cleanly."}
                    ],
                    "runStatePatch": {
                        "ruleTrace": [
                            {
                                "ruleRef": "model.visible-consequence",
                                "trace": {"narrated": "lock opens"},
                            }
                        ]
                    },
                },
                ensure_ascii=False,
            ),
        ]
    )
    runner = RunTurnRunner(provider=provider)

    output = await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=["obsidian-d6"],
        messages=[{"seat": "s1", "channel": "public", "text": "I test the lock."}],
        prepared_bundle_paths=[package],
    )

    assert output.envelopes[0].text == "The lock gives way cleanly."
    assert output.run_state_patch == {
        "edits": [
            {
                "op": "add",
                "path": "worldState.overlay.clocks",
                "value": {"id": "rule-clock", "ticks": 1},
            }
        ],
        "ruleTrace": [
            {
                "ruleRef": "model.visible-consequence",
                "trace": {"narrated": "lock opens"},
            },
            {
                "requestId": "req_rule",
                "rulePackId": "obsidian-d6",
                "ruleRef": "obsidian-d6.check",
                "trace": {"total": 12},
                "paths": ["worldState.overlay.clocks"],
            },
        ],
    }


@pytest.mark.asyncio
async def test_run_turn_runner_repairs_malformed_model_patch_even_with_rule_patch(tmp_path):
    package = write_obsidian_prepared_session_rule_package(
        tmp_path / "obsidian-d6-prepared.artifact-package.zip",
        include_edits=True,
    )
    provider = SequencedProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "req_rule",
                            "tool": "resolve_rule",
                            "package": "obsidian-d6",
                            "request": {
                                "kind": "check",
                                "actor": "pc1",
                                "rollTotal": 12,
                            },
                            "state": {"worldState": {"overlay": {}}},
                            "reason": "Need the rule package result before narration.",
                        }
                    ]
                }
            ),
            "The lock gives way cleanly.\n```trpg-run-state-patch\n{\"edits\":[\n```",
            "The lock gives way cleanly.\n"
            "```trpg-run-state-patch\n"
            '{"edits":[{"op":"set","path":"position.scene","value":"open-door"}]}\n'
            "```",
        ]
    )
    runner = RunTurnRunner(provider=provider)

    output = await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=["obsidian-d6"],
        messages=[{"seat": "s1", "channel": "public", "text": "I test the lock."}],
        prepared_bundle_paths=[package],
    )

    assert len(provider.requests) == 3
    assert output.run_state_patch == {
        "edits": [
            {"op": "set", "path": "position.scene", "value": "open-door"},
            {
                "op": "add",
                "path": "worldState.overlay.clocks",
                "value": {"id": "rule-clock", "ticks": 1},
            },
        ],
        "ruleTrace": [
            {
                "requestId": "req_rule",
                "rulePackId": "obsidian-d6",
                "ruleRef": "obsidian-d6.check",
                "trace": {"total": 12},
                "paths": ["worldState.overlay.clocks"],
            }
        ],
    }


@pytest.mark.asyncio
async def test_run_turn_runner_uses_current_run_state_over_bundle_initial_state(tmp_path):
    package = _prepared_session_package(tmp_path)
    current_run = tmp_path / "current.run.json"
    current_run.write_text(
        json.dumps(
            {
                "meta": {"campaignId": "camp1", "schemaVersion": "0.1"},
                "activeScenario": {"scenarioId": "demo"},
                "worldState": {"overlay": {"clocks": [{"name": "Door", "ticks": 2}]}},
                "position": {"scene": "later", "location": "sealed wing"},
                "sessionLog": [{"turn": 1, "summary": "The sealed wing was opened."}],
            }
        ),
        encoding="utf-8",
    )
    provider = RecordingProvider()
    runner = RunTurnRunner(provider=provider)

    await runner.run_turn(
        run_id="run_1",
        input_artifact_ids=["prepared.storm-gate", "run_art"],
        messages=[{"seat": "s1", "channel": "public", "text": "I inspect the lens."}],
        prepared_bundle_paths=[package],
        current_run_state_path=current_run,
    )

    user_content = provider.requests[0].messages[1]["content"]
    runtime_context = _runtime_context_payload(provider.requests[0].messages)
    assert "sealed wing" in user_content
    assert "The sealed wing was opened." in user_content
    assert runtime_context["currentPosition"] == {
        "scene": "later",
        "location": "sealed wing",
    }


@pytest.mark.asyncio
async def test_run_turn_runner_extracts_patch_without_delivering_it():
    provider = RecordingProvider(
        "〔公开〕The bell advances.\n"
        "```trpg-run-state-patch\n"
        '{"edits":[{"op":"add","path":"worldState.overlay.clocks",'
        '"value":{"id":"bell","ticks":1}}]}\n'
        "```"
    )
    runner = RunTurnRunner(provider=provider)

    output = await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=["run_art"],
        messages=[{"seat": "s1", "channel": "public", "text": "I wait."}],
    )

    assert output.envelopes[0].kind == "public"
    assert output.envelopes[0].text == "The bell advances."
    assert output.run_state_patch == {
        "edits": [
            {
                "op": "add",
                "path": "worldState.overlay.clocks",
                "value": {"id": "bell", "ticks": 1},
            }
        ]
    }


@pytest.mark.asyncio
async def test_run_turn_runner_strips_missing_rule_patch_without_blocking_narration(tmp_path):
    package = write_risk_die_prepared_session_rule_package(
        tmp_path / "risk-die-prepared.artifact-package.zip"
    )
    provider = RecordingProvider(
        json.dumps(
            {
                "deliveries": [
                    {"audience": "public", "text": "The blow lands, but HP is not settled."}
                ],
                "runStatePatch": {
                    "edits": [
                        {
                            "op": "set",
                            "path": "position.scene",
                            "value": "scene_gate",
                        },
                        {"op": "set", "path": "party.0.stats.hp", "value": 4},
                    ],
                    "ruleTrace": [
                        {
                            "ruleRef": "model-authored.damage",
                            "paths": ["party.0.stats.hp"],
                        }
                    ],
                },
            }
        )
    )
    runner = RunTurnRunner(provider=provider)

    output = await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=["risk-die"],
        messages=[{"seat": "s1", "channel": "public", "text": "The foe hits me."}],
        prepared_bundle_paths=[package],
    )

    validation = RunStatePatchValidator().validate(
        run_state=_runner_validation_state(),
        patch=output.run_state_patch,
        context=output.run_state_invariant_context,
    )

    assert output.envelopes[0].text == "The blow lands, but HP is not settled."
    assert output.run_state_patch is not None
    assert output.run_state_patch["edits"] == [
        {
            "op": "set",
            "path": "position.scene",
            "value": "scene_gate",
        }
    ]
    assert {
        "status": "rejected",
        "reason": MISSING_MANDATORY_RULE_CALL,
        "path": "party.0.stats.hp",
    }.items() <= output.run_state_patch["ruleTrace"][-1].items()
    assert validation.ok is True


@pytest.mark.asyncio
async def test_run_turn_runner_marks_ungoverned_numeric_edit_for_fail_loud_validation():
    provider = RecordingProvider(
        json.dumps(
            {
                "deliveries": [
                    {"audience": "public", "text": "The purse is heavier."}
                ],
                "runStatePatch": {
                    "edits": [
                        {"op": "set", "path": "party.0.stats.gold", "value": 50}
                    ]
                },
            }
        )
    )
    runner = RunTurnRunner(provider=provider)

    output = await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=["run_art"],
        messages=[{"seat": "s1", "channel": "public", "text": "I count the coins."}],
    )
    validation = RunStatePatchValidator().validate(
        run_state=_runner_validation_state(),
        patch=output.run_state_patch,
        context=output.run_state_invariant_context,
    )

    assert output.run_state_invariant_context.numeric_edit_paths == frozenset(
        {"party.0.stats.gold"}
    )
    assert output.run_state_invariant_context.numeric_fallback_traces == frozenset()
    assert validation.ok is False
    assert validation.reasons == (MISSING_NUMERIC_RESOLUTION,)
    assert validation.rejected_edits == tuple(output.run_state_patch["edits"])


def test_run_turn_runner_accepts_supplied_verified_numeric_fallback_trace():
    trace = resolve_numeric(
        "uniform(1,100)",
        SeedMaterial(
            run_id="run_1",
            turn_seq=1,
            edit_path="party.0.stats.gold",
            nonce_index=0,
        ),
    ).to_trace()
    patch = {
        "edits": [
            {"op": "set", "path": "party.0.stats.gold", "value": trace["result"]}
        ]
    }
    runner = RunTurnRunner(provider=RecordingProvider())

    output = runner._with_rule_invariant_context(
        RunTurnOutput(
            envelopes=[AudienceEnvelope(kind="public", text="The purse is heavier.")],
            run_state_patch=patch,
            numeric_fallback_trace=[trace],
        ),
        prepared_paths=[],
        tool_results=[],
    )
    validation = RunStatePatchValidator().validate(
        run_state=_runner_validation_state(),
        patch=output.run_state_patch,
        context=output.run_state_invariant_context,
    )

    assert trace["status"] == "fallback-resolved"
    assert "editPath" in trace
    assert output.run_state_invariant_context.numeric_edit_paths == frozenset(
        {"party.0.stats.gold"}
    )
    assert output.run_state_invariant_context.numeric_fallback_traces == frozenset(
        {"party.0.stats.gold"}
    )
    assert validation.ok is True


def test_run_turn_runner_supplied_rejected_numeric_fallback_trace_does_not_authorize_edit():
    trace = resolve_numeric(
        "uniform(100,1)",
        SeedMaterial(
            run_id="run_1",
            turn_seq=1,
            edit_path="party.0.stats.gold",
            nonce_index=0,
        ),
    ).to_trace()
    patch = {"edits": [{"op": "set", "path": "party.0.stats.gold", "value": 50}]}
    runner = RunTurnRunner(provider=RecordingProvider())

    output = runner._with_rule_invariant_context(
        RunTurnOutput(
            envelopes=[AudienceEnvelope(kind="public", text="The purse is heavier.")],
            run_state_patch=patch,
            numeric_fallback_trace=[trace],
        ),
        prepared_paths=[],
        tool_results=[],
    )
    validation = RunStatePatchValidator().validate(
        run_state=_runner_validation_state(),
        patch=output.run_state_patch,
        context=output.run_state_invariant_context,
    )

    assert trace["status"] == "fallback-rejected"
    assert output.run_state_invariant_context.numeric_fallback_traces == frozenset()
    assert validation.ok is False
    assert validation.reasons == (MISSING_NUMERIC_RESOLUTION,)


def test_run_turn_runner_legacy_path_resolved_trace_does_not_authorize_edit():
    patch = {"edits": [{"op": "set", "path": "party.0.stats.gold", "value": 50}]}
    runner = RunTurnRunner(provider=RecordingProvider())

    output = runner._with_rule_invariant_context(
        RunTurnOutput(
            envelopes=[AudienceEnvelope(kind="public", text="The purse is heavier.")],
            run_state_patch=patch,
            numeric_fallback_trace=[
                {
                    "status": "resolved",
                    "path": "party.0.stats.gold",
                    "expression": "uniform(1,100)",
                    "result": 50,
                }
            ],
        ),
        prepared_paths=[],
        tool_results=[],
    )
    validation = RunStatePatchValidator().validate(
        run_state=_runner_validation_state(),
        patch=output.run_state_patch,
        context=output.run_state_invariant_context,
    )

    assert output.run_state_invariant_context.numeric_fallback_traces == frozenset()
    assert validation.ok is False
    assert validation.reasons == (MISSING_NUMERIC_RESOLUTION,)


def test_run_turn_runner_incomplete_resolved_trace_does_not_authorize_edit():
    patch = {"edits": [{"op": "set", "path": "party.0.stats.gold", "value": 50}]}
    runner = RunTurnRunner(provider=RecordingProvider())

    output = runner._with_rule_invariant_context(
        RunTurnOutput(
            envelopes=[AudienceEnvelope(kind="public", text="The purse is heavier.")],
            run_state_patch=patch,
            numeric_fallback_trace=[
                {
                    "status": "fallback-resolved",
                    "editPath": "party.0.stats.gold",
                }
            ],
        ),
        prepared_paths=[],
        tool_results=[],
    )
    validation = RunStatePatchValidator().validate(
        run_state=_runner_validation_state(),
        patch=output.run_state_patch,
        context=output.run_state_invariant_context,
    )

    assert output.run_state_invariant_context.numeric_fallback_traces == frozenset()
    assert validation.ok is False
    assert validation.reasons == (MISSING_NUMERIC_RESOLUTION,)


def test_run_turn_runner_trace_result_must_match_patch_value():
    trace = resolve_numeric(
        "uniform(1,100)",
        SeedMaterial(
            run_id="run_1",
            turn_seq=1,
            edit_path="party.0.stats.gold",
            nonce_index=0,
        ),
    ).to_trace()
    wrong_value = trace["result"] + 1
    patch = {"edits": [{"op": "set", "path": "party.0.stats.gold", "value": wrong_value}]}
    runner = RunTurnRunner(provider=RecordingProvider())

    output = runner._with_rule_invariant_context(
        RunTurnOutput(
            envelopes=[AudienceEnvelope(kind="public", text="The purse is heavier.")],
            run_state_patch=patch,
            numeric_fallback_trace=[trace],
        ),
        prepared_paths=[],
        tool_results=[],
    )
    validation = RunStatePatchValidator().validate(
        run_state=_runner_validation_state(),
        patch=output.run_state_patch,
        context=output.run_state_invariant_context,
    )

    assert output.run_state_invariant_context.numeric_fallback_traces == frozenset()
    assert validation.ok is False
    assert validation.reasons == (MISSING_NUMERIC_RESOLUTION,)


def test_run_turn_runner_trace_seed_must_replay():
    trace = resolve_numeric(
        "uniform(1,100)",
        SeedMaterial(
            run_id="run_1",
            turn_seq=1,
            edit_path="party.0.stats.gold",
            nonce_index=0,
        ),
    ).to_trace()
    trace["seed"] = (
        "sha256:ffffffffffffffffffffffffffffffff"
        "ffffffffffffffffffffffffffffffff:0"
    )
    patch = {
        "edits": [
            {"op": "set", "path": "party.0.stats.gold", "value": trace["result"]}
        ]
    }
    runner = RunTurnRunner(provider=RecordingProvider())

    output = runner._with_rule_invariant_context(
        RunTurnOutput(
            envelopes=[AudienceEnvelope(kind="public", text="The purse is heavier.")],
            run_state_patch=patch,
            numeric_fallback_trace=[trace],
        ),
        prepared_paths=[],
        tool_results=[],
    )
    validation = RunStatePatchValidator().validate(
        run_state=_runner_validation_state(),
        patch=output.run_state_patch,
        context=output.run_state_invariant_context,
    )

    assert output.run_state_invariant_context.numeric_fallback_traces == frozenset()
    assert validation.ok is False
    assert validation.reasons == (MISSING_NUMERIC_RESOLUTION,)


@pytest.mark.asyncio
async def test_run_turn_runner_resolves_numeric_fallback_server_side(tmp_path):
    edit_path = "party.0.stats.gold"
    expected = resolve_numeric(
        "2d6+1",
        SeedMaterial(
            run_id="run_1",
            turn_seq=2,
            edit_path=edit_path,
            nonce_index=0,
        ),
    )
    current_run = _write_json(
        tmp_path / "current.run.json",
        {
            **_runner_validation_state(),
            "sessionLog": [{"seq": 1, "summary": "The first purse count happened."}],
        },
    )
    provider = SequencedProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "n1",
                            "tool": "resolve_numeric",
                            "expression": "2d6+1",
                            "editPath": edit_path,
                        }
                    ]
                }
            ),
            json.dumps(
                {
                    "deliveries": [
                        {
                            "audience": "public",
                            "text": f"The purse total is {expected.result}.",
                        }
                    ],
                    "runStatePatch": {
                        "edits": [
                            {"op": "set", "path": edit_path, "value": expected.result}
                        ]
                    },
                }
            ),
        ]
    )

    output = await RunTurnRunner(provider=provider).run_turn_output(
        run_id="run_1",
        input_artifact_ids=["run_art"],
        messages=[{"seat": "s1", "channel": "public", "text": "I count the coins."}],
        current_run_state_path=current_run,
    )

    assert len(provider.requests) == 2
    tool_results = _runtime_context_payload(provider.requests[1].messages)["toolResults"]
    assert tool_results == [
        {
            "requestId": "n1",
            "tool": "resolve_numeric",
            "status": "fallback-resolved",
            "editPath": edit_path,
            "expression": "2d6+1",
            "result": expected.result,
            "rolls": list(expected.rolls),
        }
    ]
    assert output.numeric_fallback_trace == [expected.to_trace()]
    assert verified_numeric_fallback_trace_paths(
        output.numeric_fallback_trace,
        output.run_state_patch,
    ) == (edit_path,)
    assert output.run_state_invariant_context.numeric_fallback_traces == frozenset(
        {edit_path}
    )
    validation = RunStatePatchValidator().validate(
        run_state=_runner_validation_state(),
        patch=output.run_state_patch,
        context=output.run_state_invariant_context,
    )
    assert validation.ok is True


@pytest.mark.asyncio
async def test_run_turn_runner_ignores_model_reported_numeric_fallback_trace(tmp_path):
    edit_path = "party.0.stats.gold"
    expected = resolve_numeric(
        "2d6+1",
        SeedMaterial(
            run_id="run_1",
            turn_seq=2,
            edit_path=edit_path,
            nonce_index=0,
        ),
    )
    forged = resolve_numeric(
        "2d6+1",
        SeedMaterial(
            run_id="run_1",
            turn_seq=99,
            edit_path="party.0.stats.hp",
            nonce_index=0,
        ),
    ).to_trace()
    current_run = _write_json(
        tmp_path / "current.run.json",
        {
            **_runner_validation_state(),
            "sessionLog": [{"seq": 1, "summary": "The first purse count happened."}],
        },
    )
    provider = SequencedProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "n1",
                            "tool": "resolve_numeric",
                            "expression": "2d6+1",
                            "editPath": edit_path,
                        }
                    ]
                }
            ),
            json.dumps(
                {
                    "deliveries": [
                        {
                            "audience": "public",
                            "text": f"The purse total is {expected.result}.",
                        }
                    ],
                    "numericFallbackTrace": [forged],
                    "runStatePatch": {
                        "edits": [
                            {"op": "set", "path": edit_path, "value": expected.result}
                        ]
                    },
                }
            ),
        ]
    )

    output = await RunTurnRunner(provider=provider).run_turn_output(
        run_id="run_1",
        input_artifact_ids=["run_art"],
        messages=[{"seat": "s1", "channel": "public", "text": "I count the coins."}],
        current_run_state_path=current_run,
    )

    assert output.numeric_fallback_trace == [expected.to_trace()]
    assert output.run_state_invariant_context.numeric_fallback_traces == frozenset(
        {edit_path}
    )
    assert "party.0.stats.hp" not in output.run_state_invariant_context.numeric_fallback_traces


@pytest.mark.asyncio
async def test_run_turn_runner_persists_rule_tool_edits_with_trace(tmp_path):
    package = write_risk_die_prepared_session_rule_package(
        tmp_path / "risk-die-prepared.artifact-package.zip"
    )
    provider = SequencedProvider(
        [
            json.dumps(
                {
                    "toolRequests": [
                        {
                            "id": "req_rule",
                            "tool": "resolve_rule",
                            "package": "risk-die",
                            "request": {"kind": "damage"},
                            "state": {"party": [{"stats": {"hp": 5}}]},
                        }
                    ]
                }
            ),
            json.dumps(
                {
                    "deliveries": [
                        {"audience": "public", "text": "The rule result lowers HP."}
                    ]
                }
            ),
        ]
    )

    def resolve_rule(request: dict) -> dict:
        return {
            "requestId": request["id"],
            "tool": "resolve_rule",
            "status": "ok",
            "package": "risk-die",
            "result": {
                "edits": [
                    {"op": "set", "path": "party.0.stats.hp", "value": 4}
                ],
                "trace": {"ruleRef": "risk-die.damage", "trace": {"outcome": "hit"}},
            },
        }

    runner = RunTurnRunner(provider=provider, rule_resolver=resolve_rule)

    output = await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=["risk-die"],
        messages=[{"seat": "s1", "channel": "public", "text": "The foe hits me."}],
        prepared_bundle_paths=[package],
    )

    validation = RunStatePatchValidator().validate(
        run_state=_runner_validation_state(),
        patch=output.run_state_patch,
        context=output.run_state_invariant_context,
    )

    assert output.run_state_patch == {
        "edits": [{"op": "set", "path": "party.0.stats.hp", "value": 4}],
        "ruleTrace": [
            {
                "requestId": "req_rule",
                "rulePackId": "risk-die",
                "ruleRef": "risk-die.damage",
                "trace": {"outcome": "hit"},
                "paths": ["party.0.stats.hp"],
            }
        ],
    }
    assert output.run_state_invariant_context.rule_controlled_paths == frozenset(
        {"party.*.stats.hp"}
    )
    assert output.run_state_invariant_context.successful_rule_trace_paths == frozenset(
        {"party.0.stats.hp"}
    )
    assert validation.ok is True


@pytest.mark.asyncio
async def test_run_turn_runner_accepts_structured_delivery_envelope():
    provider = RecordingProvider(
        json.dumps(
            {
                "deliveries": [
                    {"audience": "public", "text": "The hall answers aloud."},
                    {
                        "audience": "private",
                        "seatKeys": ["s2"],
                        "text": "Only you hear the second bell.",
                    },
                    {"audience": "gm-only", "text": "Audit note for the host."},
                ],
                "runStatePatch": {
                    "edits": [
                        {
                            "op": "set",
                            "path": "position.scene",
                            "value": "second-bell",
                        }
                    ]
                },
            }
        )
    )
    runner = RunTurnRunner(provider=provider)

    output = await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=["run_art"],
        messages=[{"seat": "s2", "channel": "public", "text": "I listen."}],
    )

    assert output.envelopes[0].kind == "public"
    assert output.envelopes[0].text == "The hall answers aloud."
    assert output.envelopes[1].kind == "private"
    assert output.envelopes[1].seat_keys == ["s2"]
    assert output.envelopes[1].text == "Only you hear the second bell."
    assert output.envelopes[2].kind == "gm-only"
    assert output.run_state_patch == {
        "edits": [
            {"op": "set", "path": "position.scene", "value": "second-bell"}
        ]
    }


@pytest.mark.asyncio
async def test_run_turn_runner_maps_structured_audit_audience_to_gm_only():
    provider = RecordingProvider(
        json.dumps(
            {
                "deliveries": [
                    {
                        "audience": "audit",
                        "text": "Audit note for the host.",
                    }
                ]
            }
        )
    )
    runner = RunTurnRunner(provider=provider)

    output = await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=["run_art"],
        messages=[{"seat": "s1", "channel": "public", "text": "I wait."}],
    )

    assert output.envelopes[0].kind == "gm-only"
    assert output.envelopes[0].text == "Audit note for the host."


@pytest.mark.asyncio
async def test_run_turn_runner_accepts_common_structured_private_target_aliases():
    provider = RecordingProvider(
        json.dumps(
            {
                "deliveries": [
                    {
                        "audience": "private",
                        "target": "s2",
                        "text": "Only you hear the second bell.",
                    }
                ]
            }
        )
    )
    runner = RunTurnRunner(provider=provider)

    output = await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=["run_art"],
        messages=[{"seat": "s2", "channel": "public", "text": "I listen."}],
    )

    assert output.envelopes[0].kind == "private"
    assert output.envelopes[0].seat_keys == ["s2"]
    assert output.envelopes[0].text == "Only you hear the second bell."


@pytest.mark.asyncio
async def test_run_turn_runner_maps_structured_private_pc_targets_to_seats(tmp_path):
    package = _prepared_session_package(
        tmp_path,
        initial_gm_run_state=current_artifact_package_run_state(),
    )
    provider = RecordingProvider(
        json.dumps(
            {
                "deliveries": [
                    {
                        "audience": "private",
                        "pcId": "pc1",
                        "text": "Only Lin sees the keyhole answer.",
                    }
                ]
            }
        )
    )
    runner = RunTurnRunner(provider=provider)

    output = await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=["run_art"],
        messages=[{"seat": "s1", "channel": "public", "text": "I inspect the keyhole."}],
        prepared_bundle_paths=[package],
    )

    assert output.envelopes[0].kind == "private"
    assert output.envelopes[0].seat_keys == ["s1"]
    assert output.envelopes[0].text == "Only Lin sees the keyhole answer."


@pytest.mark.asyncio
async def test_run_turn_runner_maps_structured_audience_pc_list_to_private_seats(tmp_path):
    package = _prepared_session_package(
        tmp_path,
        initial_gm_run_state=current_artifact_package_run_state(),
    )
    provider = RecordingProvider(
        json.dumps(
            {
                "deliveries": [
                    {
                        "audience": ["pc1"],
                        "text": "Only Lin sees the keyhole answer.",
                    }
                ]
            }
        )
    )
    runner = RunTurnRunner(provider=provider)

    output = await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=["run_art"],
        messages=[{"seat": "s1", "channel": "public", "text": "I inspect the keyhole."}],
        prepared_bundle_paths=[package],
    )

    assert output.envelopes[0].kind == "private"
    assert output.envelopes[0].seat_keys == ["s1"]
    assert output.envelopes[0].text == "Only Lin sees the keyhole answer."


@pytest.mark.asyncio
async def test_run_turn_runner_attaches_seat_authorization_from_prepared_paths(monkeypatch):
    context = SimpleNamespace(
        session={
            "seats": [
                {
                    "seatId": "s1",
                    "pcId": "pc1",
                    "secretObjective": {"goal": "keep it hidden"},
                },
                {"seatId": "s2", "pcId": "pc2"},
            ],
            "safety": {"perPlayer": [{"seat": "s2", "lines": ["private line"]}]},
        },
    )
    monkeypatch.setattr(
        run_turn_module,
        "_reject_non_v1_prepared_bundle_paths",
        lambda prepared_paths, **_: None,
    )
    monkeypatch.setattr(
        run_turn_module,
        "_session_context_from_prepared_package",
        lambda prepared_path, **_: context,
    )
    provider = RecordingProvider(
        json.dumps(
            {
                "deliveries": [
                    {
                        "audience": "public",
                        "text": "The room answers.",
                    }
                ]
            }
        )
    )
    runner = RunTurnRunner(provider=provider)

    output = await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=[],
        messages=[],
        prepared_bundle_paths=["prepared-session.zip"],
    )

    assert output.seat_authorization is not None
    assert output.seat_authorization.known_seats == {"s1", "s2"}
    assert output.seat_authorization.owner_seats("secretObjective") == {"s1"}
    assert output.seat_authorization.owner_seats("privateSafety") == {"s2"}


@pytest.mark.asyncio
async def test_run_turn_runner_attaches_seat_authorization_from_renamed_session_member_ids(
    tmp_path,
):
    package, _ = write_prepared_session_package(
        tmp_path / "renamed.artifact-package.zip",
        member_ids={
            "session": "session.renamed",
            "scenario": "scenario.renamed",
            "run_public": "run.renamed-public",
            "run_gm": "run.renamed-gm",
        },
    )
    provider = RecordingProvider(
        json.dumps(
            {
                "deliveries": [
                    {
                        "audience": "public",
                        "text": "The room answers.",
                    }
                ]
            }
        )
    )

    output = await RunTurnRunner(provider=provider).run_turn_output(
        run_id="run_1",
        input_artifact_ids=[],
        messages=[],
        prepared_bundle_paths=[package],
    )

    assert output.seat_authorization is not None
    assert output.seat_authorization.known_seats == {"s1"}


@pytest.mark.asyncio
async def test_run_turn_runner_loads_v2_prepared_package_by_capabilities(tmp_path):
    package = write_v2_prepared_session_package(
        tmp_path / "renamed-v2",
        member_ids={
            "session": "sess.custom",
            "scenario": "scn.custom",
            "run_public": "state.public.custom",
            "run_gm": "state.gm.custom",
        },
        run_state={
            "meta": {"campaignId": "camp_custom", "schemaVersion": "1.0"},
            "worldState": {"overlay": {}},
            "party": [{"id": "pc1", "name": "Lin", "seatId": "s1"}],
            "sessionLog": [],
            "pending": [],
            "focusMemory": [],
        },
    )
    provider = RecordingProvider(
        json.dumps(
            {
                "deliveries": [
                    {
                        "audience": "public",
                        "text": "The room answers.",
                    }
                ]
            }
        )
    )

    output = await RunTurnRunner(provider=provider).run_turn_output(
        run_id="run_1",
        input_artifact_ids=[],
        messages=[],
        prepared_bundle_paths=[package],
    )

    assert output.seat_authorization is not None
    assert output.seat_authorization.known_seats == {"s1"}


@pytest.mark.asyncio
async def test_run_turn_runner_authorizes_known_seats_from_initial_run_state_party(
    tmp_path,
):
    package = _prepared_session_package(
        tmp_path,
        initial_gm_run_state={
            "party": [{"id": "pc1", "name": "Lin", "seatId": "s1"}],
            "sessionLog": [],
        },
    )
    provider = RecordingProvider(
        json.dumps(
            {
                "deliveries": [
                    {
                        "audience": "public",
                        "text": "The room answers.",
                    }
                ]
            }
        )
    )

    output = await RunTurnRunner(provider=provider).run_turn_output(
        run_id="run_1",
        input_artifact_ids=[],
        messages=[],
        prepared_bundle_paths=[package],
    )

    assert output.seat_authorization is not None
    assert output.seat_authorization.known_seats == {"s1"}
    assert output.seat_authorization.owner_seats("secretObjective") == set()


@pytest.mark.asyncio
async def test_run_turn_runner_authorizes_known_seats_from_prepared_artifact_source(
    tmp_path,
):
    package = _prepared_session_package(tmp_path)
    provider = RecordingProvider(
        json.dumps(
            {
                "deliveries": [
                    {
                        "audience": "public",
                        "text": "The room answers.",
                    }
                ]
            }
        )
    )

    output = await RunTurnRunner(provider=provider).run_turn_output(
        run_id="run_1",
        input_artifact_ids=[],
        messages=[],
        prepared_bundle_paths=[package],
        prepared_bundle_sources=[{"prepareSeatBindings": {"200": "s1"}}],
    )

    assert output.seat_authorization is not None
    assert output.seat_authorization.known_seats == {"s1"}
    assert output.seat_authorization.owner_seats("secretObjective") == set()


@pytest.mark.asyncio
async def test_run_turn_runner_repair_path_preserves_seat_authorization_from_renamed_package(
    tmp_path,
):
    package, _ = write_prepared_session_package(
        tmp_path / "renamed-repair.artifact-package.zip",
        member_ids={
            "session": "session.renamed",
            "scenario": "scenario.renamed",
            "run_public": "run.renamed-public",
            "run_gm": "run.renamed-gm",
        },
    )
    provider = SequencedProvider(
        [
            "〔公开〕The bell advances.\n"
            "```trpg-run-state-patch\n"
            '{"edits":['
            "```",
            json.dumps(
                {
                    "deliveries": [
                        {
                            "audience": "public",
                            "text": "The room answers.",
                        },
                        {
                            "audience": "private",
                            "target": "s1",
                            "text": "Only Drake sees it.",
                        },
                    ]
                }
            ),
        ]
    )

    output = await RunTurnRunner(provider=provider).run_turn_output(
        run_id="run_1",
        input_artifact_ids=[],
        messages=[],
        prepared_bundle_paths=[package],
    )

    assert len(provider.requests) == 2
    assert output.seat_authorization is not None
    assert output.seat_authorization.known_seats == {"s1"}
    assert output.envelopes[1].kind == "private"
    assert output.envelopes[1].seat_keys == ["s1"]


@pytest.mark.asyncio
async def test_run_turn_runner_prompt_prefers_structured_delivery_envelope():
    provider = RecordingProvider()
    runner = RunTurnRunner(provider=provider)

    await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=["run_art"],
        messages=[{"seat": "s1", "channel": "public", "text": "I wait."}],
    )

    system_content = provider.requests[0].messages[0]["content"]
    assert "deliveries" in system_content
    assert "seatKeys" in system_content
    assert "runStatePatch" in system_content


@pytest.mark.asyncio
async def test_run_turn_runner_ignores_malformed_patch_without_blocking_visible_output():
    provider = RecordingProvider(
        "〔公开〕The bell advances.\n"
        "```trpg-run-state-patch\n"
        '{"edits":['
        "```"
    )
    runner = RunTurnRunner(provider=provider)

    output = await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=["run_art"],
        messages=[{"seat": "s1", "channel": "public", "text": "I wait."}],
    )

    assert output.envelopes[0].kind == "public"
    assert output.envelopes[0].text == "The bell advances."
    assert output.run_state_patch is None


@pytest.mark.asyncio
async def test_run_turn_runner_replaces_output_that_hits_session_safety_line(tmp_path):
    package = _prepared_session_package(
        tmp_path,
        session_safety={"lines": ["eye injury"], "veils": ["romance"]},
    )
    provider = RecordingProvider("〔公开〕The lens shows an eye injury in detail.")
    runner = RunTurnRunner(provider=provider)

    output = await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=["prepared.storm-gate"],
        messages=[{"seat": "s1", "channel": "public", "text": "I inspect the lens."}],
        prepared_bundle_paths=[package],
    )

    assert output.envelopes[0].kind == "public"
    assert "eye injury" not in output.envelopes[0].text.lower()
    assert "安全" in output.envelopes[0].text


@pytest.mark.asyncio
async def test_run_turn_runner_drops_patch_when_output_hits_session_safety_line(tmp_path):
    package = _prepared_session_package(
        tmp_path,
        session_safety={"lines": ["eye injury"], "veils": ["romance"]},
    )
    provider = RecordingProvider(
        "〔公开〕The lens shows an eye injury in detail.\n"
        "```trpg-run-state-patch\n"
        '{"edits":[{"op":"add","path":"worldState.overlay.events",'
        '"value":{"id":"evt_unsafe","summary":"Eye injury revealed."}}]}\n'
        "```"
    )
    runner = RunTurnRunner(provider=provider)

    output = await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=["prepared.storm-gate"],
        messages=[{"seat": "s1", "channel": "public", "text": "I inspect the lens."}],
        prepared_bundle_paths=[package],
    )

    assert output.envelopes[0].kind == "public"
    assert "eye injury" not in output.envelopes[0].text.lower()
    assert "安全" in output.envelopes[0].text
    assert output.run_state_patch is None


@pytest.mark.asyncio
async def test_run_turn_runner_repairs_malformed_sensitive_audience_label_before_delivery():
    provider = SequencedProvider(
        [
            "〔私·s1 Secret that must not leak.",
            "〔私·s1〕Secret that must not leak.",
        ]
    )
    runner = RunTurnRunner(provider=provider)

    output = await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=["run_art"],
        messages=[{"seat": "s1", "channel": "private", "text": "What do I see?"}],
    )

    assert len(provider.requests) == 2
    assert output.envelopes[0].kind == "private"
    assert output.envelopes[0].seat_keys == ["s1"]
    assert output.envelopes[0].text == "Secret that must not leak."
    repair_prompt = provider.requests[1].messages[1]["content"]
    repair_payload = json.loads(repair_prompt)
    assert repair_payload == {
        "instruction": "Return only the repaired output.",
        "previousOutputExcerpt": "〔私·s1 Secret that must not leak.",
        "previousOutputTruncated": False,
    }


@pytest.mark.asyncio
async def test_run_turn_runner_adds_neutral_notice_when_repair_still_control_shaped():
    control_output = json.dumps(
        {"toolRequests": [{"id": "req_1", "tool": "search_web", "query": "x"}]}
    )
    provider = SequencedProvider([control_output, control_output])
    runner = RunTurnRunner(provider=provider)

    output = await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=["run_art"],
        messages=[{"seat": "s1", "channel": "public", "text": "I wait."}],
    )

    assert len(provider.requests) == 2
    public_texts = [envelope.text for envelope in output.envelopes if envelope.kind == "public"]
    assert public_texts == [
        "GM 正在整理这一段叙事，本轮暂不推进，请稍后再试或重新描述行动。"
    ]
    assert all("toolRequests" not in text for text in public_texts)
    assert any(
        envelope.kind == "gm-only"
        and envelope.text == "Unroutable audience-labelled output withheld."
        for envelope in output.envelopes
    )


@pytest.mark.asyncio
async def test_run_turn_runner_repairs_malformed_run_state_patch_before_persisting():
    provider = SequencedProvider(
        [
            "〔公开〕The bell advances.\n"
            "```trpg-run-state-patch\n"
            '{"edits":['
            "```",
            "〔公开〕The bell advances.\n"
            "```trpg-run-state-patch\n"
            '{"edits":[{"op":"set","path":"position.scene","value":"bell"}]}\n'
            "```",
        ]
    )
    runner = RunTurnRunner(provider=provider)

    output = await runner.run_turn_output(
        run_id="run_1",
        input_artifact_ids=["run_art"],
        messages=[{"seat": "s1", "channel": "public", "text": "I wait."}],
    )

    assert len(provider.requests) == 2
    assert output.envelopes[0].kind == "public"
    assert output.envelopes[0].text == "The bell advances."
    assert output.run_state_patch == {
        "edits": [{"op": "set", "path": "position.scene", "value": "bell"}]
    }
    repair_system = provider.requests[1].messages[0]["content"]
    assert "repair" in repair_system.lower()
    assert "trpg-run-state-patch" in repair_system


def test_split_run_state_patch_ignores_non_object_json_patch():
    visible_text, patch = split_run_state_patch(
        "〔公开〕The bell advances.\n"
        "```trpg-run-state-patch\n"
        '[{"op":"set","path":"position.location","value":"tower"}]\n'
        "```"
    )

    assert visible_text == "〔公开〕The bell advances."
    assert patch is None


def group_message(text: str, user_id: int = 200, message_id: int = 300):
    return normalize_event(
        {
            "post_type": "message",
            "message_type": "group",
            "group_id": 100,
            "user_id": user_id,
            "message_id": message_id,
            "raw_message": text,
        }
    )


@pytest.mark.asyncio
async def test_floor_runtime_resolves_prepared_bundle_paths_for_run_turn(tmp_path):
    package = _prepared_session_package(tmp_path)
    provider = RecordingProvider()
    runtime = FloorRuntime(
        provider=provider,
        input_artifact_ids=["art_1"],
        artifact_path_resolver=lambda artifact_id: package if artifact_id == "art_1" else None,
    )
    await runtime.handle_event(group_message("/join", user_id=200, message_id=700))
    await runtime.handle_event(group_message("I listen.", user_id=200, message_id=701))

    await runtime.handle_event(group_message("/go", user_id=200, message_id=702))

    runtime_context = _runtime_context_payload(provider.requests[0].messages)
    assert runtime_context["sourceArtifacts"][0]["artifactId"] == "prepared.storm-gate"
    assert runtime_context["runStateView"]["messages"] == [
        {"seat": "s1", "channel": "public", "text": "I listen."}
    ]
