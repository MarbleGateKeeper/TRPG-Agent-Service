from dataclasses import dataclass

from trpg_service.stage_sessions.prepare_character_validation import (
    validate_prepare_character_entry,
)


@dataclass
class StagePreparePlayerTools:
    def tool_handlers(self) -> dict:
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
        seat_id = _request_string(request, "seatId")
        if seat_id is None:
            return {"ok": False, "reason": "missing_seat_id"}
        entry = {
            "seatId": seat_id,
            "pcId": _request_string(request, "pcId"),
            "displayName": _request_string(request, "displayName"),
            "secretObjective": (
                request.get("secretObjective")
                if isinstance(request.get("secretObjective"), dict)
                else None
            ),
            "sourceEventIds": _string_list(request.get("sourceEventIds")),
        }
        prepare_workspace = workspace.setdefault("prepareWorkspace", {})
        seats = prepare_workspace.setdefault("seatDrafts", [])
        existing = _find_by_key(seats, "seatId", seat_id)
        if existing is not None and entry["secretObjective"] is None:
            entry["secretObjective"] = existing.get("secretObjective")
        _upsert_by_key(seats, "seatId", entry)
        result = {"ok": True, "seatDraft": entry}
        if seat_binding := self._seat_binding(request, seat_id):
            bindings = prepare_workspace.setdefault("seatBindings", [])
            _upsert_by_key(bindings, "userId", seat_binding)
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
        user_id = (
            _request_string(request, "platformUserId")
            or _request_string(request, "userId")
            or _request_string(request, "qqUserId")
        )
        if user_id is None:
            return None
        platform = _request_string(request, "platform") or "napcat"
        return {"platform": platform, "userId": user_id, "seatId": seat_id}


def _find_by_key(items: list, key: str, value: str) -> dict | None:
    for item in items:
        if isinstance(item, dict) and item.get(key) == value:
            return item
    return None


def _upsert_by_key(items: list, key: str, entry: dict) -> None:
    value = entry.get(key)
    for index, item in enumerate(items):
        if isinstance(item, dict) and item.get(key) == value:
            items[index] = {field: data for field, data in entry.items() if data is not None}
            return
    items.append({field: data for field, data in entry.items() if data is not None})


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
