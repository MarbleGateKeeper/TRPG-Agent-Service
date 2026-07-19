WORLDGEN_PROTOCOL_KEYS = (
    "genProcedure",
    "promptDecks",
    "exemplars",
    "safetyMechanics",
    "facilitationKit",
)


def validate_scenario_readiness(scenario: dict) -> dict:
    errors: list[str] = []
    warnings: list[str] = []
    meta = scenario.get("meta") if isinstance(scenario.get("meta"), dict) else {}
    content_mode = _content_mode(meta)

    if content_mode == "freeform":
        player_setup = scenario.get("playerSetup")
        brief = (
            player_setup.get("briefSpoilerFree")
            if isinstance(player_setup, dict)
            else None
        )
        if not isinstance(brief, str) or not brief.strip():
            errors.append(
                "playerSetup.briefSpoilerFree is required for freeform handoff"
            )
    elif content_mode != "toolkit-generator":
        player_setup = scenario.get("playerSetup")
        has_player_setup = isinstance(player_setup, dict)
        if not has_player_setup:
            errors.append("playerSetup is required for prepare-world handoff")
        else:
            _validate_player_setup(player_setup, scenario, errors)

        difficulty_presets = scenario.get("difficultyPresets")
        if not isinstance(difficulty_presets, list) or not difficulty_presets:
            errors.append(
                "difficultyPresets must include at least one player-facing difficulty option"
            )

    if content_mode in {"toolkit-generator", "hybrid"}:
        _validate_worldgen_protocol(meta.get("worldGenProtocol"), errors)

    if not meta.get("rulePackages") and not isinstance(scenario.get("statSchema"), dict):
        warnings.append(
            "freeform scenario has no statSchema; prepare/run will lack an explicit stat model"
        )

    return {"ok": not errors, "errors": errors, "warnings": warnings}


def _content_mode(meta: dict) -> str:
    value = meta.get("contentMode")
    if not isinstance(value, str) or not value.strip():
        return "authored-scenario"
    return value.strip()


def _validate_worldgen_protocol(value, errors: list[str]) -> None:
    protocol = value if isinstance(value, dict) else {}
    missing = [
        key
        for key in WORLDGEN_PROTOCOL_KEYS
        if not _non_empty_protocol_value(protocol.get(key))
    ]
    if missing:
        errors.append(
            "missing_worldgen_protocol: worldGenProtocol must include "
            + ", ".join(missing)
        )


def _non_empty_protocol_value(value) -> bool:
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, dict, tuple, set)):
        return bool(value)
    return value is not None


def _validate_player_setup(player_setup: dict, scenario: dict, errors: list[str]) -> None:
    party_size = player_setup.get("partySize")
    if not isinstance(party_size, dict) or not (
        party_size.get("supportsSolo") or party_size.get("supportsMulti")
    ):
        errors.append("playerSetup.partySize must set supportsSolo or supportsMulti to true")

    casting_options = _dict_items(player_setup.get("castingOptions"))
    table_character_creation = player_setup.get("characterCreation")
    has_table_character_standard = _has_hard_requirements(table_character_creation)
    if not casting_options and not has_table_character_standard:
        errors.append(
            "playerSetup must include castingOptions or table characterCreation.hardRequirements"
        )

    casting_ids = {
        option.get("id")
        for option in casting_options
        if isinstance(option.get("id"), str) and option.get("id").strip()
    }
    access_point_ids = _ids_from_items(scenario.get("accessPoints"))
    strong_start_ids = _ids_from_items(scenario.get("strongStart"))

    if not isinstance(scenario.get("accessPoints"), list) or not scenario.get("accessPoints"):
        errors.append("accessPoints must include at least one player entry point")
    if not isinstance(scenario.get("strongStart"), list) or not scenario.get("strongStart"):
        errors.append("strongStart must include at least one player opening scene")

    for option in casting_options:
        option_id = _display_id(option.get("id"), "castingOption")
        if option.get("kind") in {"self-build", "archetype"} and not (
            _has_hard_requirements(option)
            or _has_hard_requirements(option.get("characterCreation"))
        ):
            errors.append(
                f"castingOption {option_id} must declare hardRequirements "
                "for self-build/archetype character creation"
            )

        for entry_ref in _string_items(option.get("entryRefs")):
            if entry_ref not in access_point_ids:
                errors.append(
                    f"castingOption {option_id} entryRefs contains unknown accessPoint "
                    f"{entry_ref!r}"
                )

        strong_start_ref = option.get("strongStartRef")
        if (
            isinstance(strong_start_ref, str)
            and strong_start_ref.strip()
            and strong_start_ref not in strong_start_ids
        ):
            errors.append(
                f"castingOption {option_id} strongStartRef points to unknown strongStart "
                f"{strong_start_ref!r}"
            )

    for access_point in _dict_items(scenario.get("accessPoints")):
        item_id = _display_id(access_point.get("id"), "accessPoint")
        for casting_id in _string_items(access_point.get("appliesToCasting")):
            if casting_id not in casting_ids:
                errors.append(
                    f"accessPoint {item_id} appliesToCasting contains unknown "
                    f"castingOption {casting_id!r}"
                )

    for strong_start in _dict_items(scenario.get("strongStart")):
        item_id = _display_id(strong_start.get("id"), "strongStart")
        for casting_id in _string_items(strong_start.get("appliesToCasting")):
            if casting_id not in casting_ids:
                errors.append(
                    f"strongStart {item_id} appliesToCasting contains unknown "
                    f"castingOption {casting_id!r}"
                )


def _has_hard_requirements(value) -> bool:
    if not isinstance(value, dict):
        return False
    requirements = value.get("hardRequirements")
    return isinstance(requirements, list) and any(
        isinstance(item, str) and item.strip() or isinstance(item, dict)
        for item in requirements
    )


def _dict_items(value) -> list[dict]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _ids_from_items(value) -> set[str]:
    return {
        item.get("id")
        for item in _dict_items(value)
        if isinstance(item.get("id"), str) and item.get("id").strip()
    }


def _string_items(value) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str) and item.strip()]


def _display_id(value, fallback: str) -> str:
    if isinstance(value, str) and value.strip():
        return repr(value)
    return repr(fallback)
