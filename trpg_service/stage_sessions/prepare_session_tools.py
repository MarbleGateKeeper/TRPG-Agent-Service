from dataclasses import dataclass
import copy
from pathlib import Path

from trpg_service.runners.content_extensions import validate_content_extensions
from trpg_service.stage_sessions.prepare_character_validation import (
    validate_confirmed_prepare_characters,
)
from trpg_service.stage_sessions.prepare_content_extension_state import (
    prepare_content_extension_validation_state,
)
from trpg_service.stage_sessions.prepare_draft_tools import StagePrepareDraftTools
from trpg_service.stage_sessions.prepare_readiness import (
    _contains_instruction_like_string,
    prepare_readiness_status,
)
from trpg_service.stage_sessions.prepare_safety import (
    safety_request_is_private,
    safety_source_event_ids,
    save_private_safety_terms,
    session_safety_from_workspace_safety,
)
from trpg_service.prompt_safety import contains_unsafe_prompt_string


@dataclass
class StagePrepareSessionTools:
    def tool_handlers(self) -> dict:
        return {
            "assemble_session_draft": self.assemble_session_draft,
            "read_prepare_readiness_status": self.read_prepare_readiness_status,
            "record_table_confirmation": self.record_table_confirmation,
            "save_prepare_content_extension": self.save_prepare_content_extension,
            "save_safety_draft": self.save_safety_draft,
            "save_table_gen_setup": self.save_table_gen_setup,
            "save_table_choices": self.save_table_choices,
        }

    def read_prepare_readiness_status(self, request: dict, workspace: dict) -> dict:
        return {"ok": True, "readiness": prepare_readiness_status(workspace)}

    def save_table_choices(self, request: dict, workspace: dict) -> dict:
        selected_difficulty = _request_string(request, "selectedDifficulty")
        selected_optional_rules = (
            _string_list(request["selectedOptionalRules"])
            if isinstance(request.get("selectedOptionalRules"), list)
            else None
        )
        replacing_optional_rules = isinstance(request.get("replaceOptionalRules"), list)
        replacement_optional_rules = (
            _string_list(request["replaceOptionalRules"])
            if replacing_optional_rules
            else None
        )
        effective_optional_rules = (
            replacement_optional_rules
            if replacing_optional_rules
            else selected_optional_rules
        )
        if selected_difficulty is None and effective_optional_rules is None:
            return {"ok": False, "reason": "missing_table_choice"}
        choice_error = self._table_choice_membership_error(
            selected_difficulty,
            effective_optional_rules,
            workspace,
        )
        if choice_error is not None:
            return choice_error
        prepare_workspace = workspace.setdefault("prepareWorkspace", {})
        table_choices = prepare_workspace.setdefault("tableChoices", {})
        if selected_difficulty is not None:
            table_choices["selectedDifficulty"] = selected_difficulty
        if replacing_optional_rules:
            table_choices["selectedOptionalRules"] = replacement_optional_rules or []
        elif selected_optional_rules is not None:
            table_choices["selectedOptionalRules"] = _merged_unique(
                _string_list(table_choices.get("selectedOptionalRules")),
                selected_optional_rules,
            )
        table_choices["sourceEventIds"] = _merged_unique(
            _string_list(table_choices.get("sourceEventIds")),
            _string_list(request.get("sourceEventIds")),
        )
        return {"ok": True, "tableChoices": dict(table_choices)}

    def save_table_gen_setup(self, request: dict, workspace: dict) -> dict:
        table_gen_setup = request.get("tableGenSetup")
        if not isinstance(table_gen_setup, dict) or not table_gen_setup:
            return {"ok": False, "reason": "invalid_table_gen_setup"}
        if _has_unsafe_table_gen_setup(table_gen_setup):
            return {"ok": False, "reason": "unsafe_table_gen_setup"}
        prepare_workspace = workspace.setdefault("prepareWorkspace", {})
        prepare_workspace["tableGenSetup"] = copy.deepcopy(table_gen_setup)
        _append_revision_log(
            prepare_workspace,
            request,
            workspace,
            tool="save_table_gen_setup",
            target={"tableGenSetup": True},
        )
        return {"ok": True, "tableGenSetup": copy.deepcopy(table_gen_setup)}

    def _table_choice_membership_error(
        self,
        selected_difficulty: str | None,
        selected_optional_rules: list[str] | None,
        workspace: dict,
    ) -> dict | None:
        lobby = self._source_lobby(workspace)
        if not isinstance(lobby, dict):
            return None
        allowed_difficulties = _lobby_option_ids(lobby.get("difficultyPresets"))
        if (
            selected_difficulty is not None
            and allowed_difficulties
            and selected_difficulty not in allowed_difficulties
        ):
            return {
                "ok": False,
                "reason": "unknown_difficulty",
                "selectedDifficulty": selected_difficulty,
                "allowedDifficulties": allowed_difficulties,
            }
        allowed_optional_rules = _lobby_option_ids(lobby.get("optionalRules"))
        if selected_optional_rules is not None and allowed_optional_rules:
            unknown_optional_rules = [
                rule
                for rule in selected_optional_rules
                if rule not in allowed_optional_rules
            ]
            if unknown_optional_rules:
                return {
                    "ok": False,
                    "reason": "unknown_optional_rules",
                    "selectedOptionalRules": unknown_optional_rules,
                    "allowedOptionalRules": allowed_optional_rules,
                }
        return None

    def _source_lobby(self, workspace: dict) -> dict | None:
        prepare_workspace = workspace.get("prepareWorkspace")
        if not isinstance(prepare_workspace, dict):
            return None
        source_scenario = prepare_workspace.get("sourceScenario")
        if not isinstance(source_scenario, dict):
            return None
        lobby = source_scenario.get("lobby")
        return lobby if isinstance(lobby, dict) else None

    def save_safety_draft(self, request: dict, workspace: dict) -> dict:
        stop_signal = _request_string(request, "stopSignal")
        lines = _string_list(request.get("lines")) if isinstance(request.get("lines"), list) else None
        veils = _string_list(request.get("veils")) if isinstance(request.get("veils"), list) else None
        no_concerns = request.get("noConcerns") is True
        if stop_signal is None and lines is None and veils is None and not no_concerns:
            return {"ok": False, "reason": "missing_safety_choice"}
        prepare_workspace = workspace.setdefault("prepareWorkspace", {})
        source_event_ids = safety_source_event_ids(request, workspace)
        if safety_request_is_private(request, workspace):
            return save_private_safety_terms(
                request,
                workspace,
                prepare_workspace,
                lines=lines or [],
                veils=veils or [],
                no_concerns=no_concerns,
                source_event_ids=source_event_ids,
            )
        safety = prepare_workspace.setdefault("safetyDraft", {})
        if stop_signal is not None:
            safety["stopSignal"] = stop_signal
        if lines is not None:
            safety["lines"] = _merged_unique(_string_list(safety.get("lines")), lines)
        if veils is not None:
            safety["veils"] = _merged_unique(_string_list(safety.get("veils")), veils)
        safety["sourceEventIds"] = _merged_unique(
            _string_list(safety.get("sourceEventIds")),
            source_event_ids,
        )
        return {"ok": True, "safetyDraft": dict(safety)}

    def record_table_confirmation(self, request: dict, workspace: dict) -> dict:
        summary = _request_string(request, "summary")
        source_event_ids = _string_list(request.get("sourceEventIds"))
        if summary is None or not source_event_ids:
            return {"ok": False, "reason": "missing_table_confirmation"}
        entry = {"summary": summary, "sourceEventIds": source_event_ids}
        prepare_workspace = workspace.setdefault("prepareWorkspace", {})
        ledger = prepare_workspace.setdefault("confirmationLedger", {})
        ledger["table"] = entry
        return {"ok": True, "tableConfirmation": entry}

    def save_prepare_content_extension(self, request: dict, workspace: dict) -> dict:
        content_extension = request.get("contentExtension")
        if not isinstance(content_extension, dict):
            return {"ok": False, "reason": "missing_content_extension"}
        extension_id = _request_string(request, "extensionId") or _request_string(
            content_extension,
            "id",
        )
        if extension_id is None:
            return {"ok": False, "reason": "missing_content_extension_id"}
        content_extension_id = _request_string(content_extension, "id")
        if content_extension_id is not None and content_extension_id != extension_id:
            return {
                "ok": False,
                "reason": "content_extension_id_mismatch",
                "extensionId": extension_id,
                "contentExtensionId": content_extension_id,
            }
        extension_type = _request_string(content_extension, "type")
        if extension_type is None:
            return {"ok": False, "reason": "missing_content_extension_type"}
        if not isinstance(content_extension.get("def"), dict):
            return {"ok": False, "reason": "missing_content_extension_def"}
        content_extension = dict(content_extension)
        content_extension["id"] = extension_id
        content_extension.setdefault("stage", "prepare")
        review_status = _request_string(request, "reviewStatus") or "draft"
        if review_status == "confirmed":
            validation_error = self._content_extension_validation_error(
                workspace.get("prepareWorkspace"),
                [content_extension],
            )
            if validation_error is not None:
                return validation_error
        entry = {
            "extensionId": extension_id,
            "contentExtension": content_extension,
            "reviewStatus": review_status,
            "sourceEventIds": _string_list(request.get("sourceEventIds")),
        }
        prepare_workspace = workspace.setdefault("prepareWorkspace", {})
        drafts = prepare_workspace.setdefault("contentExtensionDrafts", [])
        _upsert_by_key(drafts, "extensionId", entry)
        if entry["reviewStatus"] == "confirmed":
            confirmed = prepare_workspace.setdefault("contentExtensions", [])
            _upsert_by_key(confirmed, "id", content_extension)
        return {"ok": True, "contentExtensionDraft": entry}

    def assemble_session_draft(self, request: dict, workspace: dict) -> dict:
        readiness_workspace = self._readiness_workspace_for_assemble(request, workspace)
        readiness = prepare_readiness_status(readiness_workspace)
        if not readiness.get("ready"):
            return {
                "ok": False,
                "reason": "prepare_not_ready",
                "readiness": readiness,
            }
        readiness_prepare_workspace = readiness_workspace.get("prepareWorkspace")
        if not isinstance(readiness_prepare_workspace, dict):
            readiness_prepare_workspace = {}
        prepare_workspace = workspace.get("prepareWorkspace")
        if not isinstance(prepare_workspace, dict):
            return {"ok": False, "reason": "missing_source_scenario"}
        scenario_id = self._scenario_id(prepare_workspace)
        if scenario_id is None:
            return {"ok": False, "reason": "missing_source_scenario"}
        source_lobby = self._source_lobby(workspace) or {}
        content_mode = _request_string(source_lobby, "contentMode") or "authored-scenario"
        is_toolkit = content_mode in {"toolkit-generator", "hybrid"}
        if is_toolkit:
            player_characters = []
            if not isinstance(prepare_workspace.get("tableGenSetup"), dict):
                return {"ok": False, "reason": "missing_table_gen_setup"}
        else:
            player_characters = self._confirmed_player_characters(prepare_workspace)
            if not player_characters:
                return {
                    "ok": False,
                    "reason": "missing_confirmed_player_characters",
                }
            character_validation_error = validate_confirmed_prepare_characters(
                prepare_workspace,
            )
            if character_validation_error is not None:
                return character_validation_error
            character_content_ref_error = self._character_content_ref_error(
                prepare_workspace,
                player_characters,
            )
            if character_content_ref_error is not None:
                return character_content_ref_error
            selected_difficulty = (
                _request_string(request, "selectedDifficulty")
                or _request_string(
                    prepare_workspace.get("tableChoices") or {},
                    "selectedDifficulty",
                )
            )
            if selected_difficulty is None:
                return {"ok": False, "reason": "missing_selected_difficulty"}
        safety = request.get("safety")
        if not isinstance(safety, dict):
            safety = prepare_workspace.get("safetyDraft")
        if not isinstance(safety, dict) or not _request_string(safety, "stopSignal"):
            return {"ok": False, "reason": "missing_safety"}
        safety_prepare_workspace = (
            readiness_prepare_workspace
            if isinstance(request.get("safety"), dict)
            else prepare_workspace
        )
        safety, safety_error = session_safety_from_workspace_safety(
            safety,
            safety_prepare_workspace,
        )
        if safety_error is not None:
            return safety_error
        confirmation_error = self._confirmation_error(
            prepare_workspace,
            player_characters,
        )
        if confirmation_error is not None:
            return confirmation_error
        session = {
            "meta": {"scenarioId": scenario_id, "schemaVersion": "0.1"},
            "playerCharacters": player_characters,
            "safety": safety,
        }
        if is_toolkit:
            session["tableGenSetup"] = prepare_workspace["tableGenSetup"]
            session.setdefault("playerCharacters", [])
        else:
            session["selectedCasting"] = self._selected_casting(prepare_workspace)
            session["selectedDifficulty"] = selected_difficulty
            session["selectedOptionalRules"] = self._selected_optional_rules(
                request,
                prepare_workspace,
            )
        seats = self._seats_for_confirmed_characters(prepare_workspace, player_characters)
        if seats:
            session["seats"] = seats
        brief = self._brief_spoiler_free_shown(prepare_workspace)
        if brief:
            session["briefSpoilerFreeShown"] = brief
        content_extensions = prepare_workspace.get("contentExtensions")
        if isinstance(content_extensions, list) and content_extensions:
            session["contentExtensions"] = content_extensions
            validation_error = self._content_extension_validation_error(
                prepare_workspace,
                content_extensions,
                state=prepare_content_extension_validation_state(
                    prepare_workspace,
                    session=session,
                    content_extensions=content_extensions,
                ),
            )
            if validation_error is not None:
                return validation_error
        result = StagePrepareDraftTools().save_session_draft(
            {
                "draftId": request.get("draftId"),
                "title": request.get("title"),
                "session": session,
                "sourceEventIds": request.get("sourceEventIds"),
            },
            workspace,
        )
        if not result.get("ok"):
            return result
        return {"ok": True, "session": session, "draft": result["draft"]}

    def _readiness_workspace_for_assemble(self, request: dict, workspace: dict) -> dict:
        effective_workspace = copy.deepcopy(workspace) if isinstance(workspace, dict) else {}
        prepare_workspace = effective_workspace.setdefault("prepareWorkspace", {})
        if not isinstance(prepare_workspace, dict):
            effective_workspace["prepareWorkspace"] = {}
            prepare_workspace = effective_workspace["prepareWorkspace"]

        table_choice_updates = {}
        selected_difficulty = _request_string(request, "selectedDifficulty")
        if selected_difficulty is not None:
            table_choice_updates["selectedDifficulty"] = selected_difficulty
        if isinstance(request.get("selectedOptionalRules"), list):
            table_choice_updates["selectedOptionalRules"] = _string_list(
                request.get("selectedOptionalRules")
            )
        if table_choice_updates:
            table_choices = prepare_workspace.setdefault("tableChoices", {})
            if not isinstance(table_choices, dict):
                table_choices = {}
                prepare_workspace["tableChoices"] = table_choices
            table_choices.update(table_choice_updates)

        safety = request.get("safety")
        if isinstance(safety, dict):
            prepare_workspace["safetyDraft"] = _readiness_safety_draft_from_request(
                safety
            )

        _adapt_content_extensions_for_readiness(prepare_workspace)
        return effective_workspace

    def _scenario_id(self, prepare_workspace: dict) -> str | None:
        source_scenario = prepare_workspace.get("sourceScenario")
        if not isinstance(source_scenario, dict):
            return None
        return _request_string(source_scenario, "scenarioId")

    def _confirmed_player_characters(self, prepare_workspace: dict) -> list[dict]:
        characters: list[dict] = []
        for draft in prepare_workspace.get("playerCharacterDrafts") or []:
            if not isinstance(draft, dict):
                continue
            if draft.get("reviewStatus") != "confirmed":
                continue
            character = draft.get("character")
            if isinstance(character, dict):
                characters.append(dict(character))
        return characters

    def _character_content_ref_error(
        self,
        prepare_workspace: dict,
        player_characters: list[dict],
    ) -> dict | None:
        known_refs = self._known_content_refs(prepare_workspace)
        for character in player_characters:
            for content_ref in _character_content_refs(character):
                if content_ref not in known_refs:
                    return {
                        "ok": False,
                        "reason": "unknown_character_content_ref",
                        "contentRef": content_ref,
                    }
        return None

    def _known_content_refs(self, prepare_workspace: dict) -> set[str]:
        refs: set[str] = set()
        lobby = self._source_lobby({"prepareWorkspace": prepare_workspace}) or {}
        for content_ref in _string_list(lobby.get("contentRefs")):
            refs.add(content_ref)
        character_creation = lobby.get("characterCreation")
        if isinstance(character_creation, dict):
            for content_ref in _string_list(character_creation.get("contentRefs")):
                refs.add(content_ref)
        for option in lobby.get("castingOptions") or []:
            if not isinstance(option, dict):
                continue
            for content_ref in _string_list(option.get("contentRefs")):
                refs.add(content_ref)
            option_creation = option.get("characterCreation")
            if isinstance(option_creation, dict):
                for content_ref in _string_list(option_creation.get("contentRefs")):
                    refs.add(content_ref)
        for extension in prepare_workspace.get("contentExtensions") or []:
            if not isinstance(extension, dict):
                continue
            extension_id = _request_string(extension, "id")
            if extension_id is not None:
                refs.add(extension_id)
        return refs

    def _confirmation_error(
        self,
        prepare_workspace: dict,
        player_characters: list[dict],
    ) -> dict | None:
        ledger = prepare_workspace.get("confirmationLedger")
        if not isinstance(ledger, dict):
            ledger = {}
        confirmed_pc_ids = {
            character["id"]
            for character in player_characters
            if isinstance(character.get("id"), str)
        }
        ledger_confirmed_pc_ids = {
            confirmation["pcId"]
            for confirmation in ledger.get("playerCharacters") or []
            if isinstance(confirmation, dict)
            and isinstance(confirmation.get("pcId"), str)
            and _request_string(confirmation, "summary") is not None
            and _string_list(confirmation.get("sourceEventIds"))
        }
        draft_confirmed_pc_ids = {
            _request_string(draft, "pcId")
            for draft in prepare_workspace.get("playerCharacterDrafts") or []
            if isinstance(draft, dict)
            and draft.get("reviewStatus") == "confirmed"
            and _valid_draft_confirmation(draft.get("confirmation"))
        }
        confirmed_by_either = ledger_confirmed_pc_ids | {
            pc_id for pc_id in draft_confirmed_pc_ids if pc_id is not None
        }
        for pc_id in sorted(confirmed_pc_ids):
            if pc_id not in confirmed_by_either:
                return {
                    "ok": False,
                    "reason": "missing_character_confirmation",
                    "pcId": pc_id,
                }
        table_confirmation = ledger.get("table")
        if not _valid_draft_confirmation(table_confirmation):
            return {"ok": False, "reason": "missing_table_confirmation"}
        return None

    def _selected_casting(self, prepare_workspace: dict) -> list[dict]:
        selected: list[dict] = []
        for draft in prepare_workspace.get("playerCharacterDrafts") or []:
            if not isinstance(draft, dict) or draft.get("reviewStatus") != "confirmed":
                continue
            pc_id = _request_string(draft, "pcId")
            casting_option_ref = _request_string(draft, "castingOptionRef")
            if pc_id and casting_option_ref:
                selected.append(
                    {
                        "castingOptionRef": casting_option_ref,
                        "pcId": pc_id,
                    }
                )
        return selected

    def _selected_optional_rules(
        self,
        request: dict,
        prepare_workspace: dict,
    ) -> list[str]:
        if isinstance(request.get("selectedOptionalRules"), list):
            return _string_list(request["selectedOptionalRules"])
        table_choices = prepare_workspace.get("tableChoices")
        if isinstance(table_choices, dict):
            return _string_list(table_choices.get("selectedOptionalRules"))
        return []

    def _seats_for_confirmed_characters(
        self,
        prepare_workspace: dict,
        player_characters: list[dict],
    ) -> list[dict]:
        confirmed_pc_ids = {
            character["id"]
            for character in player_characters
            if isinstance(character.get("id"), str)
        }
        seats: list[dict] = []
        for seat in prepare_workspace.get("seatDrafts") or []:
            if not isinstance(seat, dict):
                continue
            pc_id = _request_string(seat, "pcId")
            if pc_id is not None and pc_id not in confirmed_pc_ids:
                continue
            seat_id = _request_string(seat, "seatId")
            if seat_id is None:
                continue
            seats.append(
                {
                    field: value
                    for field, value in {
                        "seatId": seat_id,
                        "pcId": pc_id,
                        "displayName": _request_string(seat, "displayName"),
                        "secretObjective": (
                            seat.get("secretObjective")
                            if isinstance(seat.get("secretObjective"), dict)
                            else None
                        ),
                    }.items()
                    if value is not None
                }
            )
        return seats

    def _brief_spoiler_free_shown(self, prepare_workspace: dict) -> str | None:
        source_scenario = prepare_workspace.get("sourceScenario")
        if not isinstance(source_scenario, dict):
            return None
        lobby = source_scenario.get("lobby")
        if not isinstance(lobby, dict):
            return None
        return _request_string(lobby, "briefSpoilerFree")

    def _content_extension_validation_error(
        self,
        prepare_workspace: dict | None,
        content_extensions: list[dict],
        *,
        state: dict | None = None,
    ) -> dict | None:
        if not isinstance(prepare_workspace, dict):
            return {"ok": False, "reason": "missing_source_scenario"}
        source_scenario = prepare_workspace.get("sourceScenario")
        if not isinstance(source_scenario, dict):
            return {"ok": False, "reason": "missing_source_scenario"}
        source_path = _request_string(source_scenario, "path")
        if source_path is None or source_path.startswith("memory://"):
            return {"ok": False, "reason": "unreadable_source_scenario"}
        result = validate_content_extensions(
            Path(source_path),
            content_extensions,
            stage="prepare",
            state=(
                state
                if state is not None
                else prepare_content_extension_validation_state(
                    prepare_workspace,
                    content_extensions=content_extensions,
                )
            ),
        )
        if result.ok:
            return None
        return {
            "ok": False,
            "reason": "content_extension_validation_failed",
            "contentExtensionValidation": {
                "ok": False,
                "errors": result.errors,
            },
        }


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


def _readiness_safety_draft_from_request(safety: dict) -> dict:
    safety_draft = copy.deepcopy(safety)
    per_player_terms = []
    for entry in safety.get("perPlayer") or []:
        if not isinstance(entry, dict):
            continue
        seat = _request_string(entry, "seat") or _request_string(entry, "seatId")
        if seat is None:
            continue
        sentinel = {"seat": seat}
        source_event_ids = _string_list(entry.get("sourceEventIds"))
        if source_event_ids:
            sentinel["sourceEventIds"] = source_event_ids
        per_player_terms.append(sentinel)
    if per_player_terms:
        private_terms = [
            copy.deepcopy(term)
            for term in safety_draft.get("privateTerms") or []
            if isinstance(term, dict)
        ]
        private_terms.extend(per_player_terms)
        safety_draft["privateTerms"] = private_terms
    safety_draft.pop("perPlayer", None)
    return safety_draft


def _adapt_content_extensions_for_readiness(prepare_workspace: dict) -> None:
    content_extensions = prepare_workspace.get("contentExtensions")
    if not isinstance(content_extensions, list):
        return
    prepare_workspace["contentExtensions"] = [
        _readiness_content_extension_item(item) for item in content_extensions
    ]


def _readiness_content_extension_item(item):
    if not isinstance(item, dict):
        return item
    if "id" not in item:
        return {}
    extension_id = item.get("id")
    if isinstance(extension_id, str):
        extension_id = extension_id.strip()
    return {**item, "id": extension_id}


def _lobby_option_ids(value) -> list[str]:
    if not isinstance(value, list):
        return []
    option_ids: list[str] = []
    for item in value:
        if isinstance(item, str) and item.strip():
            option_ids.append(item.strip())
        elif isinstance(item, dict):
            option_id = _request_string(item, "id")
            if option_id is not None:
                option_ids.append(option_id)
    return list(dict.fromkeys(option_ids))


def _merged_unique(existing: list[str], incoming: list[str]) -> list[str]:
    return list(dict.fromkeys([*existing, *incoming]))


def _append_revision_log(
    prepare_workspace: dict,
    request: dict,
    workspace: dict,
    *,
    tool: str,
    target: dict,
) -> None:
    log = prepare_workspace.setdefault("revisionLog", [])
    log.append(
        {
            "tool": tool,
            "target": target,
            "sourceEventIds": safety_source_event_ids(request, workspace),
        }
    )


def _upsert_by_key(items: list, key: str, entry: dict) -> None:
    value = entry.get(key)
    stored = {field: data for field, data in entry.items() if data is not None}
    for index, item in enumerate(items):
        if isinstance(item, dict) and item.get(key) == value:
            items[index] = stored
            return
    items.append(stored)


def _valid_draft_confirmation(value) -> bool:
    if not isinstance(value, dict):
        return False
    return _request_string(value, "summary") is not None and bool(
        _string_list(value.get("sourceEventIds"))
    )


def _character_content_refs(character: dict) -> list[str]:
    refs: list[str] = []

    def visit(node) -> None:
        if isinstance(node, dict):
            content_ref = _request_string(node, "contentRef")
            if content_ref is not None:
                refs.append(content_ref)
            for item in node.values():
                visit(item)
            return
        if isinstance(node, list):
            for item in node:
                visit(item)

    visit(character.get("mechanics"))
    return list(dict.fromkeys(refs))


def _has_unsafe_table_gen_setup(value) -> bool:
    if isinstance(value, str):
        return contains_unsafe_prompt_string(value) or _contains_instruction_like_string(
            value
        )
    if isinstance(value, dict):
        return any(_has_unsafe_table_gen_setup(item) for item in value.values())
    if isinstance(value, list):
        return any(_has_unsafe_table_gen_setup(item) for item in value)
    return False
