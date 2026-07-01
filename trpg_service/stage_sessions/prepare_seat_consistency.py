def validate_prepare_seat_assignment(request: dict, workspace: dict) -> dict | None:
    """Return an error payload or None."""
    seat_id = normalized_prepare_seat_id(request)
    if seat_id is None:
        return {"ok": False, "reason": "missing_seat_id"}

    prepare_workspace = (
        workspace.get("prepareWorkspace") if isinstance(workspace, dict) else None
    )
    if not isinstance(prepare_workspace, dict):
        prepare_workspace = {}

    requested_binding = _binding_identity(request, seat_id)
    if requested_binding is not None:
        binding_error = _validate_binding_assignment(
            requested_binding, request, prepare_workspace
        )
        if binding_error is not None:
            return binding_error

    pc_id = _request_string(request, "pcId")
    if pc_id is not None:
        known_pc_ids = _known_pc_ids(prepare_workspace)
        if pc_id not in known_pc_ids:
            return {
                "ok": False,
                "reason": "unknown_pc_seat_assignment",
                "seatId": seat_id,
                "pcId": pc_id,
            }
        existing_seat_id = _existing_pc_seat(prepare_workspace, pc_id, seat_id)
        if existing_seat_id is not None:
            return {
                "ok": False,
                "reason": "duplicate_pc_seat_assignment",
                "pcId": pc_id,
                "existingSeatId": existing_seat_id,
                "seatId": seat_id,
            }

    if "secretObjective" in request:
        objective = request.get("secretObjective")
        if not isinstance(objective, dict):
            return {
                "ok": False,
                "reason": "invalid_private_objective_assignment",
                "seatId": seat_id,
            }
        if objective:
            objective_pc_id = pc_id or _seat_pc_id(prepare_workspace, seat_id)
            if objective_pc_id is None:
                return {
                    "ok": False,
                    "reason": "invalid_private_objective_assignment",
                    "seatId": seat_id,
                }
            if objective_pc_id not in _known_pc_ids(prepare_workspace):
                return {
                    "ok": False,
                    "reason": "unknown_pc_seat_assignment",
                    "seatId": seat_id,
                    "pcId": objective_pc_id,
                }

    return None


def prepare_seat_conflicts(prepare_workspace: dict) -> list[dict]:
    """Return normalized seat conflict blockers."""
    if not isinstance(prepare_workspace, dict):
        return []

    conflicts: list[dict] = []
    conflicts.extend(_binding_conflicts(prepare_workspace))
    conflicts.extend(_seat_draft_conflicts(prepare_workspace))
    return sorted(conflicts, key=_conflict_sort_key)


def _validate_binding_assignment(
    requested_binding: dict,
    request: dict,
    prepare_workspace: dict,
) -> dict | None:
    platform = requested_binding["platform"]
    user_id = requested_binding["userId"]
    seat_id = requested_binding["seatId"]

    for binding in _binding_items(prepare_workspace):
        if binding["platform"] != platform or binding["userId"] != user_id:
            continue
        existing_seat_id = binding["seatId"]
        if existing_seat_id == seat_id:
            continue
        if request.get("allowReassign") is True:
            if _string_list(request.get("sourceEventIds")):
                continue
            return {
                "ok": False,
                "reason": "seat_reassignment_requires_confirmation",
                "userId": user_id,
                "existingSeatId": existing_seat_id,
                "seatId": seat_id,
            }
        return {
            "ok": False,
            "reason": "duplicate_user_seat_binding",
            "userId": user_id,
            "existingSeatId": existing_seat_id,
            "seatId": seat_id,
        }

    for binding in _binding_items(prepare_workspace):
        if binding["seatId"] != seat_id:
            continue
        existing_user_id = binding["userId"]
        existing_platform = binding["platform"]
        if existing_platform == platform and existing_user_id == user_id:
            continue
        error = {
            "ok": False,
            "reason": "duplicate_seat_user_binding",
            "seatId": seat_id,
            "existingUserId": existing_user_id,
            "userId": user_id,
        }
        if existing_platform != platform:
            error["existingPlatform"] = existing_platform
            error["platform"] = platform
        return error

    return None


def _binding_conflicts(prepare_workspace: dict) -> list[dict]:
    seats_by_user: dict[tuple[str, str], set[str]] = {}
    users_by_seat: dict[str, set[tuple[str, str]]] = {}
    for binding in _binding_items(prepare_workspace):
        platform = binding["platform"]
        user_id = binding["userId"]
        seat_id = binding["seatId"]
        seats_by_user.setdefault((platform, user_id), set()).add(seat_id)
        users_by_seat.setdefault(seat_id, set()).add((platform, user_id))

    conflicts = []
    for (platform, user_id), seat_ids in seats_by_user.items():
        if len(seat_ids) > 1:
            conflicts.append(
                {
                    "reason": "duplicate_user_seat_binding",
                    "platform": platform,
                    "userId": user_id,
                    "seatIds": sorted(seat_ids),
                }
            )
    for seat_id, bindings in users_by_seat.items():
        if len(bindings) <= 1:
            continue
        platforms = {platform for platform, _user_id in bindings}
        if len(platforms) == 1:
            platform = next(iter(platforms))
            conflicts.append(
                {
                    "reason": "duplicate_seat_user_binding",
                    "platform": platform,
                    "seatId": seat_id,
                    "userIds": sorted(user_id for _platform, user_id in bindings),
                }
            )
            continue
        conflicts.append(
            {
                "reason": "duplicate_seat_user_binding",
                "seatId": seat_id,
                "bindings": [
                    {"platform": platform, "userId": user_id}
                    for platform, user_id in sorted(bindings)
                ],
            }
        )
    return conflicts


def _seat_draft_conflicts(prepare_workspace: dict) -> list[dict]:
    known_pc_ids = _known_pc_ids(prepare_workspace)
    pc_to_seats: dict[str, set[str]] = {}
    conflicts = []

    for seat in _dict_items(prepare_workspace.get("seatDrafts")):
        seat_id = normalized_prepare_seat_id(seat)
        if seat_id is None:
            continue
        pc_id = _request_string(seat, "pcId")
        if pc_id is not None:
            pc_to_seats.setdefault(pc_id, set()).add(seat_id)
            if pc_id not in known_pc_ids:
                conflicts.append(
                    {
                        "reason": "unknown_pc_seat_assignment",
                        "seatId": seat_id,
                        "pcId": pc_id,
                    }
                )

        objective = seat.get("secretObjective")
        objective_pc_id = pc_id or _awaiting_pc_for_seat(prepare_workspace, seat_id)
        if _invalid_private_objective(objective, objective_pc_id):
            conflicts.append(
                {
                    "reason": "invalid_private_objective_assignment",
                    "seatId": seat_id,
                }
            )

    for pc_id, seat_ids in pc_to_seats.items():
        if len(seat_ids) > 1:
            conflicts.append(
                {
                    "reason": "duplicate_pc_seat_assignment",
                    "pcId": pc_id,
                    "seatIds": sorted(seat_ids),
                }
            )
    return conflicts


def _invalid_private_objective(objective, pc_id: str | None) -> bool:
    if not pc_id and _has_private_objective_value(objective):
        return True
    if pc_id and objective is not None and not isinstance(objective, dict):
        return True
    return False


def _has_private_objective_value(value) -> bool:
    if value is None:
        return False
    if isinstance(value, dict):
        return bool(value)
    if isinstance(value, str):
        return bool(value.strip())
    return True


def _known_pc_ids(prepare_workspace: dict) -> set[str]:
    pc_ids = set()
    for draft in _dict_items(prepare_workspace.get("playerCharacterDrafts")):
        pc_id = _request_string(draft, "pcId")
        if pc_id is not None:
            pc_ids.add(pc_id)
        character = draft.get("character")
        if isinstance(character, dict):
            character_id = _request_string(character, "id")
            if character_id is not None:
                pc_ids.add(character_id)
    return pc_ids


def _existing_pc_seat(
    prepare_workspace: dict,
    pc_id: str,
    requested_seat_id: str,
) -> str | None:
    for seat in _dict_items(prepare_workspace.get("seatDrafts")):
        seat_id = normalized_prepare_seat_id(seat)
        if seat_id is None or seat_id == requested_seat_id:
            continue
        if _request_string(seat, "pcId") == pc_id:
            return seat_id
    return None


def _seat_pc_id(prepare_workspace: dict, seat_id: str) -> str | None:
    for seat in _dict_items(prepare_workspace.get("seatDrafts")):
        if normalized_prepare_seat_id(seat) == seat_id:
            pc_id = _request_string(seat, "pcId")
            if pc_id is not None:
                return pc_id
    return _awaiting_pc_for_seat(prepare_workspace, seat_id)


def _awaiting_pc_for_seat(prepare_workspace: dict, seat_id: str) -> str | None:
    for draft in _dict_items(prepare_workspace.get("playerCharacterDrafts")):
        if normalized_prepare_seat_id(draft) != seat_id:
            continue
        pc_id = _request_string(draft, "pcId")
        if pc_id is not None:
            return pc_id
        character = draft.get("character")
        if isinstance(character, dict):
            character_id = _request_string(character, "id")
            if character_id is not None:
                return character_id
    return None


def _binding_items(prepare_workspace: dict) -> list[dict]:
    bindings = []
    for binding in _dict_items(prepare_workspace.get("seatBindings")):
        seat_id = normalized_prepare_seat_id(binding)
        user_id = _binding_user_id(binding)
        if seat_id is None or user_id is None:
            continue
        bindings.append(
            {
                "platform": _request_string(binding, "platform") or "napcat",
                "userId": user_id,
                "seatId": seat_id,
            }
        )
    return bindings


def _binding_identity(request: dict, seat_id: str) -> dict | None:
    user_id = _binding_user_id(request)
    if user_id is None:
        return None
    return {
        "platform": _request_string(request, "platform") or "napcat",
        "userId": user_id,
        "seatId": seat_id,
    }


def _binding_user_id(value: dict) -> str | None:
    return (
        _request_string(value, "platformUserId")
        or _request_string(value, "userId")
        or _request_string(value, "qqUserId")
    )


def normalized_prepare_seat_id(value: dict) -> str | None:
    if not isinstance(value, dict):
        return None
    return _request_string(value, "seatId") or _request_string(value, "seatKey")


def _dict_items(value) -> list[dict]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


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


def _conflict_sort_key(conflict: dict) -> tuple:
    return (
        conflict.get("reason", ""),
        conflict.get("platform", ""),
        conflict.get("userId", ""),
        conflict.get("seatId", ""),
        tuple(conflict.get("seatIds", [])),
        conflict.get("pcId", ""),
        tuple(conflict.get("userIds", [])),
    )
