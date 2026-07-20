from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from trpg_service.artifact_packages import (
    ARTIFACT_FORMAT_VERSION,
    ArtifactManifest,
    ArtifactMember,
    ArtifactPackageSpec,
    ArtifactPackageWriter,
    MemberAudience,
    PackageDependency,
    PackageStage,
    ReadPlanEntry,
    ReadProfile,
)

_CREATED_AT = datetime(2030, 1, 1, tzinfo=UTC)


def write_v2_scenario_package(
    path: Path,
    *,
    scenario: dict | None = None,
    with_quality: bool = False,
    rule_dependency: dict | None = None,
) -> Path:
    scenario_doc = scenario or _default_scenario()
    scenario_id = _scenario_id(scenario_doc)
    dependency_members, dependency_contents, dependencies = _dependency_members(
        rule_dependency,
    )
    quality_members, quality_contents = _quality_members() if with_quality else ([], {})
    entity_index, chunk_refs = _scenario_entity_index(scenario_doc)
    spec = ArtifactPackageSpec(
        manifest=ArtifactManifest(
            artifact_format_version=ARTIFACT_FORMAT_VERSION,
            package_kind="artifact-package",
            domain_type="scenario",
            schema_version="1.0",
            id=scenario_id,
            title=_scenario_title(scenario_doc, scenario_id),
            stage=PackageStage(produced_by="build", handoff_to="prepare"),
            primary_member_id="scenario.main",
            created_at=_CREATED_AT,
            source={"type": "test-builder", "scenarioId": scenario_id},
            capabilities={
                "scenario": {
                    "mainMemberId": "scenario.main",
                    "lobbyMemberId": "scenario.lobby",
                    "playerSetupMemberId": "scenario.player-setup",
                }
            },
            dependencies=dependencies,
        ),
        members=[
            _member(
                "scenario.main",
                "content/scenario.json",
                "scenario",
                "Full scenario document.",
                audiences=_group(),
                schema="scenario",
            ),
            _member(
                "scenario.lobby",
                "content/lobby.json",
                "scenario-lobby",
                "Spoiler-safe lobby context.",
                audiences=_group(),
                schema="scenario-lobby",
            ),
            _member(
                "scenario.player-setup",
                "content/player-setup.json",
                "scenario-player-setup",
                "Player setup inputs.",
                audiences=_group(),
                schema="scenario-player-setup",
            ),
            _member(
                "provenance.build",
                "content/provenance-build.json",
                "provenance",
                "Build-stage provenance.",
                audiences=_audit(),
            ),
            _member(
                "validation.scenario",
                "audit/validation-scenario.json",
                "validation-report",
                "Scenario validation report.",
                audiences=(MemberAudience("audit"), MemberAudience("group")),
            ),
            _member(
                "index.human",
                "content/index.md",
                "human-index",
                "Human-readable package index.",
                audiences=_group(),
                media_type="text/markdown",
            ),
            *quality_members,
            *dependency_members,
        ],
        read_profiles=_scenario_read_profiles(with_quality),
        entity_index=tuple(entity_index),
        chunk_refs=tuple(chunk_refs),
        provenance={"producingStage": "build", "scenarioId": scenario_id},
        member_contents={
            "scenario.main": scenario_doc,
            "scenario.lobby": _scenario_lobby(scenario_doc),
            "scenario.player-setup": _scenario_player_setup(scenario_doc),
            "provenance.build": {"producingStage": "build", "scenarioId": scenario_id},
            "validation.scenario": {"status": "valid", "checks": []},
            "index.human": f"# {scenario_id}\n",
            **quality_contents,
            **dependency_contents,
        },
    )
    return ArtifactPackageWriter(path).write(
        spec,
        file_name=f"{scenario_id}.artifact-package.zip",
    ).path


def write_v2_background_package(
    path: Path,
    *,
    package_id: str = "bg.test",
    title: str = "Test Background",
) -> Path:
    spec = ArtifactPackageSpec(
        manifest=ArtifactManifest(
            artifact_format_version=ARTIFACT_FORMAT_VERSION,
            package_kind="artifact-package",
            domain_type="background-package",
            schema_version="1.0",
            id=package_id,
            title=title,
            stage=PackageStage(produced_by="build", handoff_to="none"),
            primary_member_id="background.main",
            created_at=_CREATED_AT,
            source={"type": "test-builder"},
            capabilities={
                "backgroundPackage": {"mainMemberId": "background.main"}
            },
            dependencies=[],
        ),
        members=[
            _member(
                "background.main",
                "content/background-package.json",
                "background-package",
                "Background package.",
                audiences=_group(),
            )
        ],
        read_profiles={
            "prepare": ReadProfile(
                read=(ReadPlanEntry(ref="background.main", inline="summary"),)
            )
        },
        provenance={"producingStage": "build", "packageId": package_id},
        member_contents={
            "background.main": {
                "meta": {"id": package_id, "title": title},
                "canon": {"places": ["Obsidian Gate"]},
            }
        },
    )
    return ArtifactPackageWriter(path).write(
        spec,
        file_name=f"{package_id}.artifact-package.zip",
    ).path


def write_v2_prepared_session_package(
    path: Path,
    *,
    member_ids: dict[str, str] | None = None,
    private_seats: dict[str, dict] | None = None,
    rule_dependency: dict | None = None,
    run_state: dict | None = None,
) -> Path:
    ids = {
        "session": "session.public",
        "scenario": "scenario.carried",
        "run_public": "run.initial-public",
        "run_gm": "run.initial-gm",
        "validation": "validation.prepared-session",
        "index": "index.human",
        **(member_ids or {}),
    }
    run_state_doc = run_state or _default_run_state()
    dependency_members, dependency_contents, dependencies = _dependency_members(
        rule_dependency,
    )
    private_members: list[ArtifactMember] = []
    private_contents: dict[str, Any] = {}
    for seat_id, payload in sorted((private_seats or {}).items()):
        member_id = f"session.private-seat-{seat_id}"
        private_members.append(
            _member(
                member_id,
                f"private/session-seat-{seat_id}.json",
                "session-seat-private",
                f"Private prepared data for seat {seat_id}.",
                audiences=(MemberAudience("seat", seat_id=seat_id),),
            )
        )
        private_contents[member_id] = payload

    spec = ArtifactPackageSpec(
        manifest=ArtifactManifest(
            artifact_format_version=ARTIFACT_FORMAT_VERSION,
            package_kind="artifact-package",
            domain_type="prepared-session",
            schema_version="1.0",
            id="prepared.test-session",
            title="Prepared Test Session",
            stage=PackageStage(produced_by="prepare", handoff_to="run"),
            primary_member_id=ids["session"],
            created_at=_CREATED_AT,
            source={"type": "test-builder", "sourceScenarioId": "scenario.test"},
            capabilities={
                "preparedSession": {
                    "sessionMemberId": ids["session"],
                    "scenarioMemberId": ids["scenario"],
                    "runPublicMemberId": ids["run_public"],
                    "runGmMemberId": ids["run_gm"],
                }
            },
            dependencies=dependencies,
        ),
        members=[
            _member(
                ids["session"],
                "content/session-public.json",
                "session-public",
                "Public prepared session.",
                audiences=_group(),
            ),
            _member(
                ids["scenario"],
                "content/scenario.json",
                "scenario",
                "Carried scenario for run.",
                audiences=_group(),
            ),
            _member(
                ids["run_public"],
                "runtime/initial-public.json",
                "run-public",
                "Initial public run state.",
                audiences=_group(),
            ),
            _member(
                ids["run_gm"],
                "runtime/initial-gm.json",
                "run-gm",
                "Initial GM run state.",
                audiences=(
                    MemberAudience("gm"),
                    MemberAudience("service"),
                    MemberAudience("audit"),
                ),
            ),
            _member(
                "provenance.prepare",
                "content/provenance-prepare.json",
                "provenance",
                "Prepare-stage provenance.",
                audiences=_audit(),
            ),
            _member(
                ids["validation"],
                "audit/validation-prepared-session.json",
                "validation-report",
                "Prepared-session validation report.",
                audiences=_audit(),
            ),
            _member(
                ids["index"],
                "content/index.md",
                "human-index",
                "Human-readable prepared-session index.",
                audiences=_group(),
                media_type="text/markdown",
            ),
            *private_members,
            *dependency_members,
        ],
        read_profiles={
            "run": ReadProfile(
                read=(
                    ReadPlanEntry(ref=ids["session"], inline="full", max_tokens=2500),
                    ReadPlanEntry(ref=ids["run_gm"], inline="full", max_tokens=3000),
                    ReadPlanEntry(ref=ids["run_public"], inline="summary"),
                    ReadPlanEntry(ref=ids["scenario"], inline="none"),
                ),
                forbidden=("audit.*", ids["index"]),
            ),
            "audit": ReadProfile(
                read=(ReadPlanEntry(ref=ids["validation"], inline="full"),),
            ),
        },
        provenance={"producingStage": "prepare", "sourceScenarioId": "scenario.test"},
        member_contents={
            ids["session"]: _default_session_doc(),
            ids["scenario"]: _default_scenario(),
            ids["run_public"]: _public_run_state(run_state_doc),
            ids["run_gm"]: run_state_doc,
            "provenance.prepare": {
                "producingStage": "prepare",
                "sourceScenarioId": "scenario.test",
            },
            ids["validation"]: {"status": "valid", "checks": []},
            ids["index"]: "# Prepared Test Session\n",
            **private_contents,
            **dependency_contents,
        },
    )
    return ArtifactPackageWriter(path).write(
        spec,
        file_name="prepared.test-session.artifact-package.zip",
    ).path


def write_v2_rule_package(
    path: Path,
    *,
    package_id: str = "test-d6",
    engine_source: str | None = None,
    controlled_paths: tuple[str, ...] = (),
    abi_controlled_paths: tuple[str, ...] = (),
    manifest_path: str = "content/rule-package.json",
    manifest_content: dict[str, Any] | None = None,
    additional_json_members: dict[str, Any] | None = None,
    request_schema: dict[str, Any] | None = None,
    result_schema: dict[str, Any] | None = None,
) -> Path:
    content_members: list[ArtifactMember] = []
    content_by_id: dict[str, Any] = {}
    for index, member_path in enumerate(controlled_paths, start=1):
        member_id = f"rule.content.{index}"
        content_members.append(
            _member(
                member_id,
                member_path,
                _dependency_member_role("rule-engine", member_path, index),
                f"Controlled rule content {member_path}.",
                audiences=_group(),
                media_type=_media_type_for_path(member_path),
            )
        )
        content_by_id[member_id] = f"controlled content for {member_path}"
    for index, (member_path, payload) in enumerate(
        (additional_json_members or {}).items(),
        start=1,
    ):
        member_id = f"rule.json.{index}"
        content_members.append(
            _member(
                member_id,
                member_path,
                "rule-schema",
                f"Rule package JSON document {member_path}.",
                audiences=_group(),
                media_type="application/json",
            )
        )
        content_by_id[member_id] = payload

    rule_engine = {
        "runtime": {
            "entryMemberId": "rule.entry",
            "manifestMemberId": "rule.manifest",
            "docMemberId": "rule.doc",
        },
        "schemas": {
            "resolveRequestMemberId": "rule.resolve-request-schema",
            "resolveResultMemberId": "rule.resolve-result-schema",
        },
    }
    if abi_controlled_paths:
        rule_engine["controlledPaths"] = list(abi_controlled_paths)

    spec = ArtifactPackageSpec(
        manifest=ArtifactManifest(
            artifact_format_version=ARTIFACT_FORMAT_VERSION,
            package_kind="artifact-package",
            domain_type="rule-package",
            schema_version="1.0",
            id=package_id,
            title=package_id,
            stage=PackageStage(produced_by="build", handoff_to="none"),
            primary_member_id="rule.entry",
            created_at=_CREATED_AT,
            source={"type": "test-builder"},
            capabilities={"ruleEngine": rule_engine},
            dependencies=[],
        ),
        members=[
            _member(
                "rule.manifest",
                manifest_path,
                "rule-package-manifest",
                "Rule package manifest.",
                audiences=_group(),
                schema="rule-engine",
            ),
            _member(
                "rule.entry",
                "content/engine.py",
                "rule-entry",
                "Rule engine runtime entry source.",
                audiences=_group(),
                media_type="text/x-python",
            ),
            _member(
                "rule.doc",
                "content/rules.md",
                "rule-doc",
                "Human-readable rule documentation.",
                audiences=_group(),
                media_type="text/markdown",
            ),
            _member(
                "rule.resolve-request-schema",
                "schemas/resolve-request.schema.json",
                "rule-schema",
                "Resolve request schema.",
                audiences=_group(),
                media_type="application/schema+json",
            ),
            _member(
                "rule.resolve-result-schema",
                "schemas/resolve-result.schema.json",
                "rule-schema",
                "Resolve result schema.",
                audiences=_group(),
                media_type="application/schema+json",
            ),
            _member(
                "provenance.build",
                "content/provenance-build.json",
                "provenance",
                "Build-stage provenance.",
                audiences=_audit(),
            ),
            _member(
                "validation.rule-package",
                "audit/validation-rule-package.json",
                "validation-report",
                "Rule package verification report.",
                audiences=(MemberAudience("audit"), MemberAudience("service")),
            ),
            _member(
                "audit.rule-package-verification",
                "audit/rule-package-verification.json",
                "audit-rule-trace",
                "Rule package source verification report.",
                audiences=(MemberAudience("audit"), MemberAudience("service")),
            ),
            _member(
                "index.human",
                "content/index.md",
                "human-index",
                "Human-readable package index.",
                audiences=_group(),
                media_type="text/markdown",
            ),
            *content_members,
        ],
        read_profiles={
            "prepare": ReadProfile(
                read=(
                    ReadPlanEntry(ref="rule.manifest", inline="summary"),
                    ReadPlanEntry(ref="rule.doc", inline="summary"),
                    ReadPlanEntry(ref="rule.resolve-request-schema", inline="summary"),
                    ReadPlanEntry(ref="rule.resolve-result-schema", inline="summary"),
                    ReadPlanEntry(ref="rule.entry", inline="none"),
                )
            ),
            "run": ReadProfile(
                read=(
                    ReadPlanEntry(ref="rule.manifest", inline="summary"),
                    ReadPlanEntry(ref="rule.entry", inline="full", max_tokens=4000),
                    ReadPlanEntry(ref="rule.resolve-request-schema", inline="summary"),
                    ReadPlanEntry(ref="rule.resolve-result-schema", inline="summary"),
                    ReadPlanEntry(ref="rule.doc", inline="none"),
                )
            ),
            "audit": ReadProfile(
                read=(
                    ReadPlanEntry(ref="validation.rule-package", inline="full"),
                    ReadPlanEntry(ref="audit.rule-package-verification", inline="full"),
                )
            ),
        },
        provenance={"producingStage": "build", "packageId": package_id},
        member_contents={
            "rule.manifest": (
                manifest_content
                if manifest_content is not None
                else {"id": package_id, "kind": "rule-package"}
            ),
            "rule.entry": engine_source or _default_engine_source(),
            "rule.doc": "# Rules\n",
            "rule.resolve-request-schema": (
                request_schema if request_schema is not None else {"type": "object"}
            ),
            "rule.resolve-result-schema": (
                result_schema if result_schema is not None else {"type": "object"}
            ),
            "provenance.build": {"producingStage": "build", "packageId": package_id},
            "validation.rule-package": {"status": "valid", "checks": []},
            "audit.rule-package-verification": {"status": "valid", "checks": []},
            "index.human": f"# {package_id} rule package\n",
            **content_by_id,
        },
    )
    return ArtifactPackageWriter(path).write(
        spec,
        file_name=f"{package_id}.artifact-package.zip",
    ).path


def _member(
    member_id: str,
    member_path: str,
    role: str,
    summary: str,
    *,
    audiences: tuple[MemberAudience, ...],
    media_type: str | None = None,
    schema: str | None = None,
) -> ArtifactMember:
    return ArtifactMember(
        id=member_id,
        path=member_path,
        role=role,
        media_type=media_type or _media_type_for_path(member_path),
        schema=schema,
        sha256="",
        size_bytes=0,
        summary=summary,
        audiences=audiences,
    )


def _group() -> tuple[MemberAudience, ...]:
    return (MemberAudience("group"),)


def _audit() -> tuple[MemberAudience, ...]:
    return (MemberAudience("audit"),)


def _default_scenario() -> dict:
    return {
        "meta": {"scenarioId": "scenario.test", "title": "Test Scenario"},
        "scenes": [{"id": "scene.gate", "name": "Obsidian Gate"}],
        "npcs": [{"id": "npc.warden", "name": "Gate Warden", "aliases": ["Warden"]}],
        "playerSetup": {"prompt": "Create a traveler."},
    }


def _default_session_doc() -> dict:
    return {
        "meta": {"scenarioId": "scenario.test"},
        "tableName": "Test Table",
        "playerCharacters": [],
        "seats": [],
        "safety": {"stopSignal": "pause"},
    }


def _default_run_state() -> dict:
    return {
        "meta": {"campaignId": "camp_test", "schemaVersion": "1.0"},
        "worldState": {"overlay": {}},
        "party": [],
        "sessionLog": [],
        "pending": [],
        "focusMemory": [],
    }


def _scenario_id(scenario: dict) -> str:
    meta = scenario.get("meta") if isinstance(scenario.get("meta"), dict) else {}
    value = meta.get("scenarioId") or scenario.get("scenarioId") or "scenario.test"
    return str(value)


def _scenario_title(scenario: dict, fallback: str) -> str:
    meta = scenario.get("meta") if isinstance(scenario.get("meta"), dict) else {}
    value = meta.get("title") or scenario.get("title") or fallback
    return str(value)


def _scenario_lobby(scenario: dict) -> dict:
    return {
        "scenarioId": _scenario_id(scenario),
        "title": _scenario_title(scenario, _scenario_id(scenario)),
    }


def _scenario_player_setup(scenario: dict) -> dict:
    value = scenario.get("playerSetup")
    return value if isinstance(value, dict) else {}


def _quality_members() -> tuple[list[ArtifactMember], dict[str, Any]]:
    members = [
        _member(
            "quality.playability-contract",
            "contract/playability-contract.json",
            "playability-contract",
            "Current playability contract.",
            audiences=_group(),
        ),
        _member(
            "quality.play-unit-graph",
            "design/play-unit-graph.json",
            "play-unit-graph",
            "Current play unit graph.",
            audiences=_group(),
        ),
        _member(
            "quality.semantic-gate-report",
            "quality/semantic-gate-report.json",
            "semantic-gate-report",
            "Complete semantic gate report.",
            audiences=(MemberAudience("audit"), MemberAudience("service")),
        ),
        _member(
            "quality.semantic-gate-summary",
            "quality/semantic-gate-summary.md",
            "semantic-gate-summary",
            "Concise semantic gate summary.",
            audiences=_group(),
            media_type="text/markdown",
        ),
        _member(
            "quality.obligation-index",
            "quality/obligation-index.json",
            "obligation-index",
            "Obligation index.",
            audiences=_group(),
        ),
        _member(
            "quality.generation-contract",
            "generation/generation-contract.json",
            "generation-contract",
            "Generation contract.",
            audiences=_group(),
        ),
    ]
    contents = {
        "quality.playability-contract": {"status": "valid"},
        "quality.play-unit-graph": {"units": []},
        "quality.semantic-gate-report": {"status": "valid"},
        "quality.semantic-gate-summary": "# Semantic Gate Summary\n",
        "quality.obligation-index": {"obligations": {}},
        "quality.generation-contract": {"policy": "none"},
    }
    return members, contents


def _scenario_read_profiles(with_quality: bool) -> dict[str, ReadProfile]:
    prepare_entries = [
        ReadPlanEntry(ref="scenario.lobby", inline="full", max_tokens=2000),
        ReadPlanEntry(ref="scenario.player-setup", inline="full", max_tokens=1500),
        ReadPlanEntry(ref="scenario.main", inline="none"),
    ]
    run_entries = [ReadPlanEntry(ref="scenario.main", inline="summary")]
    audit_entries = [
        ReadPlanEntry(ref="validation.scenario", inline="full"),
        ReadPlanEntry(ref="provenance.build", inline="full"),
    ]
    if with_quality:
        prepare_entries = [
            ReadPlanEntry(
                ref="quality.playability-contract",
                inline="full",
                max_tokens=1200,
            ),
            ReadPlanEntry(
                ref="quality.semantic-gate-summary",
                inline="full",
                max_tokens=800,
            ),
            *prepare_entries,
            ReadPlanEntry(ref="quality.play-unit-graph", inline="none"),
            ReadPlanEntry(ref="quality.generation-contract", inline="none"),
        ]
        run_entries = [
            ReadPlanEntry(ref="quality.playability-contract", inline="summary"),
            ReadPlanEntry(ref="quality.semantic-gate-summary", inline="summary"),
            ReadPlanEntry(ref="quality.play-unit-graph", inline="summary"),
            ReadPlanEntry(ref="quality.obligation-index", inline="summary"),
            ReadPlanEntry(ref="scenario.main", inline="none"),
        ]
        audit_entries.append(
            ReadPlanEntry(ref="quality.semantic-gate-report", inline="full"),
        )
    return {
        "prepare": ReadProfile(read=tuple(prepare_entries)),
        "run": ReadProfile(read=tuple(run_entries)),
        "audit": ReadProfile(read=tuple(audit_entries)),
    }


def _dependency_members(
    rule_dependency: dict | None,
) -> tuple[list[ArtifactMember], dict[str, Any], list[PackageDependency]]:
    if rule_dependency is None:
        return [], {}, []
    package_id = str(
        rule_dependency.get("packageId")
        or rule_dependency.get("package_id")
        or rule_dependency.get("id")
        or "test-d6",
    )
    version = rule_dependency.get("version")
    version = version if isinstance(version, str) else None
    payloads = _dependency_payloads(rule_dependency)
    sha256 = rule_dependency.get("sha256")
    if not isinstance(sha256, str) or len(sha256) != 64:
        sha256 = _sha256_json({"packageId": package_id, "payloads": payloads})
    members: list[ArtifactMember] = []
    contents: dict[str, Any] = {}
    base_id = "dependency.rule.1"
    for index, payload in enumerate(payloads):
        member_id = base_id if index == 0 else f"{base_id}.member.{index}"
        target = payload["target"]
        members.append(
            _member(
                member_id,
                target,
                _dependency_member_role("rule-engine", target, index),
                f"Copied dependency payload {target}.",
                audiences=_group(),
                media_type=_media_type_for_path(target),
            )
        )
        contents[member_id] = payload["content"]
    return (
        members,
        contents,
        [
            PackageDependency(
                role="rule-engine",
                package_id=package_id,
                version=version,
                sha256=sha256,
                member_prefix=base_id,
            )
        ],
    )


def _dependency_payloads(rule_dependency: dict) -> list[dict[str, Any]]:
    raw_members = rule_dependency.get("members")
    if isinstance(raw_members, dict):
        return [
            {"target": str(target), "content": content}
            for target, content in raw_members.items()
        ]
    if isinstance(raw_members, list):
        payloads = []
        for item in raw_members:
            if isinstance(item, dict):
                target = item.get("target") or item.get("path")
                if isinstance(target, str):
                    payloads.append({"target": target, "content": item.get("content", "")})
        if payloads:
            return payloads
    return [
        {
            "target": "dependencies/rule/test-d6/manifest.json",
            "content": {"id": "test-d6", "kind": "rule-package"},
        },
        {
            "target": "dependencies/rule/test-d6/engine.py",
            "content": _default_engine_source(),
        },
        {
            "target": "dependencies/rule/test-d6/rules.md",
            "content": "# Rules\n",
        },
    ]


def _dependency_member_role(dependency_role: str, target: str, index: int) -> str:
    if dependency_role != "rule-engine":
        return "background-package"
    if index == 0:
        return "rule-package-manifest"
    if target.endswith(".py"):
        return "rule-entry"
    if target.endswith(".md"):
        return "rule-doc"
    if target.endswith(".schema.json") or target.endswith(".schema"):
        return "rule-schema"
    return "rule-doc"


def _scenario_entity_index(scenario: dict) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    entities: list[dict[str, Any]] = []
    chunks: list[dict[str, Any]] = []
    for key in ("npcs", "entities", "factions", "locations"):
        value = scenario.get(key)
        if not isinstance(value, list):
            continue
        for index, item in enumerate(value):
            if not isinstance(item, dict):
                continue
            entity_id = item.get("id")
            if not isinstance(entity_id, str) or not entity_id:
                continue
            name = item.get("name") or item.get("displayName") or item.get("title")
            entities.append(
                {
                    "entityId": entity_id,
                    "name": str(name or entity_id),
                    "aliases": item.get("aliases") if isinstance(item.get("aliases"), list) else [],
                    "memberId": "scenario.main",
                    "jsonPath": f"$.{key}[{index}]",
                }
            )
    scenes = scenario.get("scenes")
    if isinstance(scenes, list):
        for index, scene in enumerate(scenes):
            if not isinstance(scene, dict):
                continue
            scene_id = scene.get("id")
            if not isinstance(scene_id, str) or not scene_id:
                continue
            name = scene.get("name") or scene.get("title") or scene_id
            chunks.append(
                {
                    "chunkId": scene_id,
                    "memberId": "scenario.main",
                    "jsonPath": f"$.scenes[{index}]",
                    "summary": str(name),
                }
            )
    return entities, chunks


def _public_run_state(run_state: dict) -> dict:
    public_state = json.loads(json.dumps(run_state, ensure_ascii=False))
    overlay = public_state.get("worldState")
    if isinstance(overlay, dict):
        world_overlay = overlay.get("overlay")
        if isinstance(world_overlay, dict):
            world_overlay.pop("secretObjectives", None)
    return public_state


def _media_type_for_path(path: str) -> str:
    if path.endswith(".json"):
        return "application/json"
    if path.endswith(".md"):
        return "text/markdown"
    if path.endswith(".py"):
        return "text/x-python"
    if path.endswith(".schema.json") or path.endswith(".schema"):
        return "application/schema+json"
    return "application/octet-stream"


def _default_engine_source() -> str:
    return "\n".join(
        [
            "def resolve(request):",
            "    return {'ok': True, 'result': request}",
            "",
        ]
    )


def _sha256_json(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()
