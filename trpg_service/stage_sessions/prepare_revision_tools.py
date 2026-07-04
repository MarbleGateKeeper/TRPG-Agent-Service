from dataclasses import dataclass

from trpg_service.stage_sessions.prepare_safety import safety_source_event_ids
from trpg_service.stage_sessions.prepare_state import (
    merged_unique as _merged_unique,
)
from trpg_service.stage_sessions.prepare_state import (
    request_string as _request_string,
)
from trpg_service.stage_sessions.prepare_state import (
    string_list as _string_list,
)
from trpg_service.stage_sessions.prepare_state import (
    without_empty as _without_empty,
)
from trpg_service.stage_sessions.tool_registry import ToolDefinitionProviderMixin


@dataclass
class StagePrepareRevisionTools(ToolDefinitionProviderMixin):
    def _tool_handlers(self) -> dict:
        return {
            "clear_seat_pc": self.clear_seat_pc,
            "remove_prepare_seat": self.remove_prepare_seat,
            "remove_private_safety_term": self.remove_private_safety_term,
            "retire_player_character": self.retire_player_character,
            "unbind_seat_user": self.unbind_seat_user,
            "withdraw_content_extension": self.withdraw_content_extension,
        }

    def remove_prepare_seat(self, request: dict, workspace: dict) -> dict:
        seat_id = _seat_id(request)
        if seat_id is None:
            return {"ok": False, "reason": "missing_seat_id"}
        prepare_workspace = workspace.setdefault("prepareWorkspace", {})
        seats = _list_value(prepare_workspace, "seatDrafts")
        removed_seat = None
        retained_seats = []
        for seat in seats:
            if isinstance(seat, dict) and _seat_id(seat) == seat_id:
                removed_seat = seat
                continue
            retained_seats.append(seat)
        if removed_seat is None:
            return {"ok": False, "reason": "seat_not_found", "seatId": seat_id}
        prepare_workspace["seatDrafts"] = retained_seats
        bindings = _list_value(prepare_workspace, "seatBindings")
        removed_bindings = [
            binding
            for binding in bindings
            if isinstance(binding, dict) and _seat_id(binding) == seat_id
        ]
        prepare_workspace["seatBindings"] = [
            binding
            for binding in bindings
            if not (isinstance(binding, dict) and _seat_id(binding) == seat_id)
        ]
        _append_revision_log(
            prepare_workspace,
            request,
            workspace,
            tool="remove_prepare_seat",
            target={"seatId": seat_id},
        )
        return {
            "ok": True,
            "removed": _without_empty(
                {
                    "seatDraft": removed_seat,
                    "seatBindings": removed_bindings,
                }
            ),
        }

    def clear_seat_pc(self, request: dict, workspace: dict) -> dict:
        seat_id = _seat_id(request)
        if seat_id is None:
            return {"ok": False, "reason": "missing_seat_id"}
        prepare_workspace = workspace.setdefault("prepareWorkspace", {})
        seat = _find_seat(prepare_workspace, seat_id)
        if seat is None:
            return {"ok": False, "reason": "seat_not_found", "seatId": seat_id}
        seat.pop("pcId", None)
        seat.pop("secretObjective", None)
        _append_revision_log(
            prepare_workspace,
            request,
            workspace,
            tool="clear_seat_pc",
            target={"seatId": seat_id},
        )
        return {"ok": True, "seatDraft": dict(seat)}

    def retire_player_character(self, request: dict, workspace: dict) -> dict:
        pc_id = _request_string(request, "pcId")
        if pc_id is None:
            return {"ok": False, "reason": "missing_pc_id"}
        prepare_workspace = workspace.setdefault("prepareWorkspace", {})
        drafts = _list_value(prepare_workspace, "playerCharacterDrafts")
        retired = None
        retained_drafts = []
        for draft in drafts:
            if isinstance(draft, dict) and _request_string(draft, "pcId") == pc_id:
                retired = draft
                continue
            retained_drafts.append(draft)
        prepare_workspace["playerCharacterDrafts"] = retained_drafts

        ledger = prepare_workspace.get("confirmationLedger")
        if isinstance(ledger, dict):
            confirmations = ledger.get("playerCharacters")
            if isinstance(confirmations, list):
                ledger["playerCharacters"] = [
                    confirmation
                    for confirmation in confirmations
                    if not (
                        isinstance(confirmation, dict)
                        and _request_string(confirmation, "pcId") == pc_id
                    )
                ]

        for seat in _list_value(prepare_workspace, "seatDrafts"):
            if not isinstance(seat, dict):
                continue
            if _request_string(seat, "pcId") == pc_id:
                seat.pop("pcId", None)
                seat.pop("secretObjective", None)

        _append_revision_log(
            prepare_workspace,
            request,
            workspace,
            tool="retire_player_character",
            target={"pcId": pc_id},
        )
        return {"ok": True, "retired": {**(retired or {}), "pcId": pc_id}}

    def unbind_seat_user(self, request: dict, workspace: dict) -> dict:
        user_id = _request_string(request, "userId") or _request_string(
            request, "platformUserId"
        )
        if user_id is None:
            return {"ok": False, "reason": "missing_user_id"}
        platform = _request_string(request, "platform") or "napcat"
        prepare_workspace = workspace.setdefault("prepareWorkspace", {})
        bindings = _list_value(prepare_workspace, "seatBindings")
        removed = None
        retained = []
        for binding in bindings:
            if not isinstance(binding, dict):
                retained.append(binding)
                continue
            binding_platform = _request_string(binding, "platform") or "napcat"
            if (
                removed is None
                and binding_platform == platform
                and _request_string(binding, "userId") == user_id
            ):
                removed = binding
                continue
            retained.append(binding)
        if removed is None:
            return {"ok": False, "reason": "seat_binding_not_found", "userId": user_id}
        prepare_workspace["seatBindings"] = retained
        _append_revision_log(
            prepare_workspace,
            request,
            workspace,
            tool="unbind_seat_user",
            target={"platform": platform, "userId": user_id},
        )
        return {"ok": True, "removed": removed}

    def remove_private_safety_term(self, request: dict, workspace: dict) -> dict:
        seat = _request_string(request, "seat") or _request_string(request, "seatId")
        user_id = _request_string(request, "userId") or _request_string(
            request, "platformUserId"
        )
        if seat is None and user_id is None:
            return {"ok": False, "reason": "missing_private_safety_term_ref"}
        prepare_workspace = workspace.setdefault("prepareWorkspace", {})
        safety = prepare_workspace.setdefault("safetyDraft", {})
        private_terms = safety.setdefault("privateTerms", [])
        removed = None
        retained = []
        for term in private_terms:
            if not isinstance(term, dict):
                retained.append(term)
                continue
            matches = (
                _request_string(term, "seat") == seat
                if seat is not None
                else _request_string(term, "userId") == user_id
            )
            if removed is None and matches:
                removed = term
                continue
            retained.append(term)
        if removed is None:
            return {"ok": False, "reason": "private_safety_term_not_found"}
        safety["privateTerms"] = retained
        target = {"seat": seat} if seat is not None else {"userId": user_id}
        _append_revision_log(
            prepare_workspace,
            request,
            workspace,
            tool="remove_private_safety_term",
            target=target,
        )
        return {"ok": True, "removed": removed}

    def withdraw_content_extension(self, request: dict, workspace: dict) -> dict:
        extension_id = _request_string(request, "extensionId")
        if extension_id is None:
            return {"ok": False, "reason": "missing_content_extension_id"}
        prepare_workspace = workspace.setdefault("prepareWorkspace", {})
        drafts = _list_value(prepare_workspace, "contentExtensionDrafts")
        draft = _find_content_extension_draft(drafts, extension_id)
        if draft is None:
            return {
                "ok": False,
                "reason": "content_extension_not_found",
                "extensionId": extension_id,
            }
        draft["reviewStatus"] = "withdrawn"
        source_event_ids = safety_source_event_ids(request, workspace)
        if source_event_ids:
            draft["sourceEventIds"] = _merged_unique(
                _string_list(draft.get("sourceEventIds")),
                source_event_ids,
            )
        confirmed = _list_value(prepare_workspace, "contentExtensions")
        prepare_workspace["contentExtensions"] = [
            extension
            for extension in confirmed
            if not (
                isinstance(extension, dict)
                and _request_string(extension, "id") == extension_id
            )
        ]
        _append_revision_log(
            prepare_workspace,
            request,
            workspace,
            tool="withdraw_content_extension",
            target={"extensionId": extension_id},
            source_event_ids=source_event_ids,
        )
        return {"ok": True, "contentExtensionDraft": draft}


def _append_revision_log(
    prepare_workspace: dict,
    request: dict,
    workspace: dict,
    *,
    tool: str,
    target: dict,
    source_event_ids: list[str] | None = None,
) -> None:
    log = prepare_workspace.setdefault("revisionLog", [])
    log.append(
        {
            "tool": tool,
            "target": target,
            "sourceEventIds": (
                source_event_ids
                if source_event_ids is not None
                else safety_source_event_ids(request, workspace)
            ),
        }
    )


def _find_seat(prepare_workspace: dict, seat_id: str) -> dict | None:
    for seat in _list_value(prepare_workspace, "seatDrafts"):
        if isinstance(seat, dict) and _seat_id(seat) == seat_id:
            return seat
    return None


def _find_content_extension_draft(drafts: list, extension_id: str) -> dict | None:
    for draft in drafts:
        if not isinstance(draft, dict):
            continue
        if _request_string(draft, "extensionId") == extension_id:
            return draft
    return None


def _seat_id(value: dict) -> str | None:
    return (
        _request_string(value, "seatId")
        or _request_string(value, "seat")
        or _request_string(value, "seatKey")
    )


def _list_value(container: dict, key: str) -> list:
    value = container.get(key)
    if isinstance(value, list):
        return value
    value = []
    container[key] = value
    return value

