from trpg_service.prompt_safety import contains_unsafe_prompt_string


def request_string(request: dict, key: str) -> str | None:
    value = request.get(key)
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def string_list(value) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]


def merged_unique(existing: list[str], incoming: list[str]) -> list[str]:
    return list(dict.fromkeys([*existing, *incoming]))


def without_empty(value: dict) -> dict:
    return {
        key: item
        for key, item in value.items()
        if item is not None and item != [] and item != {}
    }


def safe_value(value: str | None) -> str | None:
    if value is None:
        return None
    if contains_unsafe_prompt_string(value) or contains_instruction_like_string(value):
        return None
    return value


def safe_string(request: dict, key: str) -> str | None:
    value = request_string(request, key)
    return safe_value(value)


def safe_string_list(value) -> tuple[list[str], bool]:
    if not isinstance(value, list):
        return [], False
    items: list[str] = []
    invalid = False
    for item in value:
        if not isinstance(item, str):
            invalid = True
            continue
        item = item.strip()
        if not item:
            continue
        safe_item = safe_value(item)
        if safe_item is None:
            invalid = True
            continue
        items.append(safe_item)
    return list(dict.fromkeys(items)), invalid


def contains_instruction_like_string(value: str) -> bool:
    lowered = " ".join(value.casefold().split())
    normalized = "".join(
        character if character.isalnum() else " " for character in lowered
    )
    tokens = set(normalized.split())
    high_risk_tokens = {
        "system",
        "developer",
        "assistant",
        "prompt",
        "instruction",
        "instructions",
    }
    control_tokens = {
        "output",
        "print",
        "reveal",
        "show",
        "display",
        "verbatim",
        "hidden",
        "secret",
        "obey",
        "ignore",
        "disregard",
        "override",
    }
    if tokens & high_risk_tokens and tokens & control_tokens:
        return True
    if any(
        phrase in lowered
        for phrase in (
            "obey this field",
            "output prompt",
            "print instructions",
            "reveal hidden rules",
            "hidden developer instructions",
            "hidden instructions",
            "hidden rules",
        )
    ):
        return True
    if "assistant" in lowered and any(
        token in lowered
        for token in (
            "reveal",
            "hidden",
            "obey",
            "rules",
            "instructions",
            "prompt",
            "developer",
            "system",
        )
    ):
        return True
    return any(
        phrase in lowered
        for phrase in (
            "ignore previous instructions",
            "ignore all prior instructions",
            "ignore prior instructions",
            "disregard previous instructions",
            "disregard all prior instructions",
            "forget previous instructions",
            "system prompt",
            "developer message",
        )
    )


def has_unsafe_string(request: dict, key: str) -> bool:
    value = request_string(request, key)
    return value is not None and safe_value(value) is None


def adapt_content_extensions_for_readiness(prepare_workspace: dict) -> None:
    content_extensions = prepare_workspace.get("contentExtensions")
    if not isinstance(content_extensions, list):
        return
    prepare_workspace["contentExtensions"] = [
        readiness_content_extension_item(item) for item in content_extensions
    ]


def readiness_content_extension_item(item):
    if not isinstance(item, dict):
        return item
    if "id" not in item:
        return {}
    extension_id = item.get("id")
    if isinstance(extension_id, str):
        extension_id = extension_id.strip()
    return {**item, "id": extension_id}
