import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from zipfile import ZipFile

from trpg_service.artifact_packages import (
    ArtifactPackageError,
    ArtifactPackageReader,
    AudienceContext,
)
from trpg_service.artifact_packages.contracts import SCENARIO_TO_PREPARE_V1


class PrepareLobbyError(RuntimeError):
    pass


@dataclass(frozen=True)
class ScenarioBundleLobby:
    manifest: dict
    scenario: dict
    lobby: dict


def _read_json_member(archive: ZipFile, member: str) -> dict:
    try:
        return json.loads(archive.read(member).decode("utf-8"))
    except KeyError as exc:
        raise PrepareLobbyError(f"scenario bundle is missing {member}") from exc
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PrepareLobbyError(f"scenario bundle has unreadable JSON in {member}") from exc


def _service_audience() -> AudienceContext:
    return AudienceContext(roles=frozenset({"service", "group", "audit"}))


def _read_package_json_member(
    reader: ArtifactPackageReader,
    member_id: str,
    *,
    audience: AudienceContext,
) -> dict:
    del audience
    try:
        members = reader.all_members()
        member = next((item for item in members if item.id == member_id), None)
        if member is None:
            raise PrepareLobbyError(f"scenario package member {member_id} is missing")
        payload = reader._read_file(member.path)
    except ArtifactPackageError as exc:
        raise PrepareLobbyError(f"scenario package member {member_id} is unreadable") from exc
    if hashlib.sha256(payload).hexdigest() != member.sha256:
        raise PrepareLobbyError(f"scenario package member {member_id} hash mismatch")
    if len(payload) != member.size_bytes:
        raise PrepareLobbyError(f"scenario package member {member_id} size mismatch")
    try:
        content = json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PrepareLobbyError(f"scenario package member {member_id} is unreadable") from exc
    if not isinstance(content, dict):
        raise PrepareLobbyError(f"scenario package member {member_id} must be a JSON object")
    return content


def _v1_package_satisfies_prepare_contract(reader: ArtifactPackageReader) -> bool:
    try:
        manifest = reader.validate_metadata()
        members = reader.all_members()
    except ArtifactPackageError:
        return False
    if manifest.artifact_format_version != "1.0":
        return False
    if manifest.domain_type != SCENARIO_TO_PREPARE_V1.domain_type:
        return False
    if manifest.stage.produced_by != SCENARIO_TO_PREPARE_V1.produced_by:
        return False
    if manifest.stage.handoff_to != SCENARIO_TO_PREPARE_V1.handoff_to:
        return False
    members_by_id = {member.id: member for member in members}
    primary = members_by_id.get(manifest.primary_member_id)
    if primary is None or primary.role != SCENARIO_TO_PREPARE_V1.primary_role:
        return False
    roles = {member.role for member in members}
    return set(SCENARIO_TO_PREPARE_V1.required_roles) <= roles


def _read_v1_scenario_bundle_lobby(bundle_path: str | Path) -> ScenarioBundleLobby:
    reader = ArtifactPackageReader(bundle_path)
    if not _v1_package_satisfies_prepare_contract(reader):
        raise PrepareLobbyError("artifact package does not satisfy scenario-to-prepare-v1")
    audience = _service_audience()
    manifest = reader.manifest().to_json_dict()
    scenario = _read_package_json_member(reader, "scenario.main", audience=audience)
    package_lobby = _read_package_json_member(reader, "scenario.lobby", audience=audience)
    player_setup = _read_package_json_member(
        reader,
        "scenario.player-setup",
        audience=audience,
    )
    if player_setup and scenario.get("playerSetup") != player_setup:
        scenario = {**scenario, "playerSetup": player_setup}
    lobby = _lobby_from_scenario_and_manifest(manifest, scenario)
    lobby.update(
        {key: value for key, value in package_lobby.items() if value not in (None, [], {})}
    )
    return ScenarioBundleLobby(manifest=manifest, scenario=scenario, lobby=lobby)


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


def _default_table_casting_option(player_setup: dict, character_creation: dict) -> dict | None:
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
    stat_standard = character_creation.get("statStandard") or player_setup.get("statStandard")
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


def load_scenario_bundle_lobby(bundle_path: str | Path) -> ScenarioBundleLobby:
    with ZipFile(bundle_path, "r") as archive:
        names = set(archive.namelist())
    if "artifact.json" in names:
        return _read_v1_scenario_bundle_lobby(bundle_path)
    with ZipFile(bundle_path, "r") as archive:
        manifest = _read_json_member(archive, "manifest.json")
        if manifest.get("bundleType") != "scenario":
            raise PrepareLobbyError("bundle is not a scenario bundle")
        primary = manifest.get("primary") or {}
        scenario_file = primary.get("file")
        if not scenario_file:
            raise PrepareLobbyError("scenario bundle manifest must include primary scenario file")
        scenario = _read_json_member(archive, scenario_file)
    lobby = _lobby_from_scenario_and_manifest(manifest, scenario)
    return ScenarioBundleLobby(manifest=manifest, scenario=scenario, lobby=lobby)


def _lobby_from_scenario_and_manifest(manifest: dict, scenario: dict) -> dict:
    meta = scenario.get("meta") or {}
    player_setup = scenario.get("playerSetup") or {}
    table_character_creation = _compact_table_character_creation(player_setup)
    casting_options = _compact_options(
        player_setup.get("castingOptions") or [],
        (
            "id",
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
            "secretObjective",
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
        "scenarioId": meta.get("scenarioId") or manifest.get("scenarioId"),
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
    return lobby


def _requirement_label(requirement) -> str | None:
    if isinstance(requirement, str):
        return requirement
    if not isinstance(requirement, dict):
        return None
    for field in ("mustMention", "text", "id"):
        value = requirement.get(field)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _item_label(item: dict) -> str:
    item_id = str(item.get("id") or "").strip()
    detail = (
        item.get("descriptionSpoilerFree")
        or item.get("title")
        or item.get("name")
        or ""
    )
    if item_id and detail:
        return f"{item_id}: {detail}"
    return item_id or str(detail)


def _stat_schema_labels(stat_schema: dict) -> list[str]:
    dimensions = stat_schema.get("dimensions") or []
    labels: list[str] = []
    if isinstance(dimensions, list):
        for dimension in dimensions:
            if not isinstance(dimension, dict):
                continue
            label = dimension.get("name") or dimension.get("id")
            if isinstance(label, str) and label.strip():
                labels.append(label.strip())
    if labels:
        return labels
    for key, value in stat_schema.items():
        if isinstance(key, str) and key != "mode" and value:
            labels.append(key)
    return labels


def _player_facing_option_label(option: dict) -> str:
    option_id = str(option.get("id") or "").strip()
    name = str(option.get("name") or "").strip()
    detail = str(option.get("descriptionSpoilerFree") or "").strip()
    if option_id == "table-self-build":
        if name and detail:
            return f"{name}: {detail}"
        return name or detail or "入场角色"
    if option_id and detail:
        return f"{option_id}: {detail}"
    return option_id or name or detail


def render_prepare_lobby_message(job_id: str, lobby: dict) -> str:
    lines = [
        "这扇门已经推开，桌前可以开始认领入场身份。",
        "先看这次世界给出的路、身份和路况；想选谁，直接说想成为哪一位。",
    ]
    if lobby.get("briefSpoilerFree"):
        lines.extend(["", lobby["briefSpoilerFree"]])
    party_size = lobby.get("partySize") or {}
    if party_size:
        min_size = party_size.get("min")
        max_size = party_size.get("max")
        if min_size is not None and max_size is not None:
            lines.append(f"人数：{min_size}-{max_size}")
    casting = lobby.get("castingOptions") or []
    if casting:
        lines.append("可选演绎：")
        for option in casting:
            label = _player_facing_option_label(option)
            if label:
                lines.append(f"- {label}")
            character_creation = option.get("characterCreation")
            if not isinstance(character_creation, dict):
                character_creation = {}
            requirements = [
                label
                for label in (
                    _requirement_label(requirement)
                    for requirement in [
                        *(option.get("hardRequirements") or []),
                        *(character_creation.get("hardRequirements") or []),
                    ]
                )
                if label
            ]
            if requirements:
                lines.append(f"  硬性建卡要求：{'; '.join(requirements)}")
            recommended = option.get("recommendedRequirements") or []
            if recommended:
                lines.append(f"  建议：{'; '.join(map(str, recommended))}")
    difficulties = lobby.get("difficultyPresets") or []
    if difficulties:
        lines.append("难度：")
        for preset in difficulties:
            detail = preset.get("experienceNote") or preset.get("name") or ""
            lines.append(f"- {preset.get('id')}: {detail}")
    optional_rules = lobby.get("optionalRules") or []
    if optional_rules:
        lines.append("可选规则：")
        for rule in optional_rules:
            detail = rule.get("impactSpoilerFree") or rule.get("name") or ""
            lines.append(f"- {rule.get('id')}: {detail}")
    return "\n".join(lines)
