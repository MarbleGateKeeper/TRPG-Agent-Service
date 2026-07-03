import json
from datetime import datetime, timezone
from pathlib import Path
from zipfile import ZipFile

import pytest

from trpg_service.ai.providers.base import ModelRequest, ModelResponse
from trpg_service.artifact_packages import (
    ARTIFACT_FORMAT_VERSION,
    PACKAGE_KIND,
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageSpec,
    ArtifactPackageWriter,
    PackageStage,
    VisibilityPolicy,
    VisibilityRule,
)
from trpg_service.runners.rule_tools import resolve_rule_request
from trpg_service.runners.run_context import load_run_state
from trpg_service.runners.run_state_validation import (
    MISSING_MANDATORY_RULE_CALL,
    RUN_STATE_PATCH_FORBIDDEN_PATH,
)
from trpg_service.runners.run_turn import RunTurnRunner
from trpg_service.runners.runtime_context import RuntimeContextBudget, estimate_tokens
from trpg_service.storage.models import ArtifactRecord
from trpg_service.storage.repositories import (
    add_artifact,
    create_run,
    create_table,
    get_artifact,
)
from trpg_service.storage.run_artifacts import (
    register_initial_run_from_prepared_bundle,
    register_next_run_after_turn,
)
from tests.unit.test_run_artifacts import _resolve_test_artifact_path


class RecordingProvider:
    def __init__(self, response_text: str):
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
        index = min(len(self.requests) - 1, len(self.response_texts) - 1)
        return ModelResponse(text=self.response_texts[index])


def _member(
    member_id: str,
    path: str,
    role: str,
    *,
    media_type: str = "application/json",
    visibility: str = "group",
    read_priority: str = "read-first",
    summary: str | None = None,
) -> ArtifactMember:
    return ArtifactMember(
        id=member_id,
        path=path,
        role=role,
        media_type=media_type,
        schema=None,
        sha256="",
        size_bytes=0,
        visibility=visibility,
        summary=summary or member_id,
        read_priority=read_priority,
        chunking=(
            {"strategy": "json-pointer", "maxChunkTokens": 1200}
            if role == "scenario"
            else None
        ),
    )


def _rule_engine_capabilities() -> dict:
    return {
        "runtime": {
            "language": "python",
            "entryMemberId": "dependency.rule.1.entry",
            "timeoutMs": 5000,
            "network": "deny",
            "filesystem": "package-readonly",
        },
        "exports": {
            "resolve": {
                "requestSchemaMemberId": "dependency.rule.1.request-schema",
                "resultSchemaMemberId": "dependency.rule.1.result-schema",
            }
        },
        "controlledPaths": ["party.*.stats.hp"],
    }


def _run_state() -> dict:
    return {
        "meta": {"campaignId": "camp1", "schemaVersion": "0.1"},
        "activeScenario": {"scenarioId": "observatory"},
        "worldState": {"basePins": [], "overlay": {"clocks": []}},
        "position": {"scene": "scene_gate", "location": "gate"},
        "tableState": {"party": [{"pcId": "pc1", "seatId": "s1"}]},
        "party": [
            {
                "id": "pc1",
                "pcId": "pc1",
                "seatId": "s1",
                "stats": {"hp": 5},
                "resourceRanges": {"hp": {"min": 0, "max": 10}},
            }
        ],
        "sessionLog": [{"seq": 1, "recap": "The storm gathered."}],
    }


def _prepared_session_package(
    tmp_path: Path,
    *,
    rule_entry_source: str | None = None,
    include_huge_background: bool = False,
) -> tuple[Path, dict]:
    huge_text = " ".join(["VERY_LARGE_TOWER_SENTINEL"] * 4000)
    private_s1_tail = " ".join(["PRIVATE_S1_TAIL_SENTINEL"] * 800)
    scenario = {
        "id": "scenario.carried",
        "scenes": [
            {
                "id": "scene_gate",
                "summary": "Storm Gate current scene",
                "body": "Rain lashes the gate while the warden waits.",
            },
            {
                "id": "scene_tower",
                "summary": "Remote tower background",
                "body": huge_text,
            },
        ],
        "npcs": [
            {
                "id": "npc_warden",
                "summary": "Warden at the gate",
                "body": "The warden watches the storm gate.",
            }
        ],
    }
    rule_engine = _rule_engine_capabilities()
    dependencies = [
        {
            "role": "rule-engine",
            "package": "risk-die",
            "version": "1.0",
            "file": "deps/risk-die/rule-package.json",
            "members": [
                "deps/risk-die/rule-package.json",
                "deps/risk-die/engine.py",
                "deps/risk-die/request.schema.json",
                "deps/risk-die/result.schema.json",
            ],
            "ruleEngine": rule_engine,
        }
    ]
    manifest = ArtifactManifest(
        artifact_format_version=ARTIFACT_FORMAT_VERSION,
        package_kind=PACKAGE_KIND,
        domain_type="prepared-session",
        schema_version="1.0",
        id="observatory.prepared-session",
        title="Observatory Prepared Session",
        stage=PackageStage(produced_by="prepare", handoff_to="run"),
        primary_member_id="session.public",
        created_at=datetime(2026, 6, 30, tzinfo=timezone.utc),
        source={"type": "integration-test"},
        capabilities={
            "preparedSession": {
                "sessionMemberId": "session.public",
                "scenarioMemberId": "scenario.carried",
                "runPublicMemberId": "run.initial-public",
                "runGmMemberId": "run.initial-gm",
            }
        },
        dependencies=dependencies,
    )
    members = [
        _member("session.public", "content/session-public.json", "session-public"),
        _member("scenario.carried", "content/scenario.json", "scenario"),
        _member("run.initial-public", "runtime/initial-public.json", "run-public"),
        _member(
            "run.initial-gm",
            "runtime/initial-gm.json",
            "run-gm",
            visibility="gm",
        ),
        _member(
            "validation.prepared-session",
            "audit/validation-prepared-session.json",
            "validation-report",
        ),
        _member(
            "session.private-seat-s1",
            "private/session-seat-s1.json",
            "session-seat-private",
            visibility="seat",
            read_priority="on-demand",
            summary="Private seat s1 context.",
        ),
        _member(
            "session.private-seat-s2",
            "private/session-seat-s2.json",
            "session-seat-private",
            visibility="seat",
            read_priority="on-demand",
            summary="Private seat s2 context.",
        ),
        _member(
            "dependency.rule.1.manifest",
            "deps/risk-die/rule-package.json",
            "rule-package-manifest",
        ),
        _member(
            "dependency.rule.1.entry",
            "deps/risk-die/engine.py",
            "rule-entry",
            media_type="text/x-python",
        ),
        _member(
            "dependency.rule.1.request-schema",
            "deps/risk-die/request.schema.json",
            "rule-schema",
            media_type="application/schema+json",
        ),
        _member(
            "dependency.rule.1.result-schema",
            "deps/risk-die/result.schema.json",
            "rule-schema",
            media_type="application/schema+json",
        ),
    ]
    read_on_demand = ["session.private-seat-*"]
    member_contents = {
        "session.public": {
            "meta": {"scenarioId": "observatory"},
            "playerCharacters": [{"id": "pc1", "name": "Lin"}],
            "seats": [{"seatId": "s1", "pcId": "pc1"}],
            "safety": {"lines": [], "veils": []},
        },
        "scenario.carried": scenario,
        "run.initial-public": _run_state(),
        "run.initial-gm": _run_state(),
        "validation.prepared-session": {"ok": True},
        "session.private-seat-s1": {
            "seatId": "s1",
            "seatNotes": "PRIVATE_S1_SENTINEL",
            "tail": private_s1_tail,
        },
        "session.private-seat-s2": {
            "seatId": "s2",
            "seatNotes": "PRIVATE_S2_SENTINEL",
        },
        "dependency.rule.1.manifest": {
            "packageId": "risk-die",
            "abiSummary": {
                "controlledPaths": ["party.*.stats.hp"],
                "exports": {"resolve": {"summary": "Risk die result schema."}},
            },
        },
        "dependency.rule.1.entry": rule_entry_source
        or (
            "def resolve(request, state):\n"
            "    return {\n"
            "        'total': 7,\n"
            "        'edits': [{'op': 'set', 'path': 'party.0.stats.hp', 'value': 4}],\n"
            "        'trace': {'ruleRef': 'risk-die.damage', 'trace': {'total': 7}},\n"
            "    }\n"
        ),
        "dependency.rule.1.request-schema": {
            "type": "object",
            "properties": {"kind": {"type": "string"}},
        },
        "dependency.rule.1.result-schema": {
            "type": "object",
            "required": ["total", "edits", "trace"],
            "properties": {
                "total": {"type": "integer"},
                "edits": {"type": "array"},
                "trace": {"type": "object"},
            },
        },
    }
    if include_huge_background:
        members.append(
            _member(
                "background.optional",
                "content/background-optional.json",
                "background-package",
                read_priority="on-demand",
                summary="Optional large background.",
            )
        )
        read_on_demand.append("background.optional")
        member_contents["background.optional"] = {
            "body": " ".join(["BACKGROUND_OPTIONAL_SENTINEL"] * 6000)
        }
    visibility_rules = [
        VisibilityRule(member="session.public", audience="group"),
        VisibilityRule(member="scenario.carried", audience="group"),
        VisibilityRule(member="run.initial-public", audience="group"),
        VisibilityRule(member="run.initial-gm", audience="gm"),
        VisibilityRule(member="validation.prepared-session", audience="group"),
        VisibilityRule(
            member="session.private-seat-s1",
            audience="seat",
            seat_id="s1",
        ),
        VisibilityRule(
            member="session.private-seat-s2",
            audience="seat",
            seat_id="s2",
        ),
        VisibilityRule(member="dependency.rule.1.*", audience="group"),
        VisibilityRule(member="dependency.rule.1.*", audience="service"),
        VisibilityRule(member="dependency.rule.1.*", audience="audit"),
    ]
    if include_huge_background:
        visibility_rules.append(VisibilityRule(member="background.optional", audience="group"))
    spec = ArtifactPackageSpec(
        manifest=manifest,
        members=members,
        ai_index={
            "readProfiles": {
                "run": {
                    "readFirst": [
                        "session.public",
                        "scenario.carried",
                        "run.initial-public",
                        "run.initial-gm",
                        "validation.prepared-session",
                        "dependency.rule.1.manifest",
                    ],
                    "readOnDemand": read_on_demand,
                    "entityIndex": [
                        {
                            "id": "scene_gate",
                            "type": "scene",
                            "memberId": "scenario.carried",
                            "jsonPointer": "/scenes/0",
                        },
                        {
                            "id": "npc_warden",
                            "type": "npc",
                            "memberId": "scenario.carried",
                            "jsonPointer": "/npcs/0",
                        },
                    ],
                    "chunkRefs": [
                        {
                            "id": "scenario.carried#scene_gate",
                            "memberId": "scenario.carried",
                            "jsonPointer": "/scenes/0",
                            "summary": "Current storm gate scene.",
                        },
                        {
                            "id": "scenario.carried#scene_tower-large",
                            "memberId": "scenario.carried",
                            "jsonPointer": "/scenes/1",
                            "summary": "Large unrelated tower scene.",
                        },
                    ],
                }
            }
        },
        visibility=VisibilityPolicy(default="deny", rules=visibility_rules),
        provenance={"type": "integration-test"},
        member_contents=member_contents,
    )
    package = ArtifactPackageWriter(tmp_path).write(
        spec,
        file_name="observatory.artifact-package.zip",
    ).path
    return package, manifest.to_json_dict()


def _add_prepared_package_artifact(db_session, package: Path, manifest: dict) -> ArtifactRecord:
    return add_artifact(
        db_session,
        ArtifactRecord(
            kind="artifact-package",
            project_id=None,
            path=str(package),
            sha256="a" * 64,
            size_bytes=package.stat().st_size,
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
            source={"type": "integration-test"},
        ),
    )


def _create_run_from_prepared_package(db_session, artifact_root, package: Path, manifest: dict):
    prepared_artifact = _add_prepared_package_artifact(db_session, package, manifest)
    initial_artifact = register_initial_run_from_prepared_bundle(
        session=db_session,
        artifact_root=artifact_root,
        prepared_bundle_path=package,
        prepared_bundle_artifact_id=prepared_artifact.id,
    )
    table = create_table(
        db_session,
        name="Runtime Hardening Table",
        prepared_bundle_artifact_id=prepared_artifact.id,
    )
    return create_run(
        db_session,
        table_id=table.id,
        current_run_artifact_id=initial_artifact.id,
    )


def _create_run_from_state(db_session, tmp_path: Path, run_state: dict):
    current_run = tmp_path / "current.run.json"
    current_run.write_text(json.dumps(run_state), encoding="utf-8")
    artifact = add_artifact(
        db_session,
        ArtifactRecord(
            kind="run-json",
            project_id=None,
            path=str(current_run),
            sha256="b" * 64,
            size_bytes=current_run.stat().st_size,
            schema_name="run-state",
            validation_status="valid",
            validation_report=None,
            bundle_status="not-bundle",
            bundle_manifest=None,
            source={"type": "integration-test"},
        ),
    )
    table = create_table(db_session, name="Runtime Hardening Table")
    return create_run(db_session, table_id=table.id, current_run_artifact_id=artifact.id)


def _read_run_package(path: str | Path) -> dict:
    resolved_path = _resolve_test_artifact_path(path)
    with ZipFile(resolved_path, "r") as archive:
        gm_state_text = archive.read("runtime/current-gm.json").decode("utf-8")
        public_log_text = archive.read("runtime/session-log-public.json").decode("utf-8")
        return {
            "gm_state": load_run_state(resolved_path),
            "gm_overlay": json.loads(gm_state_text),
            "gm_state_text": gm_state_text,
            "public_log": json.loads(public_log_text),
            "public_log_text": public_log_text,
            "patch_trace": json.loads(archive.read("audit/patch-trace.json").decode("utf-8")),
        }


def _persisted_artifact(db_session, result):
    assert result is not None
    assert result.artifact_id is not None
    artifact = get_artifact(db_session, result.artifact_id)
    assert artifact is not None
    return artifact


def _prompt_payload(request: ModelRequest) -> dict:
    return json.loads(request.messages[1]["content"])


@pytest.mark.asyncio
async def test_large_runtime_context_stays_bounded_and_keeps_current_scene(
    monkeypatch,
    tmp_path,
):
    package, _manifest = _prepared_session_package(
        tmp_path,
        include_huge_background=True,
    )
    tight_budget = RuntimeContextBudget(
        max_prompt_tokens=1600,
        max_context_tokens=650,
        max_member_tokens=50,
        max_recent_log_entries=1,
        max_tool_rounds=1,
    )
    monkeypatch.setattr(
        "trpg_service.runners.run_turn.RuntimeContextBudget",
        lambda: tight_budget,
    )
    provider = RecordingProvider(
        json.dumps({"deliveries": [{"audience": "public", "text": "The gate holds."}]})
    )

    await RunTurnRunner(provider=provider).run_turn_output(
        run_id="run_1",
        input_artifact_ids=["observatory.prepared-session"],
        messages=[
            {"seat": "s1", "channel": "public", "text": "I recall the old tower."},
            {"seat": "s1", "channel": "public", "text": "I watch npc_warden."},
        ],
        prepared_bundle_paths=[package],
    )

    payload = _prompt_payload(provider.requests[0])
    prompt_text = json.dumps(provider.requests[0].messages, ensure_ascii=False)
    diagnostics = provider.requests[0].metadata["runtimeContextDiagnostics"]

    assert set(payload) == {"runtimeContext"}
    assert estimate_tokens(payload["runtimeContext"]) <= tight_budget.max_context_tokens
    assert estimate_tokens(provider.requests[0].messages) <= tight_budget.max_prompt_tokens
    assert payload["runtimeContext"]["currentScene"]["id"] == "scene_gate"
    assert payload["runtimeContext"]["runStateView"]["messages"] == [
        {"seat": "s1", "channel": "public", "text": "I watch npc_warden."}
    ]
    assert "scenario.carried" in diagnostics["selected_member_ids"]
    assert any(
        item["member_id"] == "background.optional"
        for item in diagnostics["omitted_members"]
    )
    assert any(
        item["member_id"] == "session.private-seat-s1"
        for item in diagnostics["truncated_members"]
    )
    assert "VERY_LARGE_TOWER_SENTINEL" not in prompt_text
    assert "BACKGROUND_OPTIONAL_SENTINEL" not in prompt_text


@pytest.mark.asyncio
async def test_private_seat_context_does_not_leak_to_public_prompt_or_log(
    db_session,
    artifact_root,
    tmp_path,
):
    package, manifest = _prepared_session_package(tmp_path)
    run = _create_run_from_prepared_package(db_session, artifact_root, package, manifest)
    provider = RecordingProvider(
        json.dumps({"deliveries": [{"audience": "public", "text": "The gate answers."}]})
    )

    output = await RunTurnRunner(provider=provider).run_turn_output(
        run_id=run.id,
        input_artifact_ids=["observatory.prepared-session"],
        messages=[{"seat": "s1", "channel": "public", "text": "I listen."}],
        prepared_bundle_paths=[package],
    )
    next_artifact = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[
            {
                "seat": "s1",
                "channel": "public",
                "text": "I listen.",
                "messageId": "m_listen",
            }
        ],
        envelopes=output.envelopes,
        run_state_patch=output.run_state_patch,
        run_state_invariant_context=output.run_state_invariant_context,
    )
    next_artifact = _persisted_artifact(db_session, next_artifact)

    prompt_text = json.dumps(provider.requests[0].messages, ensure_ascii=False)
    payload = _prompt_payload(provider.requests[0])["runtimeContext"]
    package_contents = _read_run_package(next_artifact.path)

    assert "PRIVATE_S1_SENTINEL" in json.dumps(payload["privateSeatContext"])
    assert "PRIVATE_S2_SENTINEL" not in prompt_text
    assert "PRIVATE_S1_SENTINEL" not in package_contents["public_log_text"]
    assert "PRIVATE_S2_SENTINEL" not in package_contents["public_log_text"]


@pytest.mark.asyncio
async def test_safe_narration_advances_with_rejected_patch_audit_trace(
    db_session,
    artifact_root,
    tmp_path,
):
    run = _create_run_from_state(db_session, tmp_path, _run_state())
    provider = RecordingProvider(
        json.dumps(
            {
                "deliveries": [
                    {"audience": "public", "text": "The door refuses to move."}
                ],
                "runStatePatch": {
                    "edits": [
                        {"op": "set", "path": "meta.schemaVersion", "value": "999"}
                    ]
                },
            }
        )
    )

    output = await RunTurnRunner(provider=provider).run_turn_output(
        run_id=run.id,
        input_artifact_ids=["current-run"],
        messages=[{"seat": "s1", "channel": "public", "text": "I force the door."}],
    )
    next_artifact = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[
            {
                "seat": "s1",
                "channel": "public",
                "text": "I force the door.",
                "messageId": "m_force_door",
            }
        ],
        envelopes=output.envelopes,
        run_state_patch=output.run_state_patch,
        run_state_invariant_context=output.run_state_invariant_context,
    )
    next_artifact = _persisted_artifact(db_session, next_artifact)

    package = _read_run_package(next_artifact.path)

    assert package["gm_state"]["meta"]["schemaVersion"] == "0.1"
    assert package["public_log"][-1]["outputs"] == [
        {"kind": "public", "seatKeys": [], "text": "The door refuses to move."}
    ]
    assert package["patch_trace"][0]["status"] == "rejected"
    assert package["patch_trace"][0]["reasons"] == [RUN_STATE_PATCH_FORBIDDEN_PATH]
    assert package["patch_trace"][0]["rejectedEdits"] == [
        {"op": "set", "path": "meta.schemaVersion"}
    ]


@pytest.mark.asyncio
async def test_rule_governed_numeric_edit_requires_rule_tool_output(
    db_session,
    artifact_root,
    tmp_path,
):
    package, manifest = _prepared_session_package(tmp_path)
    run = _create_run_from_prepared_package(db_session, artifact_root, package, manifest)
    provider = RecordingProvider(
        json.dumps(
            {
                "deliveries": [{"audience": "public", "text": "The blow lands."}],
                "runStatePatch": {
                    "edits": [{"op": "set", "path": "party.0.stats.hp", "value": 4}],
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

    output = await RunTurnRunner(provider=provider).run_turn_output(
        run_id=run.id,
        input_artifact_ids=["observatory.prepared-session"],
        messages=[{"seat": "s1", "channel": "public", "text": "The foe hits me."}],
        prepared_bundle_paths=[package],
    )
    next_artifact = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[
            {
                "seat": "s1",
                "channel": "public",
                "text": "The foe hits me.",
                "messageId": "m_foe_hits",
            }
        ],
        envelopes=output.envelopes,
        run_state_patch={
            "edits": [{"op": "set", "path": "party.0.stats.hp", "value": 4}],
            "ruleTrace": [
                {"ruleRef": "model-authored.damage", "paths": ["party.0.stats.hp"]}
            ],
        },
        run_state_invariant_context=output.run_state_invariant_context,
    )
    next_artifact = _persisted_artifact(db_session, next_artifact)

    assert output.run_state_patch is not None
    assert output.run_state_patch.get("edits") is None
    assert output.run_state_patch["ruleTrace"][-1]["reason"] == MISSING_MANDATORY_RULE_CALL
    package_contents = _read_run_package(next_artifact.path)
    assert package_contents["gm_state"]["party"][0]["stats"]["hp"] == 5
    assert package_contents["patch_trace"][0]["status"] == "rejected"
    assert package_contents["patch_trace"][0]["reasons"] == [MISSING_MANDATORY_RULE_CALL]


@pytest.mark.asyncio
async def test_production_path_persists_missing_rule_audit_from_sanitized_runner_patch(
    db_session,
    artifact_root,
    tmp_path,
):
    package, manifest = _prepared_session_package(tmp_path)
    run = _create_run_from_prepared_package(db_session, artifact_root, package, manifest)
    provider = RecordingProvider(
        json.dumps(
            {
                "deliveries": [{"audience": "public", "text": "The blow lands."}],
                "runStatePatch": {
                    "edits": [{"op": "set", "path": "party.0.stats.hp", "value": 4}]
                },
            }
        )
    )

    output = await RunTurnRunner(provider=provider).run_turn_output(
        run_id=run.id,
        input_artifact_ids=["observatory.prepared-session"],
        messages=[{"seat": "s1", "channel": "public", "text": "The foe hits me."}],
        prepared_bundle_paths=[package],
    )
    next_artifact = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[
            {
                "seat": "s1",
                "channel": "public",
                "text": "The foe hits me.",
                "messageId": "m_foe_hits",
            }
        ],
        envelopes=output.envelopes,
        run_state_patch=output.run_state_patch,
        run_state_invariant_context=output.run_state_invariant_context,
    )
    next_artifact = _persisted_artifact(db_session, next_artifact)

    package_contents = _read_run_package(next_artifact.path)

    assert output.run_state_patch is not None
    assert output.run_state_patch.get("edits") is None
    assert package_contents["gm_state"]["party"][0]["stats"]["hp"] == 5
    assert package_contents["patch_trace"][0]["status"] == "rejected"
    assert package_contents["patch_trace"][0]["reasons"] == [MISSING_MANDATORY_RULE_CALL]
    assert package_contents["patch_trace"][0]["rejectedEdits"] == [
        {"op": "set", "path": "party.0.stats.hp"}
    ]


@pytest.mark.asyncio
async def test_rule_output_schema_failure_does_not_update_run_state(
    db_session,
    artifact_root,
    tmp_path,
):
    package, manifest = _prepared_session_package(
        tmp_path,
        rule_entry_source=(
            "def resolve(request, state):\n"
            "    return {\n"
            "        'total': 'seven',\n"
            "        'edits': [{'op': 'set', 'path': 'party.0.stats.hp', 'value': 1}],\n"
            "        'trace': {'ruleRef': 'risk-die.damage'},\n"
            "    }\n"
        ),
    )
    run = _create_run_from_prepared_package(db_session, artifact_root, package, manifest)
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
                        {
                            "audience": "public",
                            "text": "The rule result fails closed.",
                        }
                    ],
                    "runStatePatch": {
                        "edits": [
                            {"op": "set", "path": "party.0.stats.hp", "value": 1}
                        ]
                    },
                }
            ),
        ]
    )

    output = await RunTurnRunner(provider=provider).run_turn_output(
        run_id=run.id,
        input_artifact_ids=["observatory.prepared-session"],
        messages=[{"seat": "s1", "channel": "public", "text": "Resolve damage."}],
        prepared_bundle_paths=[package],
        current_run_state_path=None,
    )
    rule_result = resolve_rule_request(
        [package],
        {
            "id": "req_rule",
            "package": "risk-die",
            "request": {"kind": "damage"},
            "state": {"party": [{"stats": {"hp": 5}}]},
        },
    )
    next_artifact = register_next_run_after_turn(
        session=db_session,
        artifact_root=artifact_root,
        run_id=run.id,
        messages=[
            {
                "seat": "s1",
                "channel": "public",
                "text": "Resolve damage.",
                "messageId": "m_resolve_damage",
            }
        ],
        envelopes=output.envelopes,
        run_state_patch={
            "edits": [{"op": "set", "path": "party.0.stats.hp", "value": 1}]
        },
        run_state_invariant_context=output.run_state_invariant_context,
    )
    next_artifact = _persisted_artifact(db_session, next_artifact)

    package_contents = _read_run_package(next_artifact.path)

    assert rule_result["status"] == "rule_result_schema_invalid"
    assert "result" not in rule_result
    assert "edits" not in rule_result
    assert output.run_state_patch is not None
    assert output.run_state_patch.get("edits") is None
    assert package_contents["gm_state"]["party"][0]["stats"]["hp"] == 5
    assert package_contents["patch_trace"][0]["reasons"] == [MISSING_MANDATORY_RULE_CALL]
