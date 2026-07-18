from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from trpg_service.artifact_packages import (
    ARTIFACT_FORMAT_VERSION,
    PACKAGE_KIND,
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
from trpg_service.content_audiences import member_audiences_from_entries


def _compact_options(options: list[dict], fields: tuple[str, ...]) -> list[dict]:
    return [
        {field: option[field] for field in fields if field in option}
        for option in options
        if isinstance(option, dict)
    ]


def _compact_labeled_items(items: list[dict]) -> list[dict]:
    return _compact_options(
        items,
        (
            "id",
            "title",
            "name",
            "descriptionSpoilerFree",
            "appliesToCasting",
            "where",
            "contact",
        ),
    )


def _compact_table_character_creation(player_setup: dict) -> dict:
    character_creation = player_setup.get("characterCreation")
    if not isinstance(character_creation, dict):
        return {}
    return {
        field: character_creation[field]
        for field in (
            "hardRequirements",
            "recommendedRequirements",
            "statStandard",
            "runtimeExtensible",
            "contentRefs",
        )
        if field in character_creation
    }


def _default_table_casting_option(
    player_setup: dict,
    character_creation: dict,
) -> dict | None:
    if not character_creation:
        return None
    option = {
        "id": "table-self-build",
        "name": "入场角色",
        "kind": "self-build",
        "descriptionSpoilerFree": "按这张桌子的建角标准创建或导入一位角色。",
        "characterCreation": character_creation,
    }
    hard_requirements = character_creation.get("hardRequirements")
    if hard_requirements:
        option["hardRequirements"] = hard_requirements
    recommended_requirements = character_creation.get("recommendedRequirements")
    if recommended_requirements:
        option["recommendedRequirements"] = recommended_requirements
    stat_standard = character_creation.get("statStandard") or player_setup.get(
        "statStandard"
    )
    if stat_standard:
        option["statStandard"] = stat_standard
    content_refs = character_creation.get("contentRefs") or player_setup.get("contentRefs")
    if content_refs:
        option["contentRefs"] = content_refs
    return option


def _compact_world_facts(local_canon: dict) -> list[dict]:
    entities = local_canon.get("entities") if isinstance(local_canon, dict) else None
    if not isinstance(entities, list):
        return []
    compacted = []
    for entity in entities:
        if not isinstance(entity, dict):
            continue
        item = {
            field: entity[field]
            for field in ("id", "name", "type", "summary")
            if isinstance(entity.get(field), str) and entity[field].strip()
        }
        facts = []
        for fact in entity.get("coreFacts") or []:
            if not isinstance(fact, dict):
                continue
            status = fact.get("status")
            if (
                isinstance(status, str)
                and status.strip().casefold()
                in {"pending-review", "draft", "hidden", "secret"}
            ):
                continue
            compact_fact = {
                field: fact[field]
                for field in ("key", "value", "status")
                if isinstance(fact.get(field), str) and fact[field].strip()
            }
            if "key" in compact_fact and "value" in compact_fact:
                facts.append(compact_fact)
        if facts:
            item["coreFacts"] = facts
        if item:
            compacted.append(item)
    return compacted


@dataclass(frozen=True)
class BundleWriter:
    artifact_root: Path

    def scenario_manifest(
        self,
        *,
        scenario_id: str,
        scenario_file: str,
        dependencies: list[dict],
    ) -> dict:
        return {
            "artifactFormatVersion": ARTIFACT_FORMAT_VERSION,
            "packageKind": PACKAGE_KIND,
            "domainType": "scenario",
            "schemaVersion": "0.1",
            "id": scenario_id,
            "stage": {"producedBy": "build", "handoffTo": "prepare"},
            "primaryMemberId": "scenario.main",
            "dependencies": [
                dependency["manifestEntry"] for dependency in dependencies
            ],
            "legacyPrimaryFile": scenario_file,
        }

    def library_manifest(
        self,
        *,
        bundle_type: str,
        package_id: str,
        primary_role: str,
        primary_file: str,
    ) -> dict:
        domain_type = bundle_type
        primary_member_id = (
            "background.main" if domain_type == "background-package" else "rule.entry"
        )
        return {
            "artifactFormatVersion": ARTIFACT_FORMAT_VERSION,
            "packageKind": PACKAGE_KIND,
            "domainType": domain_type,
            "schemaVersion": "0.1",
            "id": package_id,
            "stage": {"producedBy": "build", "handoffTo": "none"},
            "primaryMemberId": primary_member_id,
            "dependencies": [],
            "legacyPrimaryRole": primary_role,
            "legacyPrimaryFile": primary_file,
        }

    def write_scenario_bundle(
        self,
        *,
        seal_id: str,
        safe_id: str,
        manifest: dict,
        scenario_file: str,
        scenario: dict,
        build_provenance: dict,
        dependencies: list[dict],
        playability_snapshot: dict | None = None,
        validation_report: dict | None = None,
    ) -> Path:
        target_dir = self.artifact_root / "scenario" / seal_id
        target_dir.mkdir(parents=True, exist_ok=True)
        dependency_members, dependency_contents, package_dependencies = (
            _dependency_package_members(dependencies)
        )
        quality_payload = _scenario_quality_payload(playability_snapshot)
        entity_index, chunk_refs = _scenario_entity_index(scenario)
        spec = ArtifactPackageSpec(
            manifest=self._artifact_manifest(
                manifest=manifest,
                title=_scenario_title(scenario, safe_id),
                source=self._source(build_provenance),
                capabilities={
                    "scenario": {
                        "mainMemberId": "scenario.main",
                        "lobbyMemberId": "scenario.lobby",
                        "playerSetupMemberId": "scenario.player-setup",
                    },
                },
                dependencies=package_dependencies,
            ),
            members=[
                _member(
                    "scenario.main",
                    "content/scenario.json",
                    "scenario",
                    "application/json",
                    "Full build-stage scenario document.",
                    audiences=_group_audiences(),
                    schema="scenario",
                ),
                _member(
                    "scenario.lobby",
                    "content/lobby.json",
                    "scenario-lobby",
                    "application/json",
                    "Spoiler-safe lobby context for prepare.",
                    audiences=_group_audiences(),
                    schema="scenario-lobby",
                ),
                _member(
                    "scenario.player-setup",
                    "content/player-setup.json",
                    "scenario-player-setup",
                    "application/json",
                    "Player setup inputs for prepare.",
                    audiences=_group_audiences(),
                    schema="scenario-player-setup",
                ),
                _member(
                    "provenance.build",
                    "content/provenance-build.json",
                    "provenance",
                    "application/json",
                    "Build-stage provenance.",
                    audiences=_audit_audiences(),
                ),
                _member(
                    "validation.scenario",
                    "audit/validation-scenario.json",
                    "validation-report",
                    "application/json",
                    "Scenario validation report.",
                    audiences=member_audiences_from_entries(("audit", "group")),
                ),
                _member(
                    "index.human",
                    "content/index.md",
                    "human-index",
                    "text/markdown",
                    "Human-readable package index.",
                    audiences=_group_audiences(),
                ),
                *quality_payload.members,
                *dependency_members,
            ],
            read_profiles=_scenario_read_profiles(quality_payload.member_ids),
            entity_index=tuple(entity_index),
            chunk_refs=tuple(chunk_refs),
            provenance=build_provenance,
            member_contents={
                "scenario.main": scenario,
                "scenario.lobby": scenario_lobby(scenario, safe_id),
                "scenario.player-setup": scenario_player_setup(scenario),
                "provenance.build": build_provenance,
                "validation.scenario": validation_report or {"status": "pending", "checks": []},
                "index.human": self.scenario_index_markdown(safe_id, "content/scenario.json"),
                **quality_payload.contents,
                **dependency_contents,
            },
        )
        written = ArtifactPackageWriter(target_dir).write(
            spec,
            file_name=f"{safe_id}.artifact-package.zip",
        )
        return written.path

    def write_background_package_bundle(
        self,
        *,
        seal_id: str,
        safe_id: str,
        manifest: dict,
        package_file: str,
        package: dict,
        build_provenance: dict,
        validation_report: dict | None = None,
    ) -> Path:
        target_dir = self.artifact_root / "background-package" / seal_id
        target_dir.mkdir(parents=True, exist_ok=True)
        spec = ArtifactPackageSpec(
            manifest=self._artifact_manifest(
                manifest=manifest,
                title=_package_title(package, safe_id),
                source=self._source(build_provenance),
                capabilities={"backgroundPackage": {"mainMemberId": "background.main"}},
                dependencies=[],
            ),
            members=[
                _member(
                    "background.main",
                    "content/background-package.json",
                    "background-package",
                    "application/json",
                    "Background package document.",
                    audiences=_group_audiences(),
                    schema="background-package",
                ),
                _member(
                    "provenance.build",
                    "content/provenance-build.json",
                    "provenance",
                    "application/json",
                    "Build-stage provenance.",
                    audiences=_audit_audiences(),
                ),
                _member(
                    "validation.background-package",
                    "audit/validation-background-package.json",
                    "validation-report",
                    "application/json",
                    "Background package verification report.",
                    audiences=member_audiences_from_entries(("audit", "service")),
                ),
                _member(
                    "index.human",
                    "content/index.md",
                    "human-index",
                    "text/markdown",
                    "Human-readable package index.",
                    audiences=_group_audiences(),
                ),
            ],
            read_profiles={
                "prepare": ReadProfile(
                    read=(ReadPlanEntry(ref="background.main", inline="summary"),)
                ),
                "run": ReadProfile(
                    read=(ReadPlanEntry(ref="background.main", inline="summary"),)
                ),
            },
            provenance=build_provenance,
            member_contents={
                "background.main": package,
                "provenance.build": build_provenance,
                "validation.background-package": validation_report
                or {"status": "pending", "checks": []},
                "index.human": self.library_index_markdown(
                    safe_id,
                    "background-package",
                    "content/background-package.json",
                ),
            },
        )
        written = ArtifactPackageWriter(target_dir).write(
            spec,
            file_name=f"{safe_id}.artifact-package.zip",
        )
        return written.path

    def write_rule_package_bundle(
        self,
        *,
        seal_id: str,
        safe_id: str,
        manifest: dict,
        package_file: str,
        package: dict,
        rules_text: str,
        engine_source: str,
        member_contents: dict[str, str],
        declared_members: list[str],
        build_provenance: dict,
        validation_report: dict | None = None,
        rule_package_verification: dict | None = None,
    ) -> Path:
        target_dir = self.artifact_root / "rule-package" / seal_id
        target_dir.mkdir(parents=True, exist_ok=True)
        request_schema = _schema_or_default(
            package.get("resolveRequestSchema") or package.get("requestSchema")
        )
        result_schema = _schema_or_default(
            package.get("resolveResultSchema") or package.get("resultSchema")
        )
        members = [
            _member(
                "rule.manifest",
                "content/rule-package.json",
                "rule-package-manifest",
                "application/json",
                "Rule package manifest.",
                audiences=_group_audiences(),
                schema="rule-engine",
            ),
            _member(
                "rule.entry",
                "content/engine.py",
                "rule-entry",
                "text/x-python",
                "Rule engine runtime entry source.",
                audiences=_group_audiences(),
            ),
            _member(
                "rule.doc",
                "content/rules.md",
                "rule-doc",
                "text/markdown",
                "Human-readable rule documentation.",
                audiences=_group_audiences(),
            ),
            _member(
                "rule.resolve-request-schema",
                "schemas/resolve-request.schema.json",
                "rule-schema",
                "application/schema+json",
                "Resolve request schema.",
                audiences=_group_audiences(),
            ),
            _member(
                "rule.resolve-result-schema",
                "schemas/resolve-result.schema.json",
                "rule-schema",
                "application/schema+json",
                "Resolve result schema.",
                audiences=_group_audiences(),
            ),
            _member(
                "provenance.build",
                "content/provenance-build.json",
                "provenance",
                "application/json",
                "Build-stage provenance.",
                audiences=_audit_audiences(),
            ),
            _member(
                "validation.rule-package",
                "audit/validation-rule-package.json",
                "validation-report",
                "application/json",
                "Rule package verification report.",
                audiences=member_audiences_from_entries(("audit", "service")),
            ),
            _member(
                "audit.rule-package-verification",
                "audit/rule-package-verification.json",
                "audit-rule-trace",
                "application/json",
                "Rule package source verification report.",
                audiences=member_audiences_from_entries(("audit", "service")),
            ),
            _member(
                "index.human",
                "content/index.md",
                "human-index",
                "text/markdown",
                "Human-readable package index.",
                audiences=_group_audiences(),
            ),
        ]
        content_by_id: dict[str, Any] = {
            "rule.manifest": package,
            "rule.entry": engine_source,
            "rule.doc": rules_text,
            "rule.resolve-request-schema": request_schema,
            "rule.resolve-result-schema": result_schema,
            "provenance.build": build_provenance,
            "validation.rule-package": validation_report
            or {"status": "pending", "checks": []},
            "audit.rule-package-verification": rule_package_verification
            or {"status": "pending", "checks": []},
            "index.human": self.library_index_markdown(
                safe_id,
                "rule-package",
                "content/rule-package.json",
            ),
        }
        for index, declared_member in enumerate(declared_members, start=1):
            if declared_member not in member_contents:
                continue
            member_id = f"rule.content.{index}"
            members.append(
                _member(
                    member_id,
                    declared_member,
                    "rule-doc",
                    _media_type_for_path(declared_member),
                    f"Rule package content member {declared_member}.",
                    audiences=_group_audiences(),
                )
            )
            content_by_id[member_id] = member_contents[declared_member]

        spec = ArtifactPackageSpec(
            manifest=self._artifact_manifest(
                manifest=manifest,
                title=_package_title(package, safe_id),
                source=self._source(build_provenance),
                capabilities={
                    "ruleEngine": {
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
                },
                dependencies=[],
            ),
            members=members,
            read_profiles={
                "prepare": ReadProfile(
                    read=(
                        ReadPlanEntry(ref="rule.manifest", inline="summary"),
                        ReadPlanEntry(ref="rule.doc", inline="summary"),
                        ReadPlanEntry(
                            ref="rule.resolve-request-schema",
                            inline="summary",
                        ),
                        ReadPlanEntry(
                            ref="rule.resolve-result-schema",
                            inline="summary",
                        ),
                        ReadPlanEntry(ref="rule.entry", inline="none"),
                    )
                ),
                "run": ReadProfile(
                    read=(
                        ReadPlanEntry(ref="rule.manifest", inline="summary"),
                        ReadPlanEntry(ref="rule.entry", inline="full", max_tokens=4000),
                        ReadPlanEntry(
                            ref="rule.resolve-request-schema",
                            inline="summary",
                        ),
                        ReadPlanEntry(
                            ref="rule.resolve-result-schema",
                            inline="summary",
                        ),
                        ReadPlanEntry(ref="rule.doc", inline="none"),
                    )
                ),
                "audit": ReadProfile(
                    read=(
                        ReadPlanEntry(ref="validation.rule-package", inline="full"),
                        ReadPlanEntry(
                            ref="audit.rule-package-verification",
                            inline="full",
                        ),
                    )
                ),
            },
            provenance=build_provenance,
            member_contents=content_by_id,
        )
        written = ArtifactPackageWriter(target_dir).write(
            spec,
            file_name=f"{safe_id}.artifact-package.zip",
        )
        return written.path

    def library_index_markdown(
        self,
        safe_id: str,
        bundle_type: str,
        primary_file: str,
    ) -> str:
        return "\n".join(
            [
                f"# {safe_id} {bundle_type}",
                "",
                f"- Primary: `{primary_file}`",
                "- Handoff: standalone build-world library product",
            ]
        )

    def scenario_index_markdown(self, safe_id: str, scenario_file: str) -> str:
        return "\n".join(
            [
                f"# {safe_id} scenario package",
                "",
                f"- Scenario: `{scenario_file}`",
                "- Handoff: build-world -> prepare-world",
            ]
        )

    def _artifact_manifest(
        self,
        *,
        manifest: dict,
        title: str,
        source: dict[str, Any],
        capabilities: dict[str, Any],
        dependencies: list[dict],
    ) -> ArtifactManifest:
        stage = manifest.get("stage") if isinstance(manifest.get("stage"), dict) else {}
        return ArtifactManifest(
            artifact_format_version=ARTIFACT_FORMAT_VERSION,
            package_kind=PACKAGE_KIND,
            domain_type=str(manifest["domainType"]),
            schema_version=str(manifest.get("schemaVersion") or "0.1"),
            id=str(manifest["id"]),
            title=title,
            stage=PackageStage(
                produced_by=str(stage.get("producedBy") or "build"),
                handoff_to=str(stage.get("handoffTo") or "none"),
            ),
            primary_member_id=str(manifest["primaryMemberId"]),
            created_at=datetime.now(UTC),
            source=source,
            capabilities=capabilities,
            dependencies=dependencies,
        )

    def _source(self, provenance: dict) -> dict[str, Any]:
        source = {"type": "build-world-stage"}
        for key in ("draftId", "draftVersion"):
            if key in provenance:
                source[key] = provenance[key]
        return source


def scenario_lobby(scenario: dict, fallback_id: str) -> dict:
    meta = scenario.get("meta") if isinstance(scenario.get("meta"), dict) else {}
    player_setup = (
        scenario.get("playerSetup") if isinstance(scenario.get("playerSetup"), dict) else {}
    )
    table_character_creation = _compact_table_character_creation(player_setup)
    casting_options = _compact_options(
        player_setup.get("castingOptions") or [],
        (
            "id",
            "label",
            "name",
            "kind",
            "descriptionSpoilerFree",
            "hardRequirements",
            "recommendedRequirements",
            "characterCreation",
            "statStandard",
            "entryRefs",
            "strongStartRef",
            "leverage",
            "contentRefs",
            "pregenRef",
        ),
    )
    if not casting_options:
        default_casting = _default_table_casting_option(
            player_setup,
            table_character_creation,
        )
        if default_casting is not None:
            casting_options = [default_casting]
    lobby = {
        "scenarioId": meta.get("scenarioId") or fallback_id,
        "contentMode": meta.get("contentMode", "authored-scenario"),
        "briefSpoilerFree": player_setup.get("briefSpoilerFree", ""),
        "partySize": player_setup.get("partySize", {}),
        "castingOptions": casting_options,
        "difficultyPresets": _compact_options(
            scenario.get("difficultyPresets") or [],
            ("id", "name", "experienceNote"),
        ),
        "optionalRules": _compact_options(
            player_setup.get("optionalRules") or [],
            ("id", "name", "impactSpoilerFree"),
        ),
    }
    if "authorityDistribution" in meta:
        lobby["authorityDistribution"] = meta["authorityDistribution"]
    if "worldGenProtocol" in meta:
        lobby["worldGenProtocol"] = meta["worldGenProtocol"]
    if table_character_creation:
        lobby["characterCreation"] = table_character_creation
    access_points = _compact_labeled_items(scenario.get("accessPoints") or [])
    if access_points:
        lobby["accessPoints"] = access_points
    strong_start = _compact_labeled_items(scenario.get("strongStart") or [])
    if strong_start:
        lobby["strongStart"] = strong_start
    stat_schema = scenario.get("statSchema")
    if isinstance(stat_schema, dict) and stat_schema:
        lobby["statSchema"] = stat_schema
    world_facts = _compact_world_facts(scenario.get("localCanon") or {})
    if world_facts:
        lobby["worldFacts"] = world_facts
    return _strip_secret_objectives(lobby)


def scenario_player_setup(scenario: dict) -> dict:
    selected = {}
    for key in (
        "playerSetup",
        "difficultyPresets",
        "accessPoints",
        "strongStart",
        "statSchema",
    ):
        if key in scenario:
            selected[key] = (
                _safe_player_setup(scenario[key])
                if key == "playerSetup"
                else deepcopy(scenario[key])
            )
    pregen_characters = _safe_pregen_characters(scenario)
    if pregen_characters:
        selected["pregenCharacters"] = pregen_characters
    return selected


def _safe_player_setup(value: Any) -> Any:
    return _strip_secret_objectives(value)


def _strip_secret_objectives(value: Any) -> Any:
    if isinstance(value, dict):
        projected = {}
        for key, nested in value.items():
            if key == "secretObjective":
                continue
            cleaned = _strip_secret_objectives(nested)
            if isinstance(nested, (dict, list)) and nested and not cleaned:
                continue
            projected[key] = cleaned
        return projected
    if isinstance(value, list):
        projected = []
        for nested in value:
            cleaned = _strip_secret_objectives(nested)
            if isinstance(nested, (dict, list)) and nested and not cleaned:
                continue
            projected.append(cleaned)
        return projected
    return deepcopy(value)


def _safe_pregen_characters(scenario: dict) -> dict[str, dict]:
    player_setup = scenario.get("playerSetup")
    options = player_setup.get("castingOptions") if isinstance(player_setup, dict) else None
    if not isinstance(options, list):
        return {}
    references = [
        option.get("pregenRef")
        for option in options
        if isinstance(option, dict)
        and option.get("kind") == "pregen"
        and isinstance(option.get("pregenRef"), str)
    ]
    local_canon = scenario.get("localCanon")
    entities = local_canon.get("entities") if isinstance(local_canon, dict) else None
    if not isinstance(entities, list):
        return {}
    by_id = {
        entity["id"]: entity
        for entity in entities
        if isinstance(entity, dict) and isinstance(entity.get("id"), str)
    }
    projected = {}
    for reference in dict.fromkeys(references):
        entity = by_id.get(reference)
        if entity is None or not isinstance(entity.get("name"), str):
            continue
        sheet = {
            key: deepcopy(entity[key])
            for key in (
                "id",
                "name",
                "summary",
                "attributes",
                "stats",
                "tags",
                "innateAbilities",
                "drives",
                "mechanics",
            )
            if key in entity
        }
        core_facts = entity.get("coreFacts")
        if isinstance(core_facts, list):
            safe_facts = [
                {
                    key: deepcopy(fact[key])
                    for key in ("key", "value", "type")
                    if key in fact
                }
                for fact in core_facts
                if isinstance(fact, dict)
            ]
            if safe_facts:
                sheet["coreFacts"] = safe_facts
        projected[reference] = {
            "name": entity["name"],
            "sheet": _strip_secret_objectives(sheet),
        }
    return projected


def _scenario_entity_index(scenario: dict) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    entity_index: list[dict[str, Any]] = []
    chunk_refs: list[dict[str, Any]] = []
    for key in ("npcs", "entities", "factions", "locations"):
        records = scenario.get(key)
        if not isinstance(records, list):
            continue
        for index, record in enumerate(records):
            if not isinstance(record, dict):
                continue
            entity_id = record.get("id")
            if not isinstance(entity_id, str) or not entity_id.strip():
                continue
            name = record.get("name") or record.get("displayName") or record.get("title")
            entity_index.append(
                {
                    "entityId": entity_id,
                    "name": str(name or entity_id),
                    "aliases": (
                        record.get("aliases")
                        if isinstance(record.get("aliases"), list)
                        else []
                    ),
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
            if not isinstance(scene_id, str) or not scene_id.strip():
                continue
            name = scene.get("name") or scene.get("title") or scene_id
            chunk_refs.append(
                {
                    "chunkId": scene_id,
                    "memberId": "scenario.main",
                    "jsonPath": f"$.scenes[{index}]",
                    "summary": str(name),
                }
            )
    return entity_index, chunk_refs


@dataclass(frozen=True)
class _ScenarioQualityPayload:
    members: list[ArtifactMember]
    contents: dict[str, Any]

    @property
    def member_ids(self) -> set[str]:
        return {member.id for member in self.members}


def _scenario_quality_payload(snapshot: dict | None) -> _ScenarioQualityPayload:
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    members: list[ArtifactMember] = []
    contents: dict[str, Any] = {}

    contract = snapshot.get("contract")
    if isinstance(contract, dict):
        members.append(
            _member(
                "quality.playability-contract",
                "contract/playability-contract.json",
                "playability-contract",
                "application/json",
                "Current playability contract.",
                audiences=_group_audiences(),
            )
        )
        contents["quality.playability-contract"] = contract

    graph = snapshot.get("graph")
    if isinstance(graph, dict):
        members.append(
            _member(
                "quality.play-unit-graph",
                "design/play-unit-graph.json",
                "play-unit-graph",
                "application/json",
                "Current play unit graph.",
                audiences=_group_audiences(),
            )
        )
        contents["quality.play-unit-graph"] = graph

    report = snapshot.get("semanticGateReport")
    if isinstance(report, dict):
        members.extend(
            [
                _member(
                    "quality.semantic-gate-report",
                    "quality/semantic-gate-report.json",
                    "semantic-gate-report",
                    "application/json",
                    "Complete semantic gate report.",
                    audiences=member_audiences_from_entries(("audit", "service")),
                ),
                _member(
                    "quality.semantic-gate-summary",
                    "quality/semantic-gate-summary.md",
                    "semantic-gate-summary",
                    "text/markdown",
                    "Concise model-readable semantic gate summary.",
                    audiences=_group_audiences(),
                ),
                _member(
                    "quality.obligation-index",
                    "quality/obligation-index.json",
                    "obligation-index",
                    "application/json",
                    "Obligation scopes and affected play units.",
                    audiences=_group_audiences(),
                ),
            ]
        )
        contents["quality.semantic-gate-report"] = report
        contents["quality.semantic-gate-summary"] = _semantic_gate_summary_markdown(
            contract if isinstance(contract, dict) else None,
            report,
        )
        contents["quality.obligation-index"] = _obligation_index(report)

    generation_contract = snapshot.get("generationContract")
    if isinstance(generation_contract, dict):
        members.append(
            _member(
                "quality.generation-contract",
                "generation/generation-contract.json",
                "generation-contract",
                "application/json",
                "Current generation contract.",
                audiences=_group_audiences(),
            )
        )
        contents["quality.generation-contract"] = generation_contract

    return _ScenarioQualityPayload(
        members=members,
        contents=contents,
    )


def _scenario_read_profiles(quality_member_ids: set[str]) -> dict[str, ReadProfile]:
    prepare_entries: list[ReadPlanEntry] = []
    if "quality.playability-contract" in quality_member_ids:
        prepare_entries.append(
            ReadPlanEntry(
                ref="quality.playability-contract",
                inline="full",
                max_tokens=1200,
            )
        )
    if "quality.semantic-gate-summary" in quality_member_ids:
        prepare_entries.append(
            ReadPlanEntry(
                ref="quality.semantic-gate-summary",
                inline="full",
                max_tokens=800,
            )
        )
    prepare_entries.extend(
        (
            ReadPlanEntry(ref="scenario.lobby", inline="full", max_tokens=2000),
            ReadPlanEntry(
                ref="scenario.player-setup",
                inline="full",
                max_tokens=1500,
            ),
            ReadPlanEntry(ref="scenario.main", inline="none"),
        )
    )
    for member_id in ("quality.play-unit-graph", "quality.generation-contract"):
        if member_id in quality_member_ids:
            prepare_entries.append(ReadPlanEntry(ref=member_id, inline="none"))

    run_entries: list[ReadPlanEntry] = []
    for member_id in (
        "quality.playability-contract",
        "quality.semantic-gate-summary",
        "quality.play-unit-graph",
        "quality.obligation-index",
    ):
        if member_id in quality_member_ids:
            run_entries.append(ReadPlanEntry(ref=member_id, inline="summary"))
    run_entries.append(ReadPlanEntry(ref="scenario.main", inline="none"))
    if "quality.generation-contract" in quality_member_ids:
        run_entries.append(
            ReadPlanEntry(ref="quality.generation-contract", inline="none")
        )

    profiles = {
        "prepare": ReadProfile(read=tuple(prepare_entries)),
        "run": ReadProfile(read=tuple(run_entries)),
    }
    if "quality.semantic-gate-report" in quality_member_ids:
        profiles["audit"] = ReadProfile(
            read=(ReadPlanEntry(ref="quality.semantic-gate-report", inline="full"),)
        )
    return profiles


def _semantic_gate_summary_markdown(
    contract: dict | None,
    report: dict,
) -> str:
    blocking = _quality_results(report, status="fail", severity="blocking")
    warnings = _quality_results(report, status="warning", severity="important")

    return "\n".join(
        [
            "# Semantic Gate Summary",
            "",
            "## Play Promise",
            *_play_promise_lines(contract),
            "",
            "## Blocking Issues",
            *_issue_lines(blocking),
            "",
            "## Important Warnings",
            *_issue_lines(warnings),
            "",
            "## Repair Priorities",
            *_repair_priority_lines(blocking, warnings),
            "",
            "## Prepare Implications",
            "- Read quality.playability-contract and quality.semantic-gate-summary before table setup.",
            "- Use quality.play-unit-graph on demand for unit details.",
            "",
            "## Run Implications",
            "- Read the playability contract, semantic summary, play-unit graph, and obligation index before live run.",
        ]
    )


def _play_promise_lines(contract: dict | None) -> list[str]:
    if not isinstance(contract, dict):
        return ["- Contract record is absent from the current snapshot."]
    composition = (
        contract.get("compositionSummary")
        if isinstance(contract.get("compositionSummary"), dict)
        else {}
    )
    boundaries = (
        contract.get("globalBoundaries")
        if isinstance(contract.get("globalBoundaries"), dict)
        else {}
    )
    lines = []
    primary_facets = _safe_string_list(composition.get("primaryFacets"))
    if primary_facets:
        lines.append(f"- Primary facets: {', '.join(primary_facets)}")
    secondary_facets = _safe_string_list(composition.get("secondaryFacets"))
    if secondary_facets:
        lines.append(f"- Secondary facets: {', '.join(secondary_facets)}")
    for label, key in (
        ("Pressure ceiling", "pressureCeiling"),
        ("Rules ceiling", "rulesWeightCeiling"),
        ("Randomness policy", "randomnessPolicy"),
    ):
        value = boundaries.get(key)
        if isinstance(value, str) and value.strip():
            lines.append(f"- {label}: {_safe_summary_text(value)}")
    return lines or ["- Use the current playability contract for structured play boundaries."]


def _quality_results(report: dict, *, status: str, severity: str) -> list[dict[str, Any]]:
    results = []
    for result in _report_result_records(report):
        if result.get("status") == status and result.get("severity") == severity:
            results.append(result)
    return results


def _issue_lines(results: list[dict[str, Any]]) -> list[str]:
    if not results:
        return ["- None."]
    lines = []
    for result in results:
        obligation_id = _safe_summary_text(result.get("obligationId"))
        status = _safe_summary_text(result.get("status"))
        severity = _safe_summary_text(result.get("severity"))
        scope = _scope_label(result.get("scope"))
        lines.append(
            f"- {obligation_id}: status {status}; severity {severity}; scope {scope}."
        )
    return lines


def _repair_priority_lines(*result_groups: list[dict[str, Any]]) -> list[str]:
    priorities = []
    seen: set[str] = set()
    for results in result_groups:
        for result in results:
            obligation_id = _safe_summary_text(result.get("obligationId"))
            if obligation_id == "None." or obligation_id in seen:
                continue
            seen.add(obligation_id)
            status = _safe_summary_text(result.get("status"))
            severity = _safe_summary_text(result.get("severity"))
            priorities.append(f"- Review {obligation_id}: {severity} {status}.")
    if not priorities:
        return ["- None."]
    return priorities


def _scope_label(scope: Any) -> str:
    indexed = _index_scope(scope)
    if not indexed:
        return "package"
    kind = indexed.get("kind")
    unit_ids = _scope_unit_ids(indexed)
    if unit_ids:
        return f"{kind or 'unit'}:{','.join(unit_ids)}"
    if isinstance(kind, str) and kind.strip():
        return kind
    return "package"


def _obligation_index(report: dict) -> dict[str, Any]:
    obligations: dict[str, dict[str, Any]] = {}
    for result in _report_result_records(report):
        obligation_id = result.get("obligationId")
        if not isinstance(obligation_id, str) or not obligation_id.strip():
            continue
        entry = obligations.setdefault(
            obligation_id,
            {"scopes": [], "affectedUnitIds": []},
        )
        scope = _index_scope(result.get("scope"))
        if scope and scope not in entry["scopes"]:
            entry["scopes"].append(scope)
        for unit_id in _scope_unit_ids(result.get("scope")):
            if unit_id not in entry["affectedUnitIds"]:
                entry["affectedUnitIds"].append(unit_id)
    return {"obligations": obligations}


def _report_result_records(report: dict):
    for bucket in (
        "contractResults",
        "unitResults",
        "compositeResults",
        "crossGraphResults",
        "generationResults",
        "packageResults",
        "applicability",
    ):
        records = report.get(bucket)
        if not isinstance(records, list):
            continue
        for record in records:
            if isinstance(record, dict):
                yield record
    blockers = report.get("blockers")
    if isinstance(blockers, list):
        for blocker in blockers:
            if isinstance(blocker, dict):
                yield blocker


def _index_scope(scope: Any) -> dict[str, Any]:
    if not isinstance(scope, dict):
        return {}
    indexed: dict[str, Any] = {}
    for key in (
        "kind",
        "unitId",
        "unitIds",
        "parentUnitId",
        "playUnitId",
        "playUnitIds",
        "memberId",
        "generationStepId",
    ):
        value = scope.get(key)
        if isinstance(value, str) and value.strip():
            indexed[key] = _safe_summary_text(value)
        elif isinstance(value, list):
            strings = _safe_string_list(value)
            if strings:
                indexed[key] = strings
    return indexed


def _scope_unit_ids(scope: Any) -> list[str]:
    if not isinstance(scope, dict):
        return []
    unit_ids: list[str] = []
    for key in ("unitId", "playUnitId", "parentUnitId"):
        value = scope.get(key)
        if isinstance(value, str) and value.strip():
            safe_value = _safe_summary_text(value)
            if safe_value not in unit_ids:
                unit_ids.append(safe_value)
    for key in ("unitIds", "playUnitIds", "affectedUnitIds"):
        for value in _safe_string_list(scope.get(key)):
            if value not in unit_ids:
                unit_ids.append(value)
    return unit_ids


def _safe_string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    strings = []
    for item in value:
        if isinstance(item, str) and item.strip():
            strings.append(_safe_summary_text(item))
    return strings


_SUMMARY_LOCAL_PATH_RE = re.compile(
    r"\b[A-Za-z]:[\\/](?:[^\\/:*?\"<>|\r\n]+[\\/])*[^\\/:*?\"<>|\r\n]+"
)
_SUMMARY_SECRET_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{3,}|(?:api[_-]?key|access[_-]?token|token)\s*"
    r"[:=]\s*[\"']?[A-Za-z0-9_-]{6,}[\"']?)\b",
    re.IGNORECASE,
)
_SUMMARY_SENSITIVE_PROSE_RE = re.compile(
    r"\b(?:private\s+player\s+note|raw\s+prompt(?:\s+excerpt)?|system\s+prompt|"
    r"full[_\s-]*draft(?:[_\s-]*content)?)\b|"
    r"\b(?:NEVER_[A-Z0-9_]*(?:PRIVATE|PLAYER|PROMPT|FULL_DRAFT)[A-Z0-9_]*|"
    r"FULL_DRAFT_CONTENT_SENTINEL)\b",
    re.IGNORECASE,
)


def _safe_summary_text(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        return "None."
    text = " ".join(value.split())
    if _SUMMARY_SENSITIVE_PROSE_RE.search(text):
        return "[redacted-sensitive]"
    text = _SUMMARY_LOCAL_PATH_RE.sub("[redacted-local-path]", text)
    text = _SUMMARY_SECRET_RE.sub("[redacted-secret]", text)
    return text


def _member(
    member_id: str,
    path: str,
    role: str,
    media_type: str,
    summary: str,
    *,
    schema: str | None = None,
    audiences: tuple[MemberAudience, ...],
) -> ArtifactMember:
    return ArtifactMember(
        id=member_id,
        path=path,
        role=role,
        media_type=media_type,
        schema=schema,
        sha256="",
        size_bytes=0,
        summary=summary,
        audiences=audiences,
    )


def _group_audiences() -> tuple[MemberAudience, ...]:
    return member_audiences_from_entries(("group",))


def _audit_audiences() -> tuple[MemberAudience, ...]:
    return member_audiences_from_entries(("audit",))


def _scenario_title(scenario: dict, fallback: str) -> str:
    meta = scenario.get("meta") if isinstance(scenario.get("meta"), dict) else {}
    value = meta.get("title") or scenario.get("title") or fallback
    return str(value)


def _package_title(package: dict, fallback: str) -> str:
    meta = package.get("meta") if isinstance(package.get("meta"), dict) else {}
    value = meta.get("title") or fallback
    return str(value)


def _schema_or_default(value) -> dict:
    if isinstance(value, dict):
        return value
    return {"type": "object"}


def _media_type_for_path(path: str) -> str:
    if path.endswith(".json"):
        return "application/json"
    if path.endswith(".md"):
        return "text/markdown"
    if path.endswith(".py"):
        return "text/x-python"
    return "application/octet-stream"


def _dependency_package_members(
    dependencies: list[dict],
) -> tuple[list[ArtifactMember], dict[str, Any], list[PackageDependency]]:
    members: list[ArtifactMember] = []
    contents: dict[str, Any] = {}
    package_dependencies: list[PackageDependency] = []
    counters = {"background-package": 0, "rule-engine": 0}
    for dependency in dependencies:
        manifest_entry = dependency.get("manifestEntry")
        if not isinstance(manifest_entry, dict):
            continue
        role = manifest_entry.get("role")
        if role == "background-package":
            counters["background-package"] += 1
            base_id = f"dependency.background.{counters['background-package']}"
        elif role == "rule-engine":
            counters["rule-engine"] += 1
            base_id = f"dependency.rule.{counters['rule-engine']}"
        else:
            continue
        payloads = [
            payload
            for payload in dependency.get("members") or []
            if isinstance(payload, dict) and isinstance(payload.get("target"), str)
        ]
        dependency_entry = dict(manifest_entry)
        if "packageId" not in dependency_entry:
            package_id = dependency_entry.get("package")
            if isinstance(package_id, str) and package_id:
                dependency_entry["packageId"] = package_id
        dependency_entry.setdefault("sha256", _dependency_sha256(dependency, payloads))
        if payloads:
            dependency_entry.setdefault("memberPrefix", base_id)
        if role == "rule-engine":
            rule_engine = _dependency_rule_engine_metadata(
                base_id,
                payloads,
                manifest_entry,
            )
            if rule_engine is not None:
                dependency_entry.setdefault("ruleEngine", rule_engine)
        package_dependencies.append(PackageDependency.from_json_dict(dependency_entry))
        for index, payload in enumerate(payloads):
            target = payload["target"]
            member_id = base_id if index == 0 else f"{base_id}.member.{index}"
            member_role = _dependency_member_role(role, target, index)
            members.append(
                _member(
                    member_id,
                    target,
                    member_role,
                    _media_type_for_path(target),
                    f"Copied dependency payload {target}.",
                    audiences=_group_audiences(),
                )
            )
            contents[member_id] = payload.get("content", b"")
    return members, contents, package_dependencies


def _dependency_rule_engine_metadata(
    base_id: str,
    payloads: list[dict],
    manifest_entry: dict,
) -> dict[str, Any] | None:
    member_id_by_target = {
        payload["target"]: base_id if index == 0 else f"{base_id}.member.{index}"
        for index, payload in enumerate(payloads)
        if isinstance(payload.get("target"), str)
    }
    entry_member_id = _first_dependency_member_id(
        member_id_by_target,
        lambda target: target.endswith(".py"),
    )
    request_schema_member_id = _first_dependency_member_id(
        member_id_by_target,
        lambda target: "resolve-request" in target and target.endswith(".schema.json"),
    )
    result_schema_member_id = _first_dependency_member_id(
        member_id_by_target,
        lambda target: "resolve-result" in target and target.endswith(".schema.json"),
    )
    if not entry_member_id or not request_schema_member_id or not result_schema_member_id:
        return None

    runtime: dict[str, Any] = {"entryMemberId": entry_member_id}
    support_member_ids = [
        member_id
        for target, member_id in member_id_by_target.items()
        if target.endswith(".py") and member_id != entry_member_id
    ]
    if support_member_ids:
        runtime["supportMemberIds"] = support_member_ids
    rule_engine: dict[str, Any] = {
        "runtime": runtime,
        "schemas": {
            "resolveRequestMemberId": request_schema_member_id,
            "resolveResultMemberId": result_schema_member_id,
        },
    }
    controlled_paths = manifest_entry.get("controlledPaths")
    if isinstance(controlled_paths, list) and all(
        isinstance(path, str) for path in controlled_paths
    ):
        rule_engine["controlledPaths"] = controlled_paths
    return rule_engine


def _first_dependency_member_id(
    member_id_by_target: dict[str, str],
    predicate,
) -> str | None:
    for target, member_id in member_id_by_target.items():
        if predicate(target):
            return member_id
    return None


def _dependency_sha256(dependency: dict, payloads: list[dict]) -> str:
    manifest_entry = dependency.get("manifestEntry")
    if isinstance(manifest_entry, dict):
        sha256 = manifest_entry.get("sha256")
        if isinstance(sha256, str) and re.fullmatch(r"[0-9a-f]{64}", sha256):
            return sha256
    digest = hashlib.sha256()
    for payload in payloads:
        target = payload.get("target")
        if isinstance(target, str):
            digest.update(target.encode("utf-8"))
        content = payload.get("content", b"")
        digest.update(_content_bytes(content))
    return digest.hexdigest()


def _content_bytes(content: Any) -> bytes:
    if isinstance(content, bytes):
        return content
    if isinstance(content, str):
        return content.encode("utf-8")
    return json.dumps(content, ensure_ascii=False, sort_keys=True).encode("utf-8")


def _dependency_member_role(dependency_role: str, target: str, index: int) -> str:
    if dependency_role == "background-package":
        return "background-package"
    if index == 0:
        return "rule-package-manifest"
    if target.endswith(".py"):
        return "rule-entry"
    if target.endswith(".md"):
        return "rule-doc"
    if target.endswith(".schema.json"):
        return "rule-schema"
    return "rule-doc"


def _json_bytes(value: dict) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True)
