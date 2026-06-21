import json
from dataclasses import dataclass
from pathlib import Path
from zipfile import ZipFile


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


def _compact_options(options: list[dict], fields: tuple[str, ...]) -> list[dict]:
    return [
        {field: option[field] for field in fields if field in option}
        for option in options
        if isinstance(option, dict)
    ]


def load_scenario_bundle_lobby(bundle_path: str | Path) -> ScenarioBundleLobby:
    with ZipFile(bundle_path, "r") as archive:
        manifest = _read_json_member(archive, "manifest.json")
        if manifest.get("bundleType") != "scenario":
            raise PrepareLobbyError("bundle is not a scenario bundle")
        primary = manifest.get("primary") or {}
        scenario_file = primary.get("file")
        if not scenario_file:
            raise PrepareLobbyError("scenario bundle manifest must include primary scenario file")
        scenario = _read_json_member(archive, scenario_file)
    meta = scenario.get("meta") or {}
    player_setup = scenario.get("playerSetup") or {}
    lobby = {
        "scenarioId": meta.get("scenarioId") or manifest.get("scenarioId"),
        "contentMode": meta.get("contentMode", "authored-scenario"),
        "briefSpoilerFree": player_setup.get("briefSpoilerFree", ""),
        "partySize": player_setup.get("partySize", {}),
        "castingOptions": _compact_options(
            player_setup.get("castingOptions") or [],
            ("id", "name", "descriptionSpoilerFree"),
        ),
        "difficultyPresets": _compact_options(
            scenario.get("difficultyPresets") or [],
            ("id", "name", "experienceNote"),
        ),
        "optionalRules": _compact_options(
            player_setup.get("optionalRules") or [],
            ("id", "name", "impactSpoilerFree"),
        ),
    }
    return ScenarioBundleLobby(manifest=manifest, scenario=scenario, lobby=lobby)


def render_prepare_lobby_message(job_id: str, lobby: dict) -> str:
    lines = [
        "已开启 prepare-world 入场准备任务。",
        f"activeJob={job_id}",
        "step=lobby",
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
            detail = option.get("descriptionSpoilerFree") or option.get("name") or ""
            lines.append(f"- {option.get('id')}: {detail}")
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
