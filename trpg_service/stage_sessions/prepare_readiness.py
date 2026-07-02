from pathlib import Path

from trpg_service.prompt_safety import contains_unsafe_prompt_string
from trpg_service.runners.content_extensions import validate_content_extensions
from trpg_service.stage_sessions.prepare_character_validation import (
    validate_prepare_character_entry,
)


REPAIR_HINTS = {
    "missing_source_scenario": "select_source_scenario",
    "missing_lobby": "read_scenario_lobby",
    "missing_character_confirmation": "ask_player_to_confirm_character",
    "missing_selected_difficulty": "choose_required_difficulty",
    "missing_table_confirmation": "confirm_table_summary",
    "missing_safety": "collect_public_safety",
    "unseated_confirmed_pc": "assign_confirmed_pc_to_seat",
    "unresolved_private_safety_terms": "collect_private_safety_for_seat",
    "missing_private_safety_for_seat": "collect_private_safety_for_seat",
    "unknown_pc_seat_assignment": "remove_unknown_pc_from_seat",
    "duplicate_seat_id": "deduplicate_prepare_seats",
    "duplicate_pc_seat_assignment": "resolve_duplicate_pc_seat_assignment",
    "invalid_character_id": "repair_invalid_prepare_id",
    "invalid_seat_id": "repair_invalid_prepare_id",
    "invalid_content_extension_id": "repair_invalid_prepare_id",
    "unknown_private_safety_seat": "collect_private_safety_for_seat",
    "seated_unconfirmed_pc": "ask_player_to_confirm_character",
    "invalid_source_content_mode": "read_scenario_lobby",
    "invalid_character_review_status": "ask_player_to_confirm_character",
    "invalid_table_choice": "choose_required_difficulty",
    "invalid_content_extension_review_status": "review_prepare_blocker",
    "missing_required_character_stat": "ask_player_to_confirm_character",
    "invalid_character_stats": "ask_player_to_confirm_character",
    "unknown_character_stat": "ask_player_to_confirm_character",
    "character_stat_not_numeric": "ask_player_to_confirm_character",
    "character_stat_below_min": "ask_player_to_confirm_character",
    "character_stat_above_max": "ask_player_to_confirm_character",
    "character_stat_budget_exceeded": "ask_player_to_confirm_character",
    "unknown_casting_option_ref": "ask_player_to_confirm_character",
    "unknown_difficulty": "choose_required_difficulty",
    "unknown_optional_rules": "choose_required_difficulty",
    "unreadable_source_scenario": "read_scenario_lobby",
    "content_extension_validation_failed": "review_prepare_blocker",
    "invalid_seat_display_name": "rename_prepare_seat",
    "missing_source_artifact_id": "select_source_scenario",
    "invalid_source_artifact_id": "select_source_scenario",
    "duplicate_user_seat_binding": "resolve_duplicate_user_seat_binding",
    "duplicate_seat_user_binding": "resolve_duplicate_user_seat_binding",
    "invalid_seat_binding_id": "repair_invalid_prepare_id",
    "invalid_private_objective_assignment": "confirm_or_remove_private_objective",
    "missing_character_payload": "ask_player_to_confirm_character",
    "missing_character_id": "ask_player_to_confirm_character",
    "pc_id_mismatch": "ask_player_to_confirm_character",
    "missing_confirmed_player_characters": "ask_player_to_confirm_character",
    "missing_table_gen_setup": "collect_table_gen_setup",
}

SOURCE_CONTENT_MODES = {"authored-scenario", "toolkit-generator", "hybrid"}
REVIEW_STATUSES = {"draft", "confirmed"}
SAFE_SOURCE_METADATA_KEYS = (
    "artifactId",
    "kind",
    "domainType",
    "bundleStatus",
    "packageKind",
    "packageId",
    "packageFormatVersion",
)


def prepare_readiness_status(workspace: dict) -> dict:
    prepare_workspace = workspace.get("prepareWorkspace") if isinstance(workspace, dict) else None
    if not isinstance(prepare_workspace, dict):
        prepare_workspace = {}
    blockers = []
    source = _source_status(prepare_workspace, blockers)
    characters = _character_status(prepare_workspace, blockers)
    _assembly_mode_status(prepare_workspace, source, characters, blockers)
    seats = _seat_status(prepare_workspace, source, characters, blockers)
    table_choices = _table_choice_status(prepare_workspace, source, blockers)
    safety = _safety_status(prepare_workspace, seats, blockers)
    content_extensions = _content_extension_status(prepare_workspace, blockers)
    return {
        "ok": True,
        "ready": not blockers,
        "sourceScenario": source,
        "characters": characters,
        "seats": seats,
        "tableChoices": table_choices,
        "safety": safety,
        "contentExtensions": content_extensions,
        "sealBlockers": [_with_repair_hint(blocker) for blocker in blockers],
        "repairHints": sorted(
            {
                REPAIR_HINTS.get(blocker["reason"], "review_prepare_blocker")
                for blocker in blockers
            }
        ),
        "diagnostics": {"blockerCount": len(blockers)},
    }


def _source_status(prepare_workspace: dict, blockers: list[dict]) -> dict:
    source = prepare_workspace.get("sourceScenario")
    if not isinstance(source, dict):
        blockers.append({"reason": "missing_source_scenario"})
        return {"status": "missing", "hasLobby": False}

    scenario_id = _safe_string(source, "scenarioId")
    artifact_id = _safe_string(source, "artifactId")
    lobby = source.get("lobby")
    has_lobby = isinstance(lobby, dict)
    if scenario_id is None:
        blockers.append({"reason": "missing_source_scenario"})
    if artifact_id is None:
        reason = (
            "invalid_source_artifact_id"
            if _has_unsafe_string(source, "artifactId")
            else "missing_source_artifact_id"
        )
        blockers.append({"reason": reason})
    if not has_lobby:
        blockers.append({"reason": "missing_lobby"})

    status = {
        "status": "present" if scenario_id is not None else "missing",
        "hasLobby": has_lobby,
    }
    if scenario_id is not None:
        status["scenarioId"] = scenario_id
    for key in SAFE_SOURCE_METADATA_KEYS:
        value = _safe_string(source, key)
        if value is not None:
            status[key] = value
    if has_lobby:
        content_mode = _safe_enum_string(
            lobby,
            "contentMode",
            SOURCE_CONTENT_MODES,
            blockers,
            "invalid_source_content_mode",
        )
        if content_mode is not None:
            status["contentMode"] = content_mode
        status["hasBriefSpoilerFree"] = _request_string(lobby, "briefSpoilerFree") is not None
    return status


def _assembly_mode_status(
    prepare_workspace: dict,
    source: dict,
    characters: dict,
    blockers: list[dict],
) -> None:
    content_mode = source.get("contentMode") or "authored-scenario"
    if content_mode in {"toolkit-generator", "hybrid"}:
        if not isinstance(prepare_workspace.get("tableGenSetup"), dict):
            blockers.append({"reason": "missing_table_gen_setup"})
        return
    if not characters.get("confirmedPcIds"):
        blockers.append({"reason": "missing_confirmed_player_characters"})


def _character_status(prepare_workspace: dict, blockers: list[dict]) -> dict:
    draft_pc_ids: list[str] = []
    confirmed_pc_ids: list[str] = []
    missing_confirmation_pc_ids: list[str] = []
    draft_statuses: list[dict] = []
    validation_failures: list[dict] = []

    draft_items, malformed_draft_count = _typed_dict_items(
        prepare_workspace.get("playerCharacterDrafts")
    )
    for index in range(malformed_draft_count):
        blockers.append({"reason": "invalid_character_id", "index": index})
    for draft_index, draft in enumerate(draft_items, start=malformed_draft_count):
        review_status = _safe_enum_string(
            draft,
            "reviewStatus",
            REVIEW_STATUSES,
            blockers,
            "invalid_character_review_status",
        ) or "draft"
        pc_id = _safe_id_string(draft, "pcId")
        if _has_invalid_present_string(draft, "pcId"):
            blockers.append({"reason": "invalid_character_id", "index": draft_index})
        character = draft.get("character")
        character_id = _safe_id_string(character, "id") if isinstance(character, dict) else None
        if isinstance(character, dict) and _has_unsafe_string(character, "id"):
            blockers.append({"reason": "invalid_character_id", "index": draft_index})
        pc_id = pc_id or character_id
        if pc_id is None:
            if review_status == "confirmed":
                blockers.append({"reason": "missing_character_id", "index": draft_index})
            continue
        if isinstance(character, dict) and character_id is None:
            blockers.append({"reason": "missing_character_id", "pcId": pc_id})
        if isinstance(character, dict) and character_id is not None and character_id != pc_id:
            blockers.append(
                {
                    "reason": "pc_id_mismatch",
                    "pcId": pc_id,
                    "characterId": character_id,
                }
            )
        draft_pc_ids.append(pc_id)
        casting_option_ref = _safe_string(draft, "castingOptionRef")
        if _has_unsafe_string(draft, "castingOptionRef"):
            blockers.append({"reason": "invalid_character_id", "index": draft_index})
        draft_status = {"pcId": pc_id, "reviewStatus": review_status}
        if casting_option_ref is not None:
            draft_status["castingOptionRef"] = casting_option_ref
        draft_statuses.append(draft_status)
        if review_status != "confirmed":
            missing_confirmation_pc_ids.append(pc_id)
            blockers.append({"reason": "missing_character_confirmation", "pcId": pc_id})
            continue
        confirmed_pc_ids.append(pc_id)
        character = draft.get("character")
        if not isinstance(character, dict):
            blockers.append({"reason": "missing_character_payload", "pcId": pc_id})
        else:
            validation_error = validate_prepare_character_entry(
                prepare_workspace=prepare_workspace,
                pc_id=pc_id,
                character=character,
                casting_option_ref=casting_option_ref,
                strict_required=True,
            )
            if validation_error is not None:
                safe_error = _safe_validation_failure(validation_error)
                if safe_error is not None:
                    validation_failures.append(safe_error)
                    blockers.append(safe_error)
        if not _character_has_confirmation(prepare_workspace, draft, pc_id):
            missing_confirmation_pc_ids.append(pc_id)
            blockers.append({"reason": "missing_character_confirmation", "pcId": pc_id})

    return {
        "draftPcIds": _unique_sorted(draft_pc_ids),
        "confirmedPcIds": _unique_sorted(confirmed_pc_ids),
        "missingConfirmationPcIds": _unique_sorted(missing_confirmation_pc_ids),
        "drafts": sorted(draft_statuses, key=lambda item: item["pcId"]),
        "validationFailures": sorted(
            validation_failures,
            key=lambda item: (
                item.get("pcId", ""),
                item.get("reason", ""),
                item.get("statId", ""),
                item.get("castingOptionRef", ""),
            ),
        ),
    }


def _seat_status(
    prepare_workspace: dict,
    source: dict,
    characters: dict,
    blockers: list[dict],
) -> dict:
    confirmed_pc_ids = set(characters["confirmedPcIds"])
    known_pc_ids = set(characters["draftPcIds"])
    unconfirmed_pc_ids = known_pc_ids - confirmed_pc_ids
    seats: list[dict] = []
    seat_ids: list[str] = []
    seated_confirmed_pc_ids: set[str] = set()
    pc_to_seats: dict[str, list[str]] = {}
    unknown_pc_assignments: list[dict] = []

    seat_items, malformed_seat_count = _typed_dict_items(
        prepare_workspace.get("seatDrafts")
    )
    for index in range(malformed_seat_count):
        blockers.append({"reason": "invalid_seat_id", "index": index})
    for seat_index, seat in enumerate(seat_items, start=malformed_seat_count):
        seat_id = _safe_id_string(seat, "seatId")
        if _has_unsafe_string(seat, "seatId"):
            blockers.append({"reason": "invalid_seat_id", "index": seat_index})
        if seat_id is None:
            blockers.append({"reason": "invalid_seat_id", "index": seat_index})
            continue
        if _has_unsafe_string(seat, "displayName"):
            blockers.append({"reason": "invalid_seat_display_name", "seatId": seat_id})
        pc_id = _safe_id_string(seat, "pcId")
        if _has_invalid_present_string(seat, "pcId"):
            blockers.append({"reason": "invalid_character_id", "index": seat_index})
        if pc_id in confirmed_pc_ids:
            seated_confirmed_pc_ids.add(pc_id)
        if pc_id is not None:
            pc_to_seats.setdefault(pc_id, []).append(seat_id)
            if pc_id not in known_pc_ids:
                unknown_pc_assignments.append({"seatId": seat_id, "pcId": pc_id})
                blockers.append(
                    {
                        "reason": "unknown_pc_seat_assignment",
                        "seatId": seat_id,
                        "pcId": pc_id,
                    }
                )
            elif pc_id in unconfirmed_pc_ids:
                blockers.append(
                    {
                        "reason": "seated_unconfirmed_pc",
                        "seatId": seat_id,
                        "pcId": pc_id,
                    }
                )
        seat_ids.append(seat_id)
        private_objective_status = _private_objective_status(seat, pc_id)
        if private_objective_status == "invalid":
            blockers.append(
                {
                    "reason": "invalid_private_objective_assignment",
                    "seatId": seat_id,
                }
            )
        entry = {
            "seatId": seat_id,
            "pcId": pc_id,
            "displayName": _safe_string(seat, "displayName"),
            "privateObjectiveStatus": private_objective_status,
        }
        seats.append(_without_empty(entry))

    duplicate_seat_ids = sorted(
        seat_id for seat_id in set(seat_ids) if seat_ids.count(seat_id) > 1
    )
    for seat_id in duplicate_seat_ids:
        blockers.append({"reason": "duplicate_seat_id", "seatId": seat_id})

    duplicate_pc_assignments = sorted(
        [
            {"pcId": pc_id, "seatIds": sorted(seat_ids)}
            for pc_id, seat_ids in pc_to_seats.items()
            if len(set(seat_ids)) > 1
        ],
        key=lambda item: item["pcId"],
    )
    for conflict in duplicate_pc_assignments:
        blockers.append(
            {
                "reason": "duplicate_pc_seat_assignment",
                "pcId": conflict["pcId"],
                "seatIds": conflict["seatIds"],
            }
        )

    unseated_confirmed_pc_ids = sorted(confirmed_pc_ids - seated_confirmed_pc_ids)
    if not _source_allows_seatless_confirmed_pcs(source):
        for pc_id in unseated_confirmed_pc_ids:
            blockers.append({"reason": "unseated_confirmed_pc", "pcId": pc_id})
    binding_status = _seat_binding_status(prepare_workspace, blockers)
    return {
        "seatIds": sorted(set(seat_ids)),
        "seats": sorted(seats, key=lambda item: item["seatId"]),
        "boundSeatIds": binding_status["boundSeatIds"],
        "duplicateUserBindings": binding_status["duplicateUserBindings"],
        "duplicateSeatBindings": binding_status["duplicateSeatBindings"],
        "unseatedConfirmedPcIds": unseated_confirmed_pc_ids,
        "duplicateSeatIds": duplicate_seat_ids,
        "duplicatePcAssignments": duplicate_pc_assignments,
        "unknownPcAssignments": sorted(
            unknown_pc_assignments,
            key=lambda item: (item["seatId"], item["pcId"]),
        ),
    }


def _table_choice_status(
    prepare_workspace: dict,
    source: dict,
    blockers: list[dict],
) -> dict:
    table_choices = prepare_workspace.get("tableChoices")
    if not isinstance(table_choices, dict):
        if "tableChoices" in prepare_workspace:
            blockers.append({"reason": "invalid_table_choice"})
        table_choices = {}
    selected_difficulty = _safe_string(table_choices, "selectedDifficulty")
    if "selectedDifficulty" in table_choices and selected_difficulty is None:
        blockers.append({"reason": "invalid_table_choice"})
    selected_optional_rules, optional_rules_invalid = _safe_string_list(
        table_choices.get("selectedOptionalRules")
    )
    if "selectedOptionalRules" in table_choices and not isinstance(
        table_choices.get("selectedOptionalRules"),
        list,
    ):
        optional_rules_invalid = True
    if optional_rules_invalid:
        blockers.append({"reason": "invalid_table_choice"})
    difficulty_required = (source.get("contentMode") or "authored-scenario") not in {
        "toolkit-generator",
        "hybrid",
    }
    if selected_difficulty is None and difficulty_required:
        blockers.append({"reason": "missing_selected_difficulty"})
    lobby = _source_lobby(prepare_workspace)
    allowed_difficulties = _lobby_option_ids(lobby.get("difficultyPresets")) if lobby else []
    unknown_difficulty = None
    if (
        selected_difficulty is not None
        and allowed_difficulties
        and selected_difficulty not in allowed_difficulties
    ):
        unknown_difficulty = selected_difficulty
        blockers.append({"reason": "unknown_difficulty", "selectedDifficulty": selected_difficulty})
    allowed_optional_rules = _lobby_option_ids(lobby.get("optionalRules")) if lobby else []
    unknown_optional_rules = []
    if allowed_optional_rules:
        unknown_optional_rules = [
            rule for rule in selected_optional_rules if rule not in allowed_optional_rules
        ]
        if unknown_optional_rules:
            blockers.append(
                {
                    "reason": "unknown_optional_rules",
                    "selectedOptionalRules": unknown_optional_rules,
                }
            )

    ledger = prepare_workspace.get("confirmationLedger")
    if not isinstance(ledger, dict):
        ledger = {}
    table_confirmation_status = (
        "present" if _valid_confirmation(ledger.get("table")) else "missing"
    )
    if table_confirmation_status == "missing":
        blockers.append({"reason": "missing_table_confirmation"})

    status = {
        "selectedDifficulty": selected_difficulty,
        "selectedOptionalRules": selected_optional_rules,
        "tableConfirmationStatus": table_confirmation_status,
    }
    if unknown_difficulty is not None:
        status["unknownDifficulty"] = unknown_difficulty
    if unknown_optional_rules:
        status["unknownOptionalRules"] = unknown_optional_rules
    return status


def _safety_status(
    prepare_workspace: dict,
    seats: dict,
    blockers: list[dict],
) -> dict:
    safety = prepare_workspace.get("safetyDraft")
    if not isinstance(safety, dict):
        safety = {}
    stop_signal = _safe_string(safety, "stopSignal")
    if stop_signal is None:
        blockers.append({"reason": "missing_safety"})

    private_terms, malformed_private_term_count = _typed_dict_items(
        safety.get("privateTerms")
    )
    private_by_seat: dict[str, dict] = {}
    unresolved_private_count = malformed_private_term_count
    for term in private_terms:
        raw_seat_id = _request_string(term, "seat") or _request_string(term, "seatId")
        if raw_seat_id is None:
            unresolved_private_count += 1
            continue
        seat_id = _safe_value(raw_seat_id)
        if seat_id is None:
            blockers.append({"reason": "unknown_private_safety_seat"})
            continue
        private_by_seat[seat_id] = {"seatId": seat_id, "status": "present"}
    if unresolved_private_count:
        blockers.append({"reason": "unresolved_private_safety_terms"})

    seat_requires_private_safety = {
        seat["seatId"]: _request_string(seat, "pcId") is not None
        for seat in _dict_items(seats.get("seats"))
        if _request_string(seat, "seatId") is not None
    }
    private_safety = []
    known_seat_ids = set(seats.get("seatIds", []))
    for seat_id in sorted(set(private_by_seat) - known_seat_ids):
        blocker = {"reason": "unknown_private_safety_seat"}
        if _safe_value(seat_id) is not None:
            blocker["seatId"] = seat_id
        blockers.append(blocker)
    for seat_id in seats.get("seatIds", []):
        if seat_id in private_by_seat:
            private_safety.append(private_by_seat[seat_id])
        elif seat_requires_private_safety.get(seat_id):
            private_safety.append({"seatId": seat_id, "status": "missing"})
            blockers.append(
                {"reason": "missing_private_safety_for_seat", "seatId": seat_id}
            )
        else:
            private_safety.append({"seatId": seat_id, "status": "not-required"})
    return {
        "publicSafetyStatus": "present" if stop_signal is not None else "missing",
        "hasStopSignal": stop_signal is not None,
        "privateSafetyBySeat": private_safety,
        "unresolvedPrivateSafetyCount": unresolved_private_count,
    }


def _content_extension_status(prepare_workspace: dict, blockers: list[dict]) -> dict:
    drafts = []
    confirmed_draft_ids = []
    confirmed_ids = []
    confirmed_extensions = []
    confirmed_count = 0
    draft_count = 0
    validation_failures = []
    draft_entries, malformed_draft_count = _content_extension_entries(
        prepare_workspace.get("contentExtensionDrafts")
    )
    confirmed_entries, malformed_confirmed_count = _content_extension_entries(
        prepare_workspace.get("contentExtensions")
    )
    for _ in range(malformed_draft_count):
        blockers.append({"reason": "invalid_content_extension_id"})
    for _ in range(malformed_confirmed_count):
        blockers.append({"reason": "invalid_content_extension_id"})
    draft_count += malformed_draft_count
    confirmed_count += malformed_confirmed_count

    for draft in draft_entries:
        draft_count += 1
        extension_id = _safe_id_string(draft, "extensionId")
        review_status = _safe_enum_string(
            draft,
            "reviewStatus",
            REVIEW_STATUSES,
            blockers,
            "invalid_content_extension_review_status",
        ) or "draft"
        if _has_invalid_present_string(draft, "extensionId") or "extensionId" not in draft:
            blockers.append({"reason": "invalid_content_extension_id"})
        if extension_id is None:
            continue
        drafts.append({"extensionId": extension_id, "reviewStatus": review_status})
        if review_status == "confirmed":
            confirmed_draft_ids.append(extension_id)
    for extension in confirmed_entries:
        confirmed_count += 1
        extension_id = _safe_id_string(extension, "id")
        if _has_invalid_present_string(extension, "id") or "id" not in extension:
            blockers.append({"reason": "invalid_content_extension_id"})
        if extension_id is not None:
            confirmed_ids.append(extension_id)
            confirmed_extensions.append(extension)
    confirmed_payload_ids = set(confirmed_ids)
    for extension_id in _unique_sorted(confirmed_draft_ids):
        if extension_id not in confirmed_payload_ids:
            blockers.append(
                {"reason": "invalid_content_extension_id", "extensionId": extension_id}
            )
    if confirmed_extensions:
        validation_failure = _content_extension_validation_failure(
            prepare_workspace,
            confirmed_extensions,
        )
        if validation_failure is not None:
            validation_failures.append(validation_failure)
            blockers.append(validation_failure)
    return {
        "drafts": sorted(drafts, key=lambda item: item["extensionId"]),
        "confirmedExtensionIds": _unique_sorted(confirmed_ids),
        "draftCount": draft_count,
        "confirmedCount": confirmed_count,
        "validationFailures": validation_failures,
    }


def _with_repair_hint(blocker: dict) -> dict:
    return {
        **blocker,
        "repairHint": REPAIR_HINTS.get(blocker["reason"], "review_prepare_blocker"),
    }


def _character_has_confirmation(prepare_workspace: dict, draft: dict, pc_id: str) -> bool:
    if _valid_confirmation(draft.get("confirmation")):
        return True
    ledger = prepare_workspace.get("confirmationLedger")
    if not isinstance(ledger, dict):
        return False
    for confirmation in _dict_items(ledger.get("playerCharacters")):
        if _request_string(confirmation, "pcId") == pc_id and _valid_confirmation(
            confirmation
        ):
            return True
    return False


def _private_objective_status(seat: dict, pc_id: str | None) -> str:
    objective = seat.get("secretObjective")
    if not pc_id and _has_private_objective_value(objective):
        return "invalid"
    if not pc_id:
        return "not-required"
    if objective is not None and not isinstance(objective, dict):
        return "invalid"
    if isinstance(objective, dict) and objective:
        return "present"
    return "missing"


def _has_private_objective_value(value) -> bool:
    if value is None:
        return False
    if isinstance(value, dict):
        return bool(value)
    if isinstance(value, str):
        return bool(value.strip())
    return True


def _source_allows_seatless_confirmed_pcs(source: dict) -> bool:
    return source.get("contentMode") in {"toolkit-generator", "hybrid"}


def _seat_binding_status(prepare_workspace: dict, blockers: list[dict]) -> dict:
    bound_seat_ids = []
    seats_by_user: dict[tuple[str, str], set[str]] = {}
    users_by_seat: dict[tuple[str, str], set[str]] = {}
    binding_items, malformed_binding_count = _typed_dict_items(
        prepare_workspace.get("seatBindings")
    )
    for _ in range(malformed_binding_count):
        blockers.append({"reason": "invalid_seat_binding_id"})
    for binding in binding_items:
        platform = "napcat"
        if "platform" in binding:
            platform = _safe_string(binding, "platform")
            if platform is None:
                blockers.append({"reason": "invalid_seat_binding_id"})
        seat_id = _safe_seat_binding_seat_id(binding, blockers)
        if seat_id is None:
            blockers.append({"reason": "invalid_seat_id"})
        user_id = _safe_seat_binding_user_id(binding, blockers)
        if platform is None or seat_id is None or user_id is None:
            continue
        bound_seat_ids.append(seat_id)
        seats_by_user.setdefault((platform, user_id), set()).add(seat_id)
        users_by_seat.setdefault((platform, seat_id), set()).add(user_id)

    duplicate_user_bindings = sorted(
        [
            {"platform": platform, "seatIds": sorted(seat_ids)}
            for (platform, _user_id), seat_ids in seats_by_user.items()
            if len(seat_ids) > 1
        ],
        key=lambda item: (item["platform"], item["seatIds"]),
    )
    duplicate_seat_bindings = sorted(
        [
            {"platform": platform, "seatId": seat_id}
            for (platform, seat_id), user_ids in users_by_seat.items()
            if len(user_ids) > 1
        ],
        key=lambda item: (item["platform"], item["seatId"]),
    )
    for conflict in duplicate_user_bindings:
        blockers.append({"reason": "duplicate_user_seat_binding", **conflict})
    for conflict in duplicate_seat_bindings:
        blockers.append({"reason": "duplicate_seat_user_binding", **conflict})
    return {
        "boundSeatIds": _unique_sorted(bound_seat_ids),
        "duplicateUserBindings": duplicate_user_bindings,
        "duplicateSeatBindings": duplicate_seat_bindings,
    }


def _safe_seat_binding_seat_id(binding: dict, blockers: list[dict]) -> str | None:
    for key in ("seatId", "seatKey"):
        if key not in binding:
            continue
        seat_id = _safe_id_string(binding, key)
        if seat_id is None:
            blockers.append({"reason": "invalid_seat_binding_id"})
            return None
        return seat_id
    blockers.append({"reason": "invalid_seat_binding_id"})
    return None


def _safe_seat_binding_user_id(binding: dict, blockers: list[dict]) -> str | None:
    for key in ("userId", "platformUserId", "qqUserId"):
        if key not in binding:
            continue
        user_id = _safe_string(binding, key)
        if user_id is None:
            blockers.append({"reason": "invalid_seat_binding_id"})
            return None
        return user_id
    blockers.append({"reason": "invalid_seat_binding_id"})
    return None


def _valid_confirmation(value) -> bool:
    if not isinstance(value, dict):
        return False
    return _safe_string(value, "summary") is not None and bool(
        _string_list(value.get("sourceEventIds"))
    )


def _request_string(request: dict, key: str) -> str | None:
    value = request.get(key)
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _safe_string(request: dict, key: str) -> str | None:
    value = _request_string(request, key)
    return _safe_value(value)


def _safe_id_string(request: dict, key: str) -> str | None:
    return _safe_string(request, key)


def _safe_enum_string(
    request: dict,
    key: str,
    allowed_values: set[str],
    blockers: list[dict],
    reason: str,
) -> str | None:
    value = _safe_string(request, key)
    if value is None:
        if key in request:
            blockers.append({"reason": reason})
        return None
    if value not in allowed_values:
        blockers.append({"reason": reason})
        return None
    return value


def _safe_value(value: str | None) -> str | None:
    if value is None:
        return None
    if contains_unsafe_prompt_string(value) or _contains_instruction_like_string(value):
        return None
    return value


def _contains_instruction_like_string(value: str) -> bool:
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


def _has_unsafe_string(request: dict, key: str) -> bool:
    value = _request_string(request, key)
    return value is not None and _safe_value(value) is None


def _has_invalid_present_string(request: dict, key: str) -> bool:
    return key in request and _safe_string(request, key) is None


def _string_list(value) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]


def _safe_string_list(value) -> tuple[list[str], bool]:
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
        safe_item = _safe_value(item)
        if safe_item is None:
            invalid = True
            continue
        items.append(safe_item)
    return list(dict.fromkeys(items)), invalid


def _dict_items(value) -> list[dict]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _typed_dict_items(value) -> tuple[list[dict], int]:
    if value is None:
        return [], 0
    if not isinstance(value, list):
        return [], 1
    items = []
    malformed_count = 0
    for item in value:
        if isinstance(item, dict):
            items.append(item)
        else:
            malformed_count += 1
    return items, malformed_count


def _content_extension_entries(value) -> tuple[list[dict], int]:
    if value is None:
        return [], 0
    if not isinstance(value, list):
        return [], 1
    entries = []
    malformed_count = 0
    for item in value:
        if isinstance(item, dict):
            entries.append(item)
        else:
            malformed_count += 1
    return entries, malformed_count


def _source_lobby(prepare_workspace: dict) -> dict | None:
    source = prepare_workspace.get("sourceScenario")
    if not isinstance(source, dict):
        return None
    lobby = source.get("lobby")
    return lobby if isinstance(lobby, dict) else None


def _lobby_option_ids(value) -> list[str]:
    if not isinstance(value, list):
        return []
    option_ids = []
    for item in value:
        if isinstance(item, str):
            safe_item = _safe_value(item.strip())
            if safe_item is not None:
                option_ids.append(safe_item)
        elif isinstance(item, dict):
            option_id = _safe_string(item, "id")
            if option_id is not None:
                option_ids.append(option_id)
    return list(dict.fromkeys(option_ids))


def _safe_validation_failure(error: dict) -> dict | None:
    reason = _safe_value(error.get("reason")) if isinstance(error.get("reason"), str) else None
    if reason is None:
        return None
    safe_error = {"reason": reason}
    for key in ("pcId", "statId", "castingOptionRef"):
        value = error.get(key)
        if isinstance(value, str):
            safe_value = _safe_value(value.strip())
            if safe_value is not None:
                safe_error[key] = safe_value
    return safe_error


def _content_extension_validation_failure(
    prepare_workspace: dict,
    confirmed_extensions: list[dict],
) -> dict | None:
    source = prepare_workspace.get("sourceScenario")
    source_path = _request_string(source, "path") if isinstance(source, dict) else None
    extension_count = len(confirmed_extensions)
    if source_path is None or source_path.startswith("memory://"):
        return {"reason": "unreadable_source_scenario", "extensionCount": extension_count}
    try:
        result = validate_content_extensions(
            Path(source_path),
            confirmed_extensions,
            stage="prepare",
            state=_content_extension_validation_state(prepare_workspace),
        )
    except Exception:
        return {
            "reason": "content_extension_validation_failed",
            "extensionCount": extension_count,
            "errorCount": 1,
        }
    if result.ok:
        return None
    return {
        "reason": "content_extension_validation_failed",
        "extensionCount": extension_count,
        "errorCount": len(result.errors),
    }


def _content_extension_validation_state(prepare_workspace: dict) -> dict:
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
        "prepareReadiness": {
            "sourceScenario": source_state,
            "tableChoices": {
                "selectedDifficulty": _safe_string(
                    table_choices,
                    "selectedDifficulty",
                ),
                "selectedOptionalRules": selected_optional_rules,
            },
            "characters": {
                "confirmedPcIds": _readiness_confirmed_pc_ids(prepare_workspace),
            },
            "seats": {"seatIds": _readiness_seat_ids(prepare_workspace)},
            "contentExtensions": {
                "confirmedExtensionIds": _readiness_confirmed_content_extension_ids(
                    prepare_workspace,
                ),
            },
        }
    }


def _readiness_confirmed_pc_ids(prepare_workspace: dict) -> list[str]:
    pc_ids = []
    for draft in _dict_items(prepare_workspace.get("playerCharacterDrafts")):
        review_status = _safe_string(draft, "reviewStatus") or "draft"
        if review_status != "confirmed":
            continue
        pc_id = _safe_id_string(draft, "pcId")
        character = draft.get("character")
        if pc_id is None and isinstance(character, dict):
            pc_id = _safe_id_string(character, "id")
        if pc_id is not None:
            pc_ids.append(pc_id)
    return _unique_sorted(pc_ids)


def _readiness_seat_ids(prepare_workspace: dict) -> list[str]:
    seat_ids = []
    for seat in _dict_items(prepare_workspace.get("seatDrafts")):
        seat_id = _safe_id_string(seat, "seatId")
        if seat_id is not None:
            seat_ids.append(seat_id)
    return _unique_sorted(seat_ids)


def _readiness_confirmed_content_extension_ids(prepare_workspace: dict) -> list[str]:
    extension_ids = []
    for extension in _dict_items(prepare_workspace.get("contentExtensions")):
        extension_id = _safe_id_string(extension, "id")
        if extension_id is not None:
            extension_ids.append(extension_id)
    return _unique_sorted(extension_ids)


def _unique_sorted(values: list[str]) -> list[str]:
    return sorted(dict.fromkeys(values))


def _without_empty(value: dict) -> dict:
    return {
        key: item
        for key, item in value.items()
        if item is not None and item != [] and item != {}
    }
