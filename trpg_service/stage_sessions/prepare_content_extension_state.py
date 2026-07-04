from __future__ import annotations

from trpg_service.stage_sessions.prepare_state import (
    safe_string as _safe_string,
)
from trpg_service.stage_sessions.prepare_state import (
    safe_string_list as _safe_string_list,
)

SOURCE_CONTENT_MODES = {"authored-scenario", "toolkit-generator", "hybrid"}


def prepare_content_extension_validation_state(
    prepare_workspace: dict | None,
    *,
    session: dict | None = None,
    content_extensions: list[dict] | None = None,
) -> dict:
    state: dict = {}
    if isinstance(prepare_workspace, dict):
        state["prepareReadiness"] = _prepare_readiness_state(
            prepare_workspace,
            content_extensions=content_extensions,
        )
    if isinstance(session, dict):
        state["session"] = _session_state(session)
    return state


def _prepare_readiness_state(
    prepare_workspace: dict,
    *,
    content_extensions: list[dict] | None,
) -> dict:
    source = prepare_workspace.get("sourceScenario")
    if not isinstance(source, dict):
        source = {}
    lobby = source.get("lobby")
    if not isinstance(lobby, dict):
        lobby = {}
    table_choices = prepare_workspace.get("tableChoices")
    if not isinstance(table_choices, dict):
        table_choices = {}

    source_state = {}
    for key in ("artifactId", "scenarioId"):
        value = _safe_string(source, key)
        if value is not None:
            source_state[key] = value
    content_mode = _safe_string(lobby, "contentMode")
    if content_mode in SOURCE_CONTENT_MODES:
        source_state["contentMode"] = content_mode

    selected_optional_rules, _ = _safe_string_list(
        table_choices.get("selectedOptionalRules")
    )
    return {
        "sourceScenario": source_state,
        "tableChoices": {
            "selectedDifficulty": _safe_string(table_choices, "selectedDifficulty"),
            "selectedOptionalRules": selected_optional_rules,
        },
        "characters": {
            "confirmedPcIds": _confirmed_pc_ids(prepare_workspace),
        },
        "seats": {"seatIds": _seat_ids(prepare_workspace)},
        "contentExtensions": {
            "confirmedExtensionIds": _confirmed_content_extension_ids(
                prepare_workspace,
                content_extensions=content_extensions,
            ),
        },
    }


def _session_state(session: dict) -> dict:
    session_state: dict = {}
    meta = session.get("meta")
    if isinstance(meta, dict):
        meta_state = {}
        for key in ("scenarioId", "schemaVersion"):
            value = _safe_string(meta, key)
            if value is not None:
                meta_state[key] = value
        if meta_state:
            session_state["meta"] = meta_state
    selected_difficulty = _safe_string(session, "selectedDifficulty")
    if selected_difficulty is not None:
        session_state["selectedDifficulty"] = selected_difficulty
    selected_optional_rules, _ = _safe_string_list(session.get("selectedOptionalRules"))
    if selected_optional_rules:
        session_state["selectedOptionalRules"] = selected_optional_rules
    player_character_ids = []
    for character in _dict_items(session.get("playerCharacters")):
        character_id = _safe_string(character, "id")
        if character_id is not None:
            player_character_ids.append(character_id)
    if player_character_ids:
        session_state["playerCharacterIds"] = _unique_sorted(player_character_ids)
    seat_ids = []
    for seat in _dict_items(session.get("seats")):
        seat_id = _safe_string(seat, "seatId")
        if seat_id is not None:
            seat_ids.append(seat_id)
    if seat_ids:
        session_state["seatIds"] = _unique_sorted(seat_ids)
    extension_ids = []
    for extension in _dict_items(session.get("contentExtensions")):
        extension_id = _safe_string(extension, "id")
        if extension_id is not None:
            extension_ids.append(extension_id)
    if extension_ids:
        session_state["contentExtensionIds"] = _unique_sorted(extension_ids)
    return session_state


def _confirmed_pc_ids(prepare_workspace: dict) -> list[str]:
    pc_ids = []
    for draft in _dict_items(prepare_workspace.get("playerCharacterDrafts")):
        review_status = _safe_string(draft, "reviewStatus") or "draft"
        if review_status != "confirmed":
            continue
        pc_id = _safe_string(draft, "pcId")
        character = draft.get("character")
        if pc_id is None and isinstance(character, dict):
            pc_id = _safe_string(character, "id")
        if pc_id is not None:
            pc_ids.append(pc_id)
    return _unique_sorted(pc_ids)


def _seat_ids(prepare_workspace: dict) -> list[str]:
    seat_ids = []
    for seat in _dict_items(prepare_workspace.get("seatDrafts")):
        seat_id = _safe_string(seat, "seatId")
        if seat_id is not None:
            seat_ids.append(seat_id)
    return _unique_sorted(seat_ids)


def _confirmed_content_extension_ids(
    prepare_workspace: dict,
    *,
    content_extensions: list[dict] | None,
) -> list[str]:
    extension_ids = []
    for extension in [
        *_dict_items(prepare_workspace.get("contentExtensions")),
        *_dict_items(content_extensions),
    ]:
        extension_id = _safe_string(extension, "id")
        if extension_id is not None:
            extension_ids.append(extension_id)
    return _unique_sorted(extension_ids)


def _dict_items(value) -> list[dict]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _unique_sorted(values: list[str]) -> list[str]:
    return sorted(dict.fromkeys(values))
