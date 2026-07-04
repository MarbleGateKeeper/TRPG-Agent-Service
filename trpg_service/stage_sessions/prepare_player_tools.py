from dataclasses import dataclass

from trpg_service.stage_sessions.tool_registry import ToolDefinitionProviderMixin

from trpg_service.stage_sessions.prepare_character_validation import (
    validate_prepare_character_entry,
)
from trpg_service.stage_sessions.prepare_seat_consistency import (
    normalized_prepare_seat_id,
    validate_prepare_seat_assignment,
)


@dataclass
class StagePreparePlayerTools(ToolDefinitionProviderMixin):
    def _tool_handlers(self) -> dict:
        return {
            "assign_prepare_seat": self.assign_prepare_seat,
            "save_player_character_draft": self.save_player_character_draft,
        }

    def save_player_character_draft(self, request: dict, workspace: dict) -> dict:
        character = request.get("character")
        if not isinstance(character, dict):
            return {"ok": False, "reason": "missing_character"}
        pc_id = _request_string(request, "pcId") or _request_string(character, "id")
        if pc_id is None:
            return {"ok": False, "reason": "missing_pc_id"}
        character_id = _request_string(character, "id")
        if character_id is not None and character_id != pc_id:
            return {
                "ok": False,
                "reason": "pc_id_mismatch",
                "pcId": pc_id,
                "characterId": character_id,
            }
        character = dict(character)
        character["id"] = pc_id
        entry = {
            "pcId": pc_id,
            "character": character,
            "castingOptionRef": _request_string(request, "castingOptionRef"),
            "seatId": _request_string(request, "seatId"),
            "reviewStatus": _request_string(request, "reviewStatus") or "draft",
            "sourceEventIds": _string_list(request.get("sourceEventIds")),
            "materialRefs": (
                _string_list(request.get("materialRefs"))
                if isinstance(request.get("materialRefs"), list)
                else None
            ),
        }
        prepare_workspace = workspace.setdefault("prepareWorkspace", {})
        existing_drafts = prepare_workspace.get("playerCharacterDrafts")
        existing = (
            _find_by_key(existing_drafts, "pcId", pc_id)
            if isinstance(existing_drafts, list)
            else None
        )
        if existing is not None:
            if entry["castingOptionRef"] is None:
                entry["castingOptionRef"] = existing.get("castingOptionRef")
            if entry["seatId"] is None:
                entry["seatId"] = existing.get("seatId")
            if entry["materialRefs"] is None:
                entry["materialRefs"] = existing.get("materialRefs")
        validation_error = validate_prepare_character_entry(
            prepare_workspace=prepare_workspace,
            pc_id=pc_id,
            character=character,
            casting_option_ref=entry["castingOptionRef"],
            strict_required=entry["reviewStatus"] == "confirmed",
        )
        if validation_error is not None:
            return validation_error
        if entry["reviewStatus"] == "confirmed":
            confirmation = _character_confirmation(request)
            if confirmation is None:
                return {
                    "ok": False,
                    "reason": "missing_character_confirmation",
                    "pcId": pc_id,
                }
            entry["confirmation"] = confirmation
        drafts = prepare_workspace.setdefault("playerCharacterDrafts", [])
        _upsert_by_key(drafts, "pcId", entry)
        if entry["reviewStatus"] == "confirmed":
            self._upsert_player_confirmation(
                prepare_workspace,
                pc_id=pc_id,
                confirmation=entry["confirmation"],
            )
        self._upsert_selected_casting(
            prepare_workspace,
            pc_id=pc_id,
            casting_option_ref=entry["castingOptionRef"],
        )
        return {"ok": True, "playerCharacterDraft": entry}

    def assign_prepare_seat(self, request: dict, workspace: dict) -> dict:
        validation_error = validate_prepare_seat_assignment(request, workspace)
        if validation_error is not None:
            return validation_error
        seat_id = normalized_prepare_seat_id(request)
        prepare_workspace = workspace.get("prepareWorkspace")
        if not isinstance(prepare_workspace, dict):
            prepare_workspace = {}
            workspace["prepareWorkspace"] = prepare_workspace
        seat_binding = self._seat_binding(request, seat_id)
        seats = _ensure_list(prepare_workspace, "seatDrafts")
        bindings = (
            _ensure_list(prepare_workspace, "seatBindings")
            if seat_binding is not None
            else None
        )
        existing = _find_by_seat_id(seats, seat_id)
        entry = dict(existing) if existing is not None else {}
        entry.pop("seatKey", None)
        entry["seatId"] = seat_id
        pc_id = _request_string(request, "pcId")
        if pc_id is not None:
            entry["pcId"] = pc_id
        if "displayName" in request:
            display_name = _request_string(request, "displayName")
            if display_name is not None:
                entry["displayName"] = display_name
        if "secretObjective" in request:
            secret_objective = request.get("secretObjective")
            if isinstance(secret_objective, dict) and secret_objective:
                entry["secretObjective"] = secret_objective
        source_event_ids = _string_list(request.get("sourceEventIds"))
        if source_event_ids:
            entry["sourceEventIds"] = source_event_ids
        elif "sourceEventIds" not in entry:
            entry["sourceEventIds"] = []
        entry = {field: data for field, data in entry.items() if data is not None}
        _upsert_by_seat_id(seats, entry)
        result = {"ok": True, "seatDraft": entry}
        if seat_binding is not None:
            _upsert_seat_binding(bindings, seat_binding)
            result["seatBinding"] = seat_binding
        return result

    def _upsert_selected_casting(
        self,
        prepare_workspace: dict,
        pc_id: str,
        casting_option_ref: str | None,
    ) -> None:
        if casting_option_ref is None:
            return
        selected = prepare_workspace.setdefault("selectedCastingDrafts", [])
        entry = {"castingOptionRef": casting_option_ref, "pcId": pc_id}
        _upsert_by_key(selected, "pcId", entry)

    def _upsert_player_confirmation(
        self,
        prepare_workspace: dict,
        pc_id: str,
        confirmation: dict,
    ) -> None:
        ledger = prepare_workspace.setdefault("confirmationLedger", {})
        confirmations = ledger.setdefault("playerCharacters", [])
        _upsert_by_key(
            confirmations,
            "pcId",
            {
                "pcId": pc_id,
                "summary": confirmation["summary"],
                "sourceEventIds": confirmation["sourceEventIds"],
            },
        )

    def _seat_binding(self, request: dict, seat_id: str) -> dict | None:
        user_id = _binding_user_id(request)
        if user_id is None:
            return None
        platform = _request_string(request, "platform") or "napcat"
        return {"platform": platform, "userId": user_id, "seatId": seat_id}


def _find_by_key(items: list, key: str, value: str) -> dict | None:
    for item in items:
        if isinstance(item, dict) and item.get(key) == value:
            return item
    return None


def _find_by_seat_id(items: list, seat_id: str) -> dict | None:
    for item in items:
        if isinstance(item, dict) and normalized_prepare_seat_id(item) == seat_id:
            return item
    return None


def _upsert_by_key(items: list, key: str, entry: dict) -> None:
    value = entry.get(key)
    for index, item in enumerate(items):
        if isinstance(item, dict) and item.get(key) == value:
            items[index] = {field: data for field, data in entry.items() if data is not None}
            return
    items.append({field: data for field, data in entry.items() if data is not None})


def _upsert_by_seat_id(items: list, entry: dict) -> None:
    seat_id = normalized_prepare_seat_id(entry)
    for index, item in enumerate(items):
        if isinstance(item, dict) and normalized_prepare_seat_id(item) == seat_id:
            items[index] = {field: data for field, data in entry.items() if data is not None}
            return
    items.append({field: data for field, data in entry.items() if data is not None})


def _upsert_seat_binding(items: list, entry: dict) -> None:
    platform = entry.get("platform") or "napcat"
    user_id = _binding_user_id(entry)
    retained = []
    for item in items:
        if not isinstance(item, dict):
            retained.append(item)
            continue
        item_platform = _request_string(item, "platform") or "napcat"
        if item_platform == platform and _binding_user_id(item) == user_id:
            continue
        retained.append(item)
    items[:] = retained
    items.append({field: data for field, data in entry.items() if data is not None})


def _ensure_list(container: dict, key: str) -> list:
    value = container.get(key)
    if isinstance(value, list):
        return value
    value = []
    container[key] = value
    return value


def _binding_user_id(value: dict) -> str | None:
    return (
        _request_string(value, "platformUserId")
        or _request_string(value, "userId")
        or _request_string(value, "qqUserId")
    )


def _character_confirmation(request: dict) -> dict | None:
    summary = _request_string(request, "confirmationSummary")
    source_event_ids = _string_list(request.get("confirmationSourceEventIds"))
    if summary is None or not source_event_ids:
        return None
    return {"summary": summary, "sourceEventIds": source_event_ids}


def _request_string(request: dict, key: str) -> str | None:
    value = request.get(key)
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _string_list(value) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]
