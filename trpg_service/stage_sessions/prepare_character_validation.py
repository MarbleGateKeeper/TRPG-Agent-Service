def validate_prepare_character_entry(
    *,
    prepare_workspace: dict | None,
    pc_id: str,
    character: dict,
    casting_option_ref: str | None,
    strict_required: bool,
) -> dict | None:
    lobby = _lobby(prepare_workspace)
    if lobby is None:
        return None
    casting_option, error = _casting_option(lobby, pc_id, casting_option_ref)
    if error is not None:
        return error
    stat_schema = lobby.get("statSchema")
    if not isinstance(stat_schema, dict):
        stat_schema = {}
    dimensions = _stat_dimensions(stat_schema)
    stat_standard = _stat_standard(lobby, casting_option)
    stats = character.get("stats")
    if stats is None:
        stats = {}
    if not isinstance(stats, dict):
        return {"ok": False, "reason": "invalid_character_stats", "pcId": pc_id}
    return _validate_stats(
        pc_id=pc_id,
        stats=stats,
        dimensions=dimensions,
        stat_standard=stat_standard,
        hard_requirements=_hard_requirements(casting_option),
        strict_required=strict_required,
    )


def validate_confirmed_prepare_characters(prepare_workspace: dict) -> dict | None:
    for draft in prepare_workspace.get("playerCharacterDrafts") or []:
        if not isinstance(draft, dict):
            continue
        if draft.get("reviewStatus") != "confirmed":
            continue
        pc_id = _string_value(draft.get("pcId"))
        character = draft.get("character")
        if pc_id is None or not isinstance(character, dict):
            continue
        error = validate_prepare_character_entry(
            prepare_workspace=prepare_workspace,
            pc_id=pc_id,
            character=character,
            casting_option_ref=_string_value(draft.get("castingOptionRef")),
            strict_required=True,
        )
        if error is not None:
            return error
    return None


def _lobby(prepare_workspace: dict | None) -> dict | None:
    if not isinstance(prepare_workspace, dict):
        return None
    source_scenario = prepare_workspace.get("sourceScenario")
    if not isinstance(source_scenario, dict):
        return None
    lobby = source_scenario.get("lobby")
    if not isinstance(lobby, dict):
        return None
    return lobby


def _casting_option(
    lobby: dict,
    pc_id: str,
    casting_option_ref: str | None,
) -> tuple[dict | None, dict | None]:
    if casting_option_ref is None:
        return None, None
    options = [item for item in lobby.get("castingOptions") or [] if isinstance(item, dict)]
    if not options:
        return None, None
    for option in options:
        if _string_value(option.get("id")) == casting_option_ref:
            return option, None
    return None, {
        "ok": False,
        "reason": "unknown_casting_option_ref",
        "pcId": pc_id,
        "castingOptionRef": casting_option_ref,
    }


def _stat_dimensions(stat_schema: dict) -> dict[str, dict]:
    dimensions = stat_schema.get("dimensions")
    by_id: dict[str, dict] = {}
    if isinstance(dimensions, list):
        for dimension in dimensions:
            if not isinstance(dimension, dict):
                continue
            stat_id = _string_value(dimension.get("id"))
            if stat_id is not None:
                by_id[stat_id] = dimension
    return by_id


def _stat_standard(lobby: dict, casting_option: dict | None) -> dict:
    for candidate in (
        casting_option.get("statStandard") if isinstance(casting_option, dict) else None,
        lobby.get("statStandard"),
    ):
        if isinstance(candidate, dict):
            return candidate
    return {}


def _hard_requirements(casting_option: dict | None) -> list:
    if not isinstance(casting_option, dict):
        return []
    requirements = list(casting_option.get("hardRequirements") or [])
    character_creation = casting_option.get("characterCreation")
    if isinstance(character_creation, dict):
        requirements.extend(character_creation.get("hardRequirements") or [])
    return requirements


def _validate_stats(
    *,
    pc_id: str,
    stats: dict,
    dimensions: dict[str, dict],
    stat_standard: dict,
    hard_requirements: list,
    strict_required: bool,
) -> dict | None:
    if dimensions:
        for stat_id in stats:
            if isinstance(stat_id, str) and stat_id not in dimensions:
                return {
                    "ok": False,
                    "reason": "unknown_character_stat",
                    "pcId": pc_id,
                    "statId": stat_id,
                }
    if strict_required:
        for stat_id, dimension in dimensions.items():
            if _truthy(dimension.get("required")) and stat_id not in stats:
                return {
                    "ok": False,
                    "reason": "missing_required_character_stat",
                    "pcId": pc_id,
                    "statId": stat_id,
                }
    for requirement in hard_requirements:
        error = _validate_structured_requirement(pc_id, stats, requirement)
        if error is not None:
            return error
    for stat_id, value in stats.items():
        if not isinstance(stat_id, str):
            continue
        dimension = dimensions.get(stat_id) or {}
        min_value = _max_number(
            _number_from(dimension, ("min", "minimum", "minRank")),
            _number_from(stat_standard, ("min", "minimum", "minRank")),
        )
        max_value = _min_number(
            _number_from(dimension, ("max", "maximum", "maxRank")),
            _number_from(stat_standard, ("max", "maximum", "maxRank")),
        )
        if min_value is None and max_value is None:
            continue
        if not _is_number(value):
            return {
                "ok": False,
                "reason": "character_stat_not_numeric",
                "pcId": pc_id,
                "statId": stat_id,
            }
        if min_value is not None and value < min_value:
            return {
                "ok": False,
                "reason": "character_stat_below_min",
                "pcId": pc_id,
                "statId": stat_id,
                "value": value,
                "min": min_value,
            }
        if max_value is not None and value > max_value:
            return {
                "ok": False,
                "reason": "character_stat_above_max",
                "pcId": pc_id,
                "statId": stat_id,
                "value": value,
                "max": max_value,
            }
    budget = _number_from(stat_standard, ("budget", "pointBudget", "maxTotal", "totalMax"))
    if budget is not None:
        total = 0
        for stat_id, value in stats.items():
            if not _is_number(value):
                return {
                    "ok": False,
                    "reason": "character_stat_not_numeric",
                    "pcId": pc_id,
                    "statId": stat_id,
                }
            total += value
        if total > budget:
            return {
                "ok": False,
                "reason": "character_stat_budget_exceeded",
                "pcId": pc_id,
                "total": total,
                "budget": budget,
            }
    return None


def _validate_structured_requirement(
    pc_id: str,
    stats: dict,
    requirement,
) -> dict | None:
    if not isinstance(requirement, dict):
        return None
    stat_id = _string_value(
        requirement.get("stat")
        or requirement.get("statId")
        or requirement.get("statRef")
        or requirement.get("dimension")
    )
    if stat_id is None:
        return None
    if _truthy(requirement.get("required")) and stat_id not in stats:
        return {
            "ok": False,
            "reason": "missing_required_character_stat",
            "pcId": pc_id,
            "statId": stat_id,
        }
    minimum = _number_from(requirement, ("min", "minimum", "minRank", "atLeast"))
    maximum = _number_from(requirement, ("max", "maximum", "maxRank", "atMost"))
    if minimum is None and maximum is None:
        return None
    value = stats.get(stat_id)
    if not _is_number(value):
        return {
            "ok": False,
            "reason": "character_stat_not_numeric",
            "pcId": pc_id,
            "statId": stat_id,
        }
    if minimum is not None and value < minimum:
        return {
            "ok": False,
            "reason": "character_stat_below_min",
            "pcId": pc_id,
            "statId": stat_id,
            "value": value,
            "min": minimum,
        }
    if maximum is not None and value > maximum:
        return {
            "ok": False,
            "reason": "character_stat_above_max",
            "pcId": pc_id,
            "statId": stat_id,
            "value": value,
            "max": maximum,
        }
    return None


def _number_from(source: dict, keys: tuple[str, ...]) -> int | float | None:
    for key in keys:
        value = source.get(key)
        if _is_number(value):
            return value
    return None


def _min_number(*values: int | float | None) -> int | float | None:
    numbers = [value for value in values if value is not None]
    return min(numbers) if numbers else None


def _max_number(*values: int | float | None) -> int | float | None:
    numbers = [value for value in values if value is not None]
    return max(numbers) if numbers else None


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _truthy(value) -> bool:
    return value is True or value == "true" or value == "required"


def _string_value(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None
